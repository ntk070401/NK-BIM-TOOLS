# -*- coding: utf-8 -*-
"""
pyRevit tool: Copy grid and level 2D extents, bubble visibility and elbows
from the active view to many other views.

Supported datums:
- Grids in plan, elevation and section views.
- Levels in elevation and section views.

Workflow:
1. Open the source view and adjust the selected datums as desired.
2. Preselect one or more datums in the source view.
3. Run this script.
4. Choose target views, then choose what to copy.

Revit rules respected by this tool:
    2D extent  ->  bubble  ->  elbow (leader)
A bubble must be visible before an elbow can be added.

2D and 3D extents:
The extent type is stored per datum end and per view. The tool reads the type of
each end in the source view and aligns the target views to it. A source that is
fully 3D keeps the targets 3D, because a 3D end is driven by the model extent.
A source with any 2D end switches the target ends to 2D before the curve is
written, so no change ever leaks into other views through a 3D end.

Why several passes are used:
Revit only reports the new datum end points after the document is regenerated.
An elbow position calculated from stale geometry lands in the wrong place,
which previously forced a second run. This version regenerates between passes
and then verifies and corrects every elbow inside the same run.

View picker:
"Select all compatible views" opens a table of every compatible view with the
sheet it is placed on ("Not in sheet" when it is not placed). All rows are
checked by default; uncheck the views that should not be updated.
"Select views manually" opens the same table with every row unchecked.
The window is sized in device-independent units, so it stays readable at any
Windows display scale.

Dependent views (segmented plans with scope boxes):
Dependent views are included. The table shows the primary view and the scope
box of every view, and "Check Same Scope Box" keeps only the segments that use
the same scope box as the source view (for example the same segment on every
level). Propagate Extents does not accept cropped, scope-boxed or dependent
views, so these views are written directly with SetCurveInView.
Revit may share datum extents between a primary view and its dependents. The
tool checks this after writing and warns when a primary view also changed.

Compatibility: Revit 2022 - 2026, IronPython and CPython pyRevit engines.
"""

import clr
clr.AddReference("System.Data")
clr.AddReference("PresentationFramework")

import System
import System.Data
import System.Windows
from pyrevit import revit, DB, forms


DOC = revit.doc
SOURCE_VIEW = revit.active_view

SHORT_CURVE_TOLERANCE = 0.0033   # feet, Revit minimum curve length
POSITION_TOLERANCE = 0.0026      # feet, about 1/32 inch
MAX_ELBOW_PASSES = 3

PLAN_VIEW_TYPES = set([
    DB.ViewType.FloorPlan,
    DB.ViewType.CeilingPlan,
    DB.ViewType.EngineeringPlan,
    DB.ViewType.AreaPlan,
])

SUPPORTED_VIEW_TYPES = PLAN_VIEW_TYPES.union(set([
    DB.ViewType.Elevation,
    DB.ViewType.Section,
    DB.ViewType.Detail,
]))

VERTICAL_VIEW_TYPES = set([
    DB.ViewType.Elevation,
    DB.ViewType.Section,
    DB.ViewType.Detail,
])

DATUM_ENDS = [DB.DatumEnds.End0, DB.DatumEnds.End1]

SELECT_ALL = "Select all compatible views"
SELECT_MANUALLY = "Select views manually"
NOT_IN_SHEET = "Not in sheet"


def id_key(element_id):
    """Stable integer key for an ElementId.

    ElementId.Value exists from Revit 2024; IntegerValue was removed in 2026.
    """
    try:
        return element_id.Value
    except AttributeError:
        return element_id.IntegerValue


def is_same_view_family(view):
    """Plans must match exactly; elevations, sections and detail sections
    may be mixed because they all show levels and grids the same way."""
    if SOURCE_VIEW.ViewType in PLAN_VIEW_TYPES:
        return view.ViewType == SOURCE_VIEW.ViewType
    if SOURCE_VIEW.ViewType in VERTICAL_VIEW_TYPES:
        return view.ViewType in VERTICAL_VIEW_TYPES
    return view.ViewType == SOURCE_VIEW.ViewType


# ---------------------------------------------------------------- view filter

def are_parallel_views(view_a, view_b):
    try:
        direction_a = view_a.ViewDirection.Normalize()
        direction_b = view_b.ViewDirection.Normalize()
        dot = direction_a.DotProduct(direction_b)
        # Same facing direction only. An opposite-facing elevation (for example
        # South vs North) shows End0/End1 mirrored on screen, so copying bubbles
        # and elbows from it would put them on the other side of the sheet.
        return abs(dot - 1.0) < 1e-6
    except Exception:
        return False


def is_dependent_view(view):
    """Dependent views inherit datum extents and cannot receive propagation."""
    try:
        return view.GetPrimaryViewId() != DB.ElementId.InvalidElementId
    except Exception:
        return False


def get_primary_view(view):
    """Return the primary view of a dependent view, otherwise None."""
    try:
        primary_id = view.GetPrimaryViewId()
    except Exception:
        return None
    if primary_id is None or primary_id == DB.ElementId.InvalidElementId:
        return None
    return DOC.GetElement(primary_id)


def get_scope_box_name(view):
    """Return the name of the scope box assigned to the view, or ""."""
    try:
        param = view.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if param is None:
            return u""
        box_id = param.AsElementId()
        if box_id is None or box_id == DB.ElementId.InvalidElementId:
            return u""
        box = DOC.GetElement(box_id)
        return box.Name if box is not None else u""
    except Exception:
        return u""


