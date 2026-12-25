import re

from pyrevit import revit, DB, forms
from Autodesk.Revit.DB import (
    XYZ, BoundingBoxXYZ, Transaction, View3D, ViewFamily, ViewFamilyType,
    FilteredElementCollector
)
from Autodesk.Revit.UI.Selection import ObjectType

doc = revit.doc
uidoc = revit.uidoc

# Optional padding around the combined bounding box, in feet
PADDING_FT = 1.0

# Revit's own 3D view is "{3D - <username>}" in a workshared model and "{3D}"
# in other models. Reuse it when it exists. Revit does not accept { } in a name
# that is set by a tool, so a new view gets the same name without them.
username = doc.Application.Username
NEW_VIEW_NAME = re.sub(r"[\\:{}\[\]|;<>?`~]", "_", "3D - {}".format(username))
VIEW_NAMES = [
    "{{3D - {}}}".format(username) if doc.IsWorkshared else "{3D}",
    NEW_VIEW_NAME
]


def id_text(element_id):
    """ElementId as text. Works on every Revit version."""
    return element_id.ToString()


def skipped_text(skipped):
    """List of the elements that were left out, with the reason."""
    lines = ["{} - {}".format(name, reason) for name, reason in skipped[:10]]
    if len(skipped) > 10:
        lines.append("... and {} more".format(len(skipped) - 10))
    return "\n".join(lines)


# 1. Get references to linked elements: prefer current pre-selection,
#    fall back to interactive pick if nothing is selected.
refs = list(uidoc.Selection.GetReferences())

if not refs:
    try:
        refs = list(uidoc.Selection.PickObjects(
            ObjectType.LinkedElement,
            "Select elements inside the linked model, then press Finish"
        ))
    except Exception:
        forms.alert("Selection cancelled.", exitscript=True)

# Keep only references that actually point into a linked model
refs = [r for r in refs if r.LinkedElementId is not None and r.LinkedElementId != DB.ElementId.InvalidElementId]

if not refs:
    forms.alert(
        "No linked elements selected. Ctrl+Click elements inside a "
        "linked model, or select them when prompted.",
        exitscript=True
    )

# 2. Compute the combined bounding box in host (project) coordinates
overall_min = None
overall_max = None
skipped = []  # (element id text, reason)

for ref in refs:
    ref_name = id_text(ref.LinkedElementId)
    link_instance = doc.GetElement(ref.ElementId)
    if not isinstance(link_instance, DB.RevitLinkInstance):
        skipped.append((ref_name, "not in a Revit link"))
        continue

    link_doc = link_instance.GetLinkDocument()
    if link_doc is None:
        skipped.append((ref_name, "the link is not loaded"))
        continue

    linked_elem = link_doc.GetElement(ref.LinkedElementId)
    if linked_elem is None:
        skipped.append((ref_name, "not found in the link"))
        continue

    bbox = linked_elem.get_BoundingBox(None)
    if bbox is None:
        skipped.append((ref_name, "has no 3D geometry"))
        continue

    # GetTotalTransform accounts for the link's own position/rotation
    # as well as any nested link transforms
    transform = link_instance.GetTotalTransform()

    corners = [
        XYZ(bbox.Min.X, bbox.Min.Y, bbox.Min.Z),
        XYZ(bbox.Max.X, bbox.Min.Y, bbox.Min.Z),
        XYZ(bbox.Min.X, bbox.Max.Y, bbox.Min.Z),
        XYZ(bbox.Min.X, bbox.Min.Y, bbox.Max.Z),
        XYZ(bbox.Max.X, bbox.Max.Y, bbox.Min.Z),
        XYZ(bbox.Max.X, bbox.Min.Y, bbox.Max.Z),
        XYZ(bbox.Min.X, bbox.Max.Y, bbox.Max.Z),
        XYZ(bbox.Max.X, bbox.Max.Y, bbox.Max.Z),
    ]

    for corner in corners:
        pt = transform.OfPoint(corner)
        if overall_min is None:
            overall_min = pt
            overall_max = pt
        else:
            overall_min = XYZ(
                min(overall_min.X, pt.X),
                min(overall_min.Y, pt.Y),
                min(overall_min.Z, pt.Z)
            )
            overall_max = XYZ(
                max(overall_max.X, pt.X),
                max(overall_max.Y, pt.Y),
                max(overall_max.Z, pt.Z)
            )

if overall_min is None:
    forms.alert(
        "Could not read geometry from the selected linked elements:\n\n"
        + skipped_text(skipped),
        exitscript=True
    )

# 3. Apply padding
overall_min = XYZ(overall_min.X - PADDING_FT, overall_min.Y - PADDING_FT, overall_min.Z - PADDING_FT)
overall_max = XYZ(overall_max.X + PADDING_FT, overall_max.Y + PADDING_FT, overall_max.Z + PADDING_FT)

new_box = BoundingBoxXYZ()
new_box.Min = overall_min
new_box.Max = overall_max

# 4. Find (or prepare to create) the dedicated 3D view
views_by_name = {}
for v in FilteredElementCollector(doc).OfClass(View3D).ToElements():
    if not v.IsTemplate:
        views_by_name[v.Name] = v
existing_view = None
for name in VIEW_NAMES:
    if name in views_by_name:
        existing_view = views_by_name[name]
        break

t = Transaction(doc, "Section Box from Linked Elements")
t.Start()
try:
    if existing_view is not None:
        target_view = existing_view
    else:
        # Find a 3D ViewFamilyType to base the new view on
        vft = None
        for candidate in FilteredElementCollector(doc).OfClass(ViewFamilyType).ToElements():
            if candidate.ViewFamily == ViewFamily.ThreeDimensional:
                vft = candidate
                break

        if vft is None:
            t.RollBack()
            forms.alert("No 3D view family type found in the project.", exitscript=True)

        target_view = View3D.CreateIsometric(doc, vft.Id)
        target_view.Name = NEW_VIEW_NAME

    target_view.IsSectionBoxActive = True
    target_view.SetSectionBox(new_box)
    t.Commit()
except Exception as ex:
    t.RollBack()
    forms.alert("Failed to set section box:\n{}".format(ex), exitscript=True)

# 5. Switch to the 3D view and zoom to fit
uidoc.ActiveView = target_view
uidoc.RefreshActiveView()
for uiview in uidoc.GetOpenUIViews():
    if uiview.ViewId == target_view.Id:
        uiview.ZoomToFit()
        break

if skipped:
    forms.alert(
        "The section box covers {} of {} selected elements. Skipped:\n\n{}".format(
            len(refs) - len(skipped), len(refs), skipped_text(skipped)
        )
    )