def get_view_scale(view):
    """Return the view scale, or None when the view has no usable scale."""
    try:
        scale = view.Scale
    except Exception:
        return None
    if scale is None or scale <= 0:
        return None
    return scale


def has_same_scale(view):
    """Only accept target views drawn at the same scale as the source view.

    Elbow and bubble offsets are stored in model units, so the same offset
    prints at a different size when the view scale differs.
    """
    source_scale = get_view_scale(SOURCE_VIEW)
    target_scale = get_view_scale(view)
    if source_scale is None or target_scale is None:
        return False
    return source_scale == target_scale


def is_valid_target_view(view):
    if view.IsTemplate:
        return False
    if view.Id == SOURCE_VIEW.Id:
        return False
    if view.ViewType not in SUPPORTED_VIEW_TYPES:
        return False
    # Plans: a Floor Plan and a Structural (Engineering) Plan are different
    # types, which is what triggers the "parallelViews" rejection.
    # Elevations and sections are grouped together.
    if not is_same_view_family(view):
        return False
    # Dependent views are accepted: segmented plans are usually split into
    # dependent views cropped by scope boxes.
    try:
        if view.IsAssemblyView:
            return False
    except Exception:
        pass
    return are_parallel_views(SOURCE_VIEW, view)


def get_compatible_views():
    """Return (compatible views, number of views left out by their scale only)."""
    views = []
    other_scale = 0
    collector = DB.FilteredElementCollector(DOC).OfClass(DB.View)
    for view in collector:
        try:
            if not is_valid_target_view(view):
                continue
            if has_same_scale(view):
                views.append(view)
            else:
                other_scale += 1
        except Exception:
            continue
    views.sort(key=lambda x: x.Name)
    return views, other_scale


def other_scale_text(count):
    """Tell how many views are missing from the table because of their scale."""
    if not count:
        return u""
    return (u"\n{0} other matching view(s) are not listed because their scale "
            u"is different.".format(count))



def get_selected_datums():
    datums = []
    for element in revit.get_selection().elements:
        if isinstance(element, (DB.Grid, DB.Level)):
            datums.append(element)
    return datums


# ------------------------------------------------------------------- geometry

def get_curves_in_view(datum, view):
    """Return datum curves in a view, preferring the view-specific extents."""
    for extent_type in [DB.DatumExtentType.ViewSpecific, DB.DatumExtentType.Model]:
        try:
            curves = list(datum.GetCurvesInView(extent_type, view))
        except Exception:
            curves = []
        if curves:
            return curves
    return []


def get_first_curve(datum, view):
    curves = get_curves_in_view(datum, view)
    return curves[0] if curves else None


def curve_signature(curve):
    """Rounded end points, used to detect whether a datum curve changed."""
    if curve is None:
        return None
    try:
        points = [curve.GetEndPoint(0), curve.GetEndPoint(1)]
        return tuple(round(value, 4) for point in points
                     for value in (point.X, point.Y, point.Z))
    except Exception:
        return None


def project_point_to_view_plane(point, plane_origin, plane_normal):
    """Project a point onto the datum plane used by the target view."""
    vector = point.Subtract(plane_origin)
    distance = vector.DotProduct(plane_normal)
    return point.Subtract(plane_normal.Multiply(distance))


def get_curve_direction(curve):
    try:
        start = curve.GetEndPoint(0)
        end = curve.GetEndPoint(1)
        return end.Subtract(start).Normalize()
    except Exception:
        return None


def get_end_index(datum_end, source_curve, target_curve):
    """Map a datum end to a curve end index, allowing for reversed curves.

    Some views return the datum curve in the opposite direction. Without this
    check the elbow of End0 can be applied to the physical opposite end.
    """
    index = 0 if datum_end == DB.DatumEnds.End0 else 1

    if source_curve is None or target_curve is None:
        return index

    source_direction = get_curve_direction(source_curve)
    target_direction = get_curve_direction(target_curve)
    if source_direction is None or target_direction is None:
        return index

    try:
        if source_direction.DotProduct(target_direction) < 0:
            return 1 - index
    except Exception:
        pass

    return index


def get_end_point(curve, index):
    if curve is None:
        return None
    try:
        return curve.GetEndPoint(index)
    except Exception:
        return None


# --------------------------------------------------------------- bubbles/2D

def is_bubble_visible(datum, datum_end, view):
    try:
        return datum.IsBubbleVisibleInView(datum_end, view)
    except Exception:
        return False


def set_bubble_visibility(datum, datum_end, view, visible):
    if visible:
        datum.ShowBubbleInView(datum_end, view)
    else:
        datum.HideBubbleInView(datum_end, view)


def get_extent_type(datum, datum_end, view):
    """Return Model (3D) or ViewSpecific (2D) for one datum end in a view."""
    try:
        return datum.GetDatumExtentTypeInView(datum_end, view)
    except Exception:
        return None


def set_extent_type(datum, datum_end, view, extent_type):
    try:
        datum.SetDatumExtentType(datum_end, view, extent_type)
        return True
    except Exception:
        return False


def force_view_specific(datum, view):
    """Switch both ends to 2D extents so edits stay local to this view."""
    for datum_end in DATUM_ENDS:
        set_extent_type(datum, datum_end, view, DB.DatumExtentType.ViewSpecific)


def match_extent_types(datum, view, source_extents):
    """Make the target view use the same 2D/3D end behaviour as the source.

    The extent type is stored per end, so End0 can be 3D while End1 is 2D.
    Returns True when a 2D curve should be written to the target view.
    """
    model = DB.DatumExtentType.Model
    view_specific = DB.DatumExtentType.ViewSpecific

    source_types = [source_extents.get("extent0"), source_extents.get("extent1")]
    known = [item for item in source_types if item is not None]

    # Source is fully 3D: keep the target 3D as well. A 3D end is driven by the
    # model extent, so writing a view-specific curve would be wrong here.
    if known and all(item == model for item in known):
        for datum_end in DATUM_ENDS:
            if get_extent_type(datum, datum_end, view) != model:
                set_extent_type(datum, datum_end, view, model)
        return False

    # Any 2D end means the target must be 2D before a curve can be written.
    # SetCurveInView always writes both ends, so both are switched to 2D.
    for datum_end in DATUM_ENDS:
        if get_extent_type(datum, datum_end, view) != view_specific:
            set_extent_type(datum, datum_end, view, view_specific)

    return True


def build_view_id_set(view):
    """ISet<ElementId> for PropagateToViews, safe on both pyRevit engines."""
    try:
        view_ids = System.Collections.Generic.HashSet[DB.ElementId]()
        view_ids.Add(view.Id)
        return view_ids
    except Exception:
        return None


def propagate_extents(datum, view):
    """Native Propagate Extents. Fails on views Revit considers invalid."""
    view_ids = build_view_id_set(view)
    if view_ids is None:
        raise Exception("View id set could not be created")
    datum.PropagateToViews(SOURCE_VIEW, view_ids)


def copy_extent_directly(datum, view, source_curve):
    """Fallback: rebuild the source line inside the target view's own plane.

    Projecting the endpoints onto the target view plane keeps the source length
    unchanged, avoids the "curve is not in the same plane" error, and never
    modifies the source view.
    """
    reference = get_first_curve(datum, view)
    if reference is None:
        raise Exception("No datum curve in this view")

    plane_origin = reference.GetEndPoint(0)

    try:
        plane_normal = view.ViewDirection.Normalize()
    except Exception:
        raise Exception("View direction is unavailable")

    start = project_point_to_view_plane(
        source_curve.GetEndPoint(0), plane_origin, plane_normal)
    end = project_point_to_view_plane(
        source_curve.GetEndPoint(1), plane_origin, plane_normal)

    if start.DistanceTo(end) < SHORT_CURVE_TOLERANCE:
        raise Exception("Projected extent is too short")

    force_view_specific(datum, view)
    datum.SetCurveInView(
        DB.DatumExtentType.ViewSpecific,
        view,
        DB.Line.CreateBound(start, end),
    )


def get_propagation_keys(datum):
    """Views Revit itself accepts for Propagate Extents from the source view.

    Returns None when the API call is unavailable, so propagation is still
    attempted and the direct fallback remains available.
    """
    try:
        return set(id_key(item) for item in datum.GetPropagationViews(SOURCE_VIEW))
    except Exception:
        return None


def apply_extent(datum, view, source_curve, propagation_keys):
    """Use native propagation where Revit allows it, otherwise write the curve.

    Opposite-facing elevations and some section/elevation pairs are not
    accepted by PropagateToViews, so they go straight to the direct method.
    """
    can_propagate = propagation_keys is None or id_key(view.Id) in propagation_keys
    if can_propagate:
        try:
            propagate_extents(datum, view)
            return
        except Exception:
            pass

    if source_curve is None:
        raise Exception("Source view has no datum curve to copy")

    copy_extent_directly(datum, view, source_curve)


# ----------------------------------------------------------------- elbows

def get_leader(datum, datum_end, view):
    """Return the Leader object, or None when this end has no elbow.

    The API has no HasLeader method. GetLeader returns null when the end has no
    elbow, so probing with GetLeader is the reliable test.
    """
    try:
        return datum.GetLeader(datum_end, view)
    except Exception:
        return None


def get_source_leader(datum, datum_end, source_curve):
    """Capture the elbow and label position of one end in the source view.

    Positions are stored as offsets from the datum end point, so the elbow lands
    correctly even when a target view has different extents or sits on another
    level.
    """
    leader = get_leader(datum, datum_end, SOURCE_VIEW)
    if leader is None:
        return {"has_leader": False}

    try:
        elbow = leader.Elbow
        label_end = leader.End
    except Exception:
        return {"has_leader": False}

    data = {"has_leader": True, "elbow": elbow, "end": label_end}

    index = 0 if datum_end == DB.DatumEnds.End0 else 1
    anchor = get_end_point(source_curve, index)
    if anchor is not None and elbow is not None and label_end is not None:
        data["elbow_offset"] = elbow.Subtract(anchor)
        data["end_offset"] = label_end.Subtract(anchor)

    return data


def resolve_leader_points(datum, datum_end, view, leader_data, source_curve):
    """Rebuild the elbow and label points inside the target view plane."""
    reference = get_first_curve(datum, view)
    index = get_end_index(datum_end, source_curve, reference)
    anchor = get_end_point(reference, index)

    elbow_offset = leader_data.get("elbow_offset")
    end_offset = leader_data.get("end_offset")

    if anchor is not None and elbow_offset is not None and end_offset is not None:
        elbow = anchor.Add(elbow_offset)
        label_end = anchor.Add(end_offset)
    else:
        elbow = leader_data.get("elbow")
        label_end = leader_data.get("end")

    if reference is not None and elbow is not None and label_end is not None:
        try:
            plane_normal = view.ViewDirection.Normalize()
            plane_origin = reference.GetEndPoint(0)
            elbow = project_point_to_view_plane(elbow, plane_origin, plane_normal)
            label_end = project_point_to_view_plane(label_end, plane_origin, plane_normal)
        except Exception:
            pass

    return elbow, label_end


def ensure_leader(datum, datum_end, view, leader_data):
    """Create or remove the elbow so the target end matches the source end."""
    if leader_data.get("has_leader") is not True:
        if get_leader(datum, datum_end, view) is not None:
            try:
                datum.RemoveLeader(datum_end, view)
            except Exception:
                pass
        return False

    # An elbow can only exist where the bubble is displayed.
    if not is_bubble_visible(datum, datum_end, view):
        return False

    if get_leader(datum, datum_end, view) is None:
        # Equivalent to ticking "Add Elbow" on screen.
        datum.AddLeader(datum_end, view)

    return True


def place_leader(datum, datum_end, view, leader_data, source_curve, write=True):
    """Write the elbow and label position. Returns True when already correct.

    With write=False the position is only checked.
    """
    leader = get_leader(datum, datum_end, view)
    if leader is None:
        raise Exception("Revit did not create an elbow in this view")

    elbow, label_end = resolve_leader_points(
        datum, datum_end, view, leader_data, source_curve)
    if elbow is None or label_end is None:
        raise Exception("Elbow position could not be calculated")

    try:
        current_elbow = leader.Elbow
        current_end = leader.End
        if (current_elbow is not None
                and current_end is not None
                and current_elbow.DistanceTo(elbow) < POSITION_TOLERANCE
                and current_end.DistanceTo(label_end) < POSITION_TOLERANCE):
            return True
    except Exception:
        pass

    if not write:
        return False

    # Writing to the live Leader object updates the model directly.
    leader.Elbow = elbow
    leader.End = label_end

    # Some API versions also expose an explicit write-back.
    if hasattr(datum, "SetLeader"):
        try:
            datum.SetLeader(datum_end, view, leader)
        except Exception:
            pass

    return False


def regenerate():
    """Refresh geometry so the next pass reads the updated datum end points."""
    try:
        DOC.Regenerate()
    except Exception:
        pass


# -------------------------------------------------------------------- UI

def choose_target_views():
    compatible, other_scale = get_compatible_views()
    if not compatible:
        source_scale = get_view_scale(SOURCE_VIEW)
        scale_text = u"1:{0}".format(source_scale) if source_scale else u"unknown"
        forms.alert(
            u"No compatible target views were found.\n\n"
            u"Target views must be the same view type as the active view, "
            u"parallel to it and drawn at the same scale ({0}).".format(scale_text)
            + other_scale_text(other_scale),
            exitscript=True,
        )

    choice = forms.CommandSwitchWindow.show(
        [SELECT_ALL, SELECT_MANUALLY],
        message="Choose target views"
    )

    if choice == SELECT_ALL:
        return show_view_picker(compatible, True, other_scale), SELECT_ALL
    if choice == SELECT_MANUALLY:
        return show_view_picker(compatible, False, other_scale), SELECT_MANUALLY
    return [], None


def choose_operation():
    options = [
        "Copy 2D extents + bubble visibility + elbow",
        "Copy 2D extents + bubble visibility",
        "Copy bubble visibility + elbow",
        "Copy bubble visibility only",
    ]
    return forms.CommandSwitchWindow.show(options, message="Choose operation")


# ------------------------------------------------------------------- main

def collect_source_data(datums):
    source_data = []
    for datum in datums:
        source_curve = get_first_curve(datum, SOURCE_VIEW)
        source_data.append({
            "datum": datum,
            "curve": source_curve,
            "propagation": get_propagation_keys(datum),
            "extent0": get_extent_type(datum, DB.DatumEnds.End0, SOURCE_VIEW),
            "extent1": get_extent_type(datum, DB.DatumEnds.End1, SOURCE_VIEW),
            "end0": is_bubble_visible(datum, DB.DatumEnds.End0, SOURCE_VIEW),
            "end1": is_bubble_visible(datum, DB.DatumEnds.End1, SOURCE_VIEW),
            "leader0": get_source_leader(datum, DB.DatumEnds.End0, source_curve),
            "leader1": get_source_leader(datum, DB.DatumEnds.End1, source_curve),
        })
    return source_data


def visible_targets(datum, target_views):
    """Views where this datum can actually be shown and is not hidden."""
    result = []
    for view in target_views:
        try:
            if not datum.CanBeVisibleInView(view):
                continue
        except Exception:
            pass
        try:
            if datum.IsHidden(view):
                continue
        except Exception:
            pass
        result.append(view)
    return result


def datum_label(datum):
    kind = "Level" if isinstance(datum, DB.Level) else "Grid"
    return u"{0} {1}".format(kind, datum.Name)


# ------------------------------------------------------------------ report

def build_sheet_lookup():
    """Map view id -> list of sheets the view is placed on (via viewports)."""
    lookup = {}
    collector = DB.FilteredElementCollector(DOC).OfClass(DB.Viewport)
    for viewport in collector:
        try:
            sheet = DOC.GetElement(viewport.SheetId)
            if sheet is None:
                continue
            lookup.setdefault(id_key(viewport.ViewId), []).append(sheet)
        except Exception:
            continue
    return lookup


def get_sheet_info(view, sheet_lookup):
    """Return (sheet number, sheet name) or ("Not in sheet", "")."""
    sheets = sheet_lookup.get(id_key(view.Id), [])

    if not sheets:
        # Fallback on the built-in view parameters.
        try:
            number = view.get_Parameter(
                DB.BuiltInParameter.VIEWER_SHEET_NUMBER).AsString()
            name = u""
            # This parameter does not exist in the Revit 2024 API.
            if hasattr(DB.BuiltInParameter, "VIEWER_SHEET_NAME"):
                name = view.get_Parameter(
                    DB.BuiltInParameter.VIEWER_SHEET_NAME).AsString()
            if number and number != "---":
                return number, name or u""
        except Exception:
            pass
        return NOT_IN_SHEET, u""

    numbers = u", ".join(sheet.SheetNumber for sheet in sheets)
    names = u", ".join(sheet.Name for sheet in sheets)
    return numbers, names


class RunLog(object):
    """Collect warnings and per-view results for the alert and the report."""

    def __init__(self):
        self.failures = []
        self.notes = []
        self.view_warnings = {}

    def add(self, datum, view, stage, error):
        self.failures.append(u"{0} / {1} / {2}: {3}".format(
            datum_label(datum), view.Name, stage, error))
        key = id_key(view.Id)
        self.view_warnings[key] = self.view_warnings.get(key, 0) + 1


# ------------------------------------------------------------- view picker

VIEW_PICKER_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Select target views"
        WindowStartupLocation="CenterScreen"
        ResizeMode="CanResizeWithGrip"
        ShowInTaskbar="False"
        FontSize="12"
        UseLayoutRounding="True"
        SnapsToDevicePixels="True"
        TextOptions.TextFormattingMode="Ideal"
        TextOptions.TextRenderingMode="Auto">
    <Grid Margin="10">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <TextBlock x:Name="info_text" Grid.Row="0"
                   TextWrapping="Wrap" Margin="0,0,0,8"/>

        <DockPanel Grid.Row="1" Margin="0,0,0,6" LastChildFill="True">
            <TextBlock Text="Filter:" VerticalAlignment="Center"
                       Margin="0,0,6,0" DockPanel.Dock="Left"/>
            <TextBox x:Name="filter_box" Padding="3,2"
                     VerticalContentAlignment="Center"/>
        </DockPanel>

        <WrapPanel Grid.Row="2" Margin="0,0,0,6">
            <Button x:Name="check_all_button" Content="Check All"
                    Padding="10,3" Margin="0,0,6,4"/>
            <Button x:Name="check_none_button" Content="Check None"
                    Padding="10,3" Margin="0,0,6,4"/>
            <Button x:Name="check_selected_button" Content="Check Highlighted"
                    Padding="10,3" Margin="0,0,6,4"/>
            <Button x:Name="uncheck_selected_button" Content="Uncheck Highlighted"
                    Padding="10,3" Margin="0,0,6,4"/>
            <Button x:Name="same_scope_button" Content="Check Same Scope Box"
                    Padding="10,3" Margin="0,0,12,4"/>
            <CheckBox x:Name="include_dependent_box" Content="Include dependent views"
                      IsChecked="True" VerticalAlignment="Center" Margin="0,0,6,4"/>
        </WrapPanel>

        <DataGrid x:Name="view_grid" Grid.Row="3"
                  AutoGenerateColumns="False"
                  CanUserAddRows="False"
                  CanUserDeleteRows="False"
                  CanUserResizeRows="False"
                  SelectionMode="Extended"
                  SelectionUnit="FullRow"
                  HeadersVisibility="Column"
                  GridLinesVisibility="Horizontal"
                  HorizontalGridLinesBrush="#DDDDDD"
                  RowHeaderWidth="0"
                  EnableRowVirtualization="True"
                  VirtualizingPanel.IsVirtualizing="True"
                  VirtualizingPanel.ScrollUnit="Pixel"
                  ScrollViewer.HorizontalScrollBarVisibility="Auto"
                  ScrollViewer.VerticalScrollBarVisibility="Auto">
            <DataGrid.Resources>
                <Style x:Key="WrapCell" TargetType="TextBlock">
                    <Setter Property="TextWrapping" Value="Wrap"/>
                    <Setter Property="VerticalAlignment" Value="Center"/>
                    <Setter Property="Margin" Value="4,3"/>
                </Style>
                <Style x:Key="PlainCell" TargetType="TextBlock">
                    <Setter Property="VerticalAlignment" Value="Center"/>
                    <Setter Property="Margin" Value="4,3"/>
                </Style>
            </DataGrid.Resources>
            <DataGrid.Columns>
                <DataGridTemplateColumn Header="Apply" SortMemberPath="Apply"
                                        Width="Auto" MinWidth="48">
                    <DataGridTemplateColumn.CellTemplate>
                        <DataTemplate>
                            <CheckBox HorizontalAlignment="Center"
                                      VerticalAlignment="Center"
                                      IsChecked="{Binding Apply, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"/>
                        </DataTemplate>
                    </DataGridTemplateColumn.CellTemplate>
                </DataGridTemplateColumn>
                <DataGridTextColumn Header="No." Binding="{Binding No}"
                                    IsReadOnly="True" Width="Auto" MinWidth="36"
                                    ElementStyle="{StaticResource PlainCell}"/>
                <DataGridTextColumn Header="View Name" Binding="{Binding ViewName}"
                                    IsReadOnly="True" Width="3*" MinWidth="160"
                                    ElementStyle="{StaticResource WrapCell}"/>
                <DataGridTextColumn Header="Primary View" Binding="{Binding PrimaryView}"
                                    IsReadOnly="True" Width="2*" MinWidth="110"
                                    ElementStyle="{StaticResource WrapCell}"/>
                <DataGridTextColumn Header="Scope Box" Binding="{Binding ScopeBox}"
                                    IsReadOnly="True" Width="Auto" MinWidth="80"
                                    ElementStyle="{StaticResource WrapCell}"/>
                <DataGridTextColumn Header="View Type" Binding="{Binding ViewType}"
                                    IsReadOnly="True" Width="Auto" MinWidth="70"
                                    ElementStyle="{StaticResource PlainCell}"/>
                <DataGridTextColumn Header="Scale" Binding="{Binding Scale}"
                                    IsReadOnly="True" Width="Auto" MinWidth="50"
                                    ElementStyle="{StaticResource PlainCell}"/>
                <DataGridTextColumn Header="Sheet Number" Binding="{Binding SheetNumber}"
                                    IsReadOnly="True" Width="Auto" MinWidth="90"
                                    ElementStyle="{StaticResource WrapCell}"/>
                <DataGridTextColumn Header="Sheet Name" Binding="{Binding SheetName}"
                                    IsReadOnly="True" Width="2*" MinWidth="120"
                                    ElementStyle="{StaticResource WrapCell}"/>
            </DataGrid.Columns>
        </DataGrid>

        <DockPanel Grid.Row="4" Margin="0,8,0,0" LastChildFill="True">
            <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
                <Button x:Name="run_button" Content="Run" IsDefault="True"
                        Padding="18,4" Margin="6,0,0,0"/>
                <Button x:Name="cancel_button" Content="Cancel" IsCancel="True"
                        Padding="14,4" Margin="6,0,0,0"/>
            </StackPanel>
            <TextBlock x:Name="count_text" VerticalAlignment="Center"
                       TextWrapping="Wrap"/>
        </DockPanel>
    </Grid>
</Window>
"""


def clr_type(name):
    return System.Type.GetType(name)


def escape_filter_value(text):
    """Escape user text for a DataView.RowFilter LIKE expression."""
    result = []
    for char in text:
        if char in u"[]*%":
            result.append(u"[" + char + u"]")
        elif char == u"'":
            result.append(u"''")
        else:
            result.append(char)
    return u"".join(result)


def build_view_table(views, checked):
    """DataTable binds reliably on both IronPython and CPython engines."""
    sheet_lookup = build_sheet_lookup()

    table = System.Data.DataTable("Views")
    table.Columns.Add("Apply", clr_type("System.Boolean"))
    table.Columns.Add("No", clr_type("System.Int32"))
    table.Columns.Add("ViewName", clr_type("System.String"))
    table.Columns.Add("PrimaryView", clr_type("System.String"))
    table.Columns.Add("ScopeBox", clr_type("System.String"))
    table.Columns.Add("IsDependent", clr_type("System.Boolean"))
    table.Columns.Add("ViewType", clr_type("System.String"))
    table.Columns.Add("Scale", clr_type("System.String"))
    table.Columns.Add("SheetNumber", clr_type("System.String"))
    table.Columns.Add("SheetName", clr_type("System.String"))
    table.Columns.Add("ViewKey", clr_type("System.String"))

    records = []
    for view in views:
        sheet_number, sheet_name = get_sheet_info(view, sheet_lookup)
        records.append((view, sheet_number, sheet_name))

    # Views on sheets first, ordered by sheet number; unplaced views last.
    records.sort(key=lambda item: (
        item[1] == NOT_IN_SHEET, item[1], item[0].Name))

    views_by_key = {}
    for index, record in enumerate(records):
        view, sheet_number, sheet_name = record
        key = str(id_key(view.Id))
        views_by_key[key] = view
        scale = get_view_scale(view)

        row = table.NewRow()
        row["Apply"] = bool(checked)
        row["No"] = index + 1
        row["ViewName"] = view.Name
        primary = get_primary_view(view)
        row["PrimaryView"] = primary.Name if primary is not None else u"-"
        row["ScopeBox"] = get_scope_box_name(view)
        row["IsDependent"] = primary is not None
        row["ViewType"] = str(view.ViewType)
        row["Scale"] = u"1:{0}".format(scale) if scale else u""
        row["SheetNumber"] = sheet_number
        row["SheetName"] = sheet_name
        row["ViewKey"] = key
        table.Rows.Add(row)

    return table, views_by_key


def is_row_checked(row):
    try:
        return row["Apply"] == True
    except Exception:
        return False


class ViewPickerWindow(forms.WPFWindow):
    """Target view table with checkboxes, filter and Check All / None."""

    def __init__(self, table, views_by_key, title_text):
        forms.WPFWindow.__init__(self, VIEW_PICKER_XAML, literal_string=True)
        self.table = table
        self.views_by_key = views_by_key
        self.accepted = False

        self.fit_to_screen()

        self.info_text.Text = title_text
        self.view_grid.ItemsSource = self.table.DefaultView

        self.check_all_button.Click += self.on_check_all
        self.check_none_button.Click += self.on_check_none
        self.check_selected_button.Click += self.on_check_selected
        self.uncheck_selected_button.Click += self.on_uncheck_selected
        self.same_scope_button.Click += self.on_same_scope
        self.include_dependent_box.Click += self.on_filter_changed
        self.source_scope_box = get_scope_box_name(SOURCE_VIEW)
        if not self.source_scope_box:
            self.same_scope_button.IsEnabled = False
            self.same_scope_button.ToolTip = "The source view has no scope box."
        self.run_button.Click += self.on_run
        self.cancel_button.Click += self.on_cancel
        self.filter_box.TextChanged += self.on_filter_changed
        self.table.ColumnChanged += self.on_column_changed

        self.update_count()

    def fit_to_screen(self):
        """Size in device-independent units from the real work area.

        WPF scales DIPs by the monitor DPI, so the same numbers work at 100%,
        150% or 250%. The limits keep the window inside small, heavily
        scaled screens such as 1920x1080 at 250%.
        """
        try:
            work = System.Windows.SystemParameters.WorkArea
            self.Width = min(1100.0, work.Width * 0.92)
            self.Height = min(720.0, work.Height * 0.88)
            self.MinWidth = min(560.0, work.Width * 0.92)
            self.MinHeight = min(360.0, work.Height * 0.88)
        except Exception:
            self.Width = 900
            self.Height = 600

    def commit_edits(self):
        try:
            self.view_grid.CommitEdit()
            self.view_grid.CommitEdit()
        except Exception:
            pass
        for row_view in self.table.DefaultView:
            try:
                row_view.EndEdit()
            except Exception:
                pass

    def set_rows(self, row_views, value):
        self.commit_edits()
        for row_view in list(row_views):
            try:
                row_view["Apply"] = value
                row_view.EndEdit()
            except Exception:
                pass
        self.update_count()

    def update_count(self):
        total = self.table.Rows.Count
        checked = 0
        for row in self.table.Rows:
            if is_row_checked(row):
                checked += 1
        shown = self.table.DefaultView.Count
        self.count_text.Text = u"{0} of {1} views checked ({2} shown)".format(
            checked, total, shown)

    def on_check_all(self, sender, args):
        # Applies to the rows currently shown by the filter.
        self.set_rows(self.table.DefaultView, True)

    def on_check_none(self, sender, args):
        self.set_rows(self.table.DefaultView, False)

    def on_check_selected(self, sender, args):
        self.set_rows(self.view_grid.SelectedItems, True)

    def on_uncheck_selected(self, sender, args):
        self.set_rows(self.view_grid.SelectedItems, False)

    def on_same_scope(self, sender, args):
        """Check only the shown views that use the source view scope box."""
        self.commit_edits()
        for row_view in list(self.table.DefaultView):
            try:
                row_view["Apply"] = (row_view["ScopeBox"] == self.source_scope_box)
                row_view.EndEdit()
            except Exception:
                pass
        self.update_count()

    def include_dependents(self):
        try:
            return self.include_dependent_box.IsChecked == True
        except Exception:
            return True

    def on_column_changed(self, sender, args):
        self.update_count()

    def on_filter_changed(self, sender, args):
        self.commit_edits()
        text = self.filter_box.Text.strip() if self.filter_box.Text else u""
        parts = []
        if text:
            value = escape_filter_value(text)
            parts.append(
                u"(ViewName LIKE '*{0}*' OR SheetNumber LIKE '*{0}*' "
                u"OR SheetName LIKE '*{0}*' OR ViewType LIKE '*{0}*' "
                u"OR PrimaryView LIKE '*{0}*' OR ScopeBox LIKE '*{0}*')".format(value)
            )
        if not self.include_dependents():
            # Hidden dependent rows are unchecked so they are never run unseen.
            for row in self.table.Rows:
                if row["IsDependent"] == True and is_row_checked(row):
                    row["Apply"] = False
            parts.append(u"IsDependent = False")
        self.table.DefaultView.RowFilter = u" AND ".join(parts)
        self.update_count()

    def on_run(self, sender, args):
        self.commit_edits()
        if not self.get_checked_views():
            forms.alert("Check at least one view, or press Cancel.")
            return
        self.accepted = True
        self.Close()

    def on_cancel(self, sender, args):
        self.accepted = False
        self.Close()

    def get_checked_views(self):
        views = []
        for row in self.table.Rows:
            if is_row_checked(row):
                view = self.views_by_key.get(row["ViewKey"])
                if view is not None:
                    views.append(view)
        return views


def show_view_picker(views, checked, other_scale):
    table, views_by_key = build_view_table(views, checked)
    source_scale = get_view_scale(SOURCE_VIEW)
    title_text = (
        u"Source view: {0}  ({1}, 1:{2})\n"
        u"Scope box: {4}\n"
        u"{3} compatible views found ({5} dependent). "
        u"Uncheck the views you do not want to update."
    ).format(
        SOURCE_VIEW.Name,
        SOURCE_VIEW.ViewType,
        source_scale if source_scale else "-",
        len(views),
        get_scope_box_name(SOURCE_VIEW) or u"none",
        len([v for v in views if get_primary_view(v) is not None]),
    ) + other_scale_text(other_scale)

    window = ViewPickerWindow(table, views_by_key, title_text)
    window.ShowDialog()
    if not window.accepted:
        return []
    return window.get_checked_views()



def main():
    if SOURCE_VIEW is None or SOURCE_VIEW.IsTemplate:
        forms.alert(
            "Run this tool from a normal plan, elevation, or section view.",
            exitscript=True,
        )

    if SOURCE_VIEW.ViewType not in SUPPORTED_VIEW_TYPES:
        forms.alert(
            "The active view type is not supported. Use a plan, elevation, or section view.",
            exitscript=True,
        )

    datums = get_selected_datums()
    if not datums:
        forms.alert(
            "Select one or more grids or levels in the source view, then run the tool again.",
            exitscript=True,
        )

    target_views, target_mode = choose_target_views()
    if not target_views:
        return

    operation = choose_operation()
    if not operation:
        return

    copy_extents = operation in [
        "Copy 2D extents + bubble visibility + elbow",
        "Copy 2D extents + bubble visibility",
    ]
    copy_leaders = operation in [
        "Copy 2D extents + bubble visibility + elbow",
        "Copy bubble visibility + elbow",
    ]

    log = RunLog()
    jobs = []

    with revit.Transaction("Copy datum extents, bubbles and elbows"):
        # The source datum is never modified.
        source_data = collect_source_data(datums)

        source_has_leader = False
        for data in source_data:
            if (data["leader0"].get("has_leader")
                    or data["leader1"].get("has_leader")):
                source_has_leader = True
                break

        # Primary views first, then dependents, so a shared extent ends in the
        # same state whichever view Revit stores it on.
        ordered_targets = sorted(
            target_views, key=lambda v: get_primary_view(v) is not None)
        target_keys = set(id_key(v.Id) for v in ordered_targets)

        for data in source_data:
            for view in visible_targets(data["datum"], ordered_targets):
                jobs.append((data, view))

        # Snapshot primary views that are not targets themselves, to detect
        # when a dependent view shares its datum extents with the primary.
        primary_snapshots = {}
        if copy_extents:
            for data, view in jobs:
                primary = get_primary_view(view)
                if primary is None or id_key(primary.Id) in target_keys:
                    continue
                key = (id_key(data["datum"].Id), id_key(primary.Id))
                if key not in primary_snapshots:
                    primary_snapshots[key] = (
                        data["datum"], primary, view,
                        curve_signature(get_first_curve(data["datum"], primary)))

        # Pass 1: 2D extents, then bubbles.
        for data, view in jobs:
            datum = data["datum"]

            if copy_extents:
                try:
                    # Align the 2D/3D end behaviour first. A target end left in
                    # 3D would otherwise change the datum in every view.
                    needs_curve = match_extent_types(datum, view, data)
                    if needs_curve:
                        apply_extent(
                            datum, view, data["curve"], data["propagation"])
                except Exception as error:
                    log.add(datum, view, "extent", error)

            try:
                set_bubble_visibility(datum, DB.DatumEnds.End0, view, data["end0"])
                set_bubble_visibility(datum, DB.DatumEnds.End1, view, data["end1"])
            except Exception as error:
                log.add(datum, view, "bubble", error)

        if primary_snapshots:
            regenerate()
            shared_primaries = {}
            for datum, primary, view, before in primary_snapshots.values():
                after = curve_signature(get_first_curve(datum, primary))
                if before is not None and after is not None and before != after:
                    shared_primaries.setdefault(primary.Name, view.Name)
            for primary_name in sorted(shared_primaries):
                log.notes.append(
                    u"Primary view '{0}' also changed when dependent view '{1}' "
                    u"was updated. Revit shares datum extents between this primary "
                    u"view and its dependents, so all of its segments now use the "
                    u"source extents.".format(primary_name, shared_primaries[primary_name]))

        if copy_leaders:
            # Geometry must be refreshed before elbows are created, otherwise
            # AddLeader anchors on the old datum end point.
            regenerate()

            # Pass 2: create or remove elbows.
            elbow_jobs = []
            for data, view in jobs:
                datum = data["datum"]
                for datum_end in DATUM_ENDS:
                    key = "leader0" if datum_end == DB.DatumEnds.End0 else "leader1"
                    try:
                        if ensure_leader(datum, datum_end, view, data[key]):
                            elbow_jobs.append((data, view, datum_end, key))
                    except Exception as error:
                        log.add(datum, view, "elbow", error)

            # Pass 3: place the elbows, then verify and correct them.
            # Newly created elbows report their final anchor only after a
            # regeneration, which is why a verification loop replaces the
            # manual second run of the tool.
            pending = elbow_jobs
            for _ in range(MAX_ELBOW_PASSES):
                if not pending:
                    break

                regenerate()
                still_pending = []

                for data, view, datum_end, key in pending:
                    datum = data["datum"]
                    try:
                        already_correct = place_leader(
                            datum, datum_end, view, data[key], data["curve"])
                        if not already_correct:
                            still_pending.append((data, view, datum_end, key))
                    except Exception:
                        # Try again after the next regeneration.
                        still_pending.append((data, view, datum_end, key))

                pending = still_pending

            regenerate()

            # Report every elbow that is still missing or in the wrong place.
            for data, view, datum_end, key in pending:
                datum = data["datum"]
                try:
                    if not place_leader(datum, datum_end, view, data[key],
                                        data["curve"], write=False):
                        log.add(datum, view, "elbow",
                                "Revit moved the elbow away from the source position")
                except Exception as error:
                    log.add(datum, view, "elbow", error)

    failures = log.notes + log.failures

    # Keep successful runs quiet. Only warn when something really failed.
    if copy_leaders and not source_has_leader:
        failures.insert(
            0,
            "No elbow was found on the selected grids or levels in the source view. "
            "Add the elbow in the source view first, then run the tool again.",
        )

    if failures:
        message = "Some grid or level operations could not be applied:\n\n"
        message += "\n".join(failures[:15])
        if len(failures) > 15:
            message += "\n...and {0} more.".format(len(failures) - 15)
        forms.alert(message, title="Grid and level tool completed with warnings")


if __name__ == "__main__":
    main()
