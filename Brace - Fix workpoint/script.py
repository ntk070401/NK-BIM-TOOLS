# -*- coding: utf-8 -*-
"""Snap vertical braces back to their work points while keeping join allowed at both brace ends.

Work point rules (per brace end):
  - Near a column AND a beam -> intersection of column centerline and beam work line
  - Only beams in the plane of the brace are used (beams crossing the brace plane are ignored)
  - Near a beam only (chevron / V / midspan gusset) -> midpoint between the beam's two end work points
    (beam end work point = supporting column centerline when found, else end of beam work line)
    (if the brace end is close to a beam end instead, it snaps to that beam end work point)
  - Near a column only (column base) -> column centerline at the bottom of the column
    (contact with the foundation)
  - Nothing nearby -> end is left unchanged

Select braces first, or run with nothing selected to process all vertical braces in the active view.
"""
__title__ = "Fix Brace\nWorkpoint"
__author__ = "BIM MidLane"

import math

from pyrevit import revit, DB, forms, script
from Autodesk.Revit.DB.Structure import StructuralType, StructuralFramingUtils

doc = revit.doc
uidoc = revit.uidoc

# ------------------------------------------------------------------ settings
SEARCH_RADIUS_MM = 600.0          # search radius around each brace end for beams/columns
MIN_FIX_MM = 0.5                  # deviations smaller than this are ignored
BEAM_WP_MODE = "centroid"         # "centroid" = beam mid-depth / web centerline
                                  # "location" = beam location line as modeled (usually top of steel)
SNAP_COLUMN_ONLY_END = True       # end near a column but no beam: snap to column centerline at column bottom
BEAM_END_SNAP = True              # end near a beam end (no column found): snap to that beam end, not midspan
MAX_MIDSPAN_SHIFT_MM = 1000.0     # beam-only end farther than this from the beam midspan is reported, not moved
IN_PLANE_TOL_DEG = 10.0           # beam must run within this angle of the brace plane to be used
COLUMN_ALIGN_TOL_MM = 100.0       # column centerline must pass this close to the beam work line (or the brace
                                  # plane when there is no beam) to count as a joint column; side posts are ignored
ALLOW_JOIN = True                 # keep join allowed at both brace ends (re-enables it if it was disallowed)
RESET_BRACE_JUSTIFICATION = False # set brace Y/Z justification to Center and Y/Z offsets to 0
MIN_BRACE_SLOPE_DEG = 5.0         # braces flatter than this are treated as horizontal and skipped
REPORT_UNRESOLVED_ENDS = True     # warn when a brace end has no beam/column within the search radius
# ---------------------------------------------------------------------------

FT_PER_MM = 1.0 / 304.8
SEARCH_R = SEARCH_RADIUS_MM * FT_PER_MM
MAX_MIDSPAN_SHIFT = MAX_MIDSPAN_SHIFT_MM * FT_PER_MM
IN_PLANE_COS = math.cos(math.radians(IN_PLANE_TOL_DEG))
COL_TOL = COLUMN_ALIGN_TOL_MM * FT_PER_MM
MIN_FIX = MIN_FIX_MM * FT_PER_MM
MIN_BRACE_LENGTH = 1.0            # feet: a fix that makes a brace shorter than this is not applied
BIC_FRAMING = DB.BuiltInCategory.OST_StructuralFraming
BIC_COLUMNS = DB.BuiltInCategory.OST_StructuralColumns


def eid_int(eid):
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


def to_mm(length_ft):
    return length_ft / FT_PER_MM


# ------------------------------------------------------------------ element helpers
def line_of(el):
    loc = el.Location
    if isinstance(loc, DB.LocationCurve) and isinstance(loc.Curve, DB.Line):
        return loc.Curve
    return None


def is_brace(el):
    return (isinstance(el, DB.FamilyInstance)
            and el.Category is not None
            and eid_int(el.Category.Id) == int(BIC_FRAMING)
            and el.StructuralType == StructuralType.Brace)


def is_vertical_brace(ln):
    d = ln.GetEndPoint(1) - ln.GetEndPoint(0)
    slope = math.degrees(math.atan2(abs(d.Z), math.hypot(d.X, d.Y)))
    return slope >= MIN_BRACE_SLOPE_DEG


def nearby(p, bic, radius):
    r = DB.XYZ(radius, radius, radius)
    flt = DB.BoundingBoxIntersectsFilter(DB.Outline(p - r, p + r))
    return (DB.FilteredElementCollector(doc)
            .OfCategory(bic)
            .WhereElementIsNotElementType()
            .WherePasses(flt)
            .ToElements())


def get_solids(el):
    opt = DB.Options()
    opt.DetailLevel = DB.ViewDetailLevel.Fine
    solids = []
    geo = el.get_Geometry(opt)
    if geo is None:
        return solids
    for g in geo:
        if isinstance(g, DB.Solid) and g.Volume > 1e-9:
            solids.append(g)
        elif isinstance(g, DB.GeometryInstance):
            for gi in g.GetInstanceGeometry():
                if isinstance(gi, DB.Solid) and gi.Volume > 1e-9:
                    solids.append(gi)
    return solids


def material_span(solids, origin, direction, half=20.0):
    """(tmin, tmax) of solid material along a line through origin, measured along direction."""
    probe = DB.Line.CreateBound(origin - direction * half, origin + direction * half)
    opts = DB.SolidCurveIntersectionOptions()
    ts = []
    for s in solids:
        try:
            res = s.IntersectWithCurve(probe, opts)
        except Exception:
            continue
        for i in range(res.SegmentCount):
            seg = res.GetCurveSegment(i)
            for q in (seg.GetEndPoint(0), seg.GetEndPoint(1)):
                ts.append((q - origin).DotProduct(direction))
    if not ts:
        return None
    return min(ts), max(ts)


# ------------------------------------------------------------------ line math (infinite lines)
def closest_on_line(a, b, p):
    d = b - a
    t = (p - a).DotProduct(d) / d.DotProduct(d)
    return a + d * t


def closest_between_lines(a0, a1, b0, b1):
    u = a1 - a0
    v = b1 - b0
    w = a0 - b0
    A = u.DotProduct(u)
    B = u.DotProduct(v)
    C = v.DotProduct(v)
    D = u.DotProduct(w)
    E = v.DotProduct(w)
    den = A * C - B * B
    if abs(den) < 1e-9:
        return None
    s = (B * E - C * D) / den
    t = (A * E - B * D) / den
    return a0 + u * s, b0 + v * t


# ------------------------------------------------------------------ work lines
_beam_cache = {}


def beam_work_line(beam):
    key = eid_int(beam.Id)
    if key in _beam_cache:
        return _beam_cache[key]
    result = None
    ln = line_of(beam)
    if ln is not None:
        p0, p1 = ln.GetEndPoint(0), ln.GetEndPoint(1)
        result = (p0, p1)
        if BEAM_WP_MODE == "centroid":
            solids = get_solids(beam)
            if solids:
                mid = (p0 + p1) * 0.5
                axis = (p1 - p0).Normalize()
                shift = DB.XYZ.Zero
                v = material_span(solids, mid, DB.XYZ.BasisZ)
                if v:
                    shift = DB.XYZ(0, 0, (v[0] + v[1]) * 0.5)
                    side = DB.XYZ.BasisZ.CrossProduct(axis)
                    if side.GetLength() > 1e-6:
                        side = side.Normalize()
                        h = material_span(solids, mid + shift, side)
                        if h:
                            shift = shift + side * ((h[0] + h[1]) * 0.5)
                result = (p0 + shift, p1 + shift)
    _beam_cache[key] = result
    return result


def column_base(col):
    """Point on the column centerline at the bottom of the column (top of foundation)."""
    ax = column_axis(col)
    if ax is None:
        return None
    loc = col.Location
    if isinstance(loc, DB.LocationCurve):
        a, b = ax
        return a if a.Z <= b.Z else b
    bb = col.get_BoundingBox(None)
    if bb is None:
        return None
    return DB.XYZ(ax[0].X, ax[0].Y, bb.Min.Z)


def column_axis(col):
    loc = col.Location
    if isinstance(loc, DB.LocationPoint):
        return loc.Point, loc.Point + DB.XYZ.BasisZ
    if isinstance(loc, DB.LocationCurve) and isinstance(loc.Curve, DB.Line):
        return loc.Curve.GetEndPoint(0), loc.Curve.GetEndPoint(1)
    return None


_beam_end_cache = {}


def beam_end_workpoints(beam):
    """Work points at both beam ends: on the beam work line, at the supporting column centerline
    when a column is found at that end, otherwise at the end of the beam work line."""
    key = eid_int(beam.Id)
    if key in _beam_end_cache:
        return _beam_end_cache[key]
    wl = beam_work_line(beam)
    result = None
    if wl is not None:
        ends = []
        for e in wl:
            best, best_d = e, SEARCH_R
            for c in nearby(e, BIC_COLUMNS, SEARCH_R):
                ax = column_axis(c)
                if ax is None:
                    continue
                res = closest_between_lines(ax[0], ax[1], wl[0], wl[1])
                if res is None or res[0].DistanceTo(res[1]) > COL_TOL:
                    continue
                d = e.DistanceTo(res[1])
                if d <= best_d:
                    best, best_d = res[1], d
            ends.append(best)
        result = (ends[0], ends[1])
    _beam_end_cache[key] = result
    return result


def in_brace_plane(axis, dir_h, plane_pt, line_pt):
    """True if a beam (direction axis through line_pt) lies in the vertical plane of the brace."""
    if dir_h is None:
        return True
    axis_h = DB.XYZ(axis.X, axis.Y, 0)
    if axis_h.GetLength() < 1e-6:
        return False
    if abs(axis_h.Normalize().DotProduct(dir_h)) < IN_PLANE_COS:
        return False
    normal = DB.XYZ(-dir_h.Y, dir_h.X, 0)
    return abs((line_pt - plane_pt).DotProduct(normal)) <= SEARCH_R


def find_workpoint(p, other_end, brace_id):
    """Return (work point or None, description) for brace end p."""
    dir_h = DB.XYZ(other_end.X - p.X, other_end.Y - p.Y, 0)
    dir_h = dir_h.Normalize() if dir_h.GetLength() > 1e-6 else None

    best_beam, best_beam_d = None, SEARCH_R
    for b in nearby(p, BIC_FRAMING, SEARCH_R):
        if eid_int(b.Id) == brace_id:
            continue
        if not isinstance(b, DB.FamilyInstance) or b.StructuralType != StructuralType.Beam:
            continue
        wl = beam_work_line(b)
        if wl is None:
            continue
        seg = wl[1] - wl[0]
        length = seg.GetLength()
        if length < 1e-6:
            continue
        axis = seg.Normalize()
        if not in_brace_plane(axis, dir_h, p, wl[0]):
            continue  # beams crossing the brace plane are never used as the brace work line
        station = (p - wl[0]).DotProduct(axis)
        if station < -SEARCH_R or station > length + SEARCH_R:
            continue
        d = p.DistanceTo(closest_on_line(wl[0], wl[1], p))
        if d <= best_beam_d:
            best_beam, best_beam_d = b, d

    # joint columns only: centerline must meet the beam work line (or lie in the brace plane without a beam)
    wl_b = beam_work_line(best_beam) if best_beam is not None else None
    normal = DB.XYZ(-dir_h.Y, dir_h.X, 0) if dir_h is not None else None
    best_col, best_col_d, best_col_wp = None, SEARCH_R, None
    for c in nearby(p, BIC_COLUMNS, SEARCH_R):
        ax = column_axis(c)
        if ax is None:
            continue
        cwp = None
        if wl_b is not None:
            res = closest_between_lines(ax[0], ax[1], wl_b[0], wl_b[1])
            if res is None or res[0].DistanceTo(res[1]) > COL_TOL:
                continue
            cwp = res[0]
        elif normal is not None and abs((ax[0] - p).DotProduct(normal)) > COL_TOL:
            continue
        d = p.DistanceTo(closest_on_line(ax[0], ax[1], p))
        if d <= best_col_d:
            best_col, best_col_d, best_col_wp = c, d, cwp

    if best_col is not None and best_beam is not None and p.DistanceTo(best_col_wp) <= 1.5 * SEARCH_R:
        return best_col_wp, "column {} x beam {}".format(eid_int(best_col.Id), eid_int(best_beam.Id))

    if best_beam is not None:
        bid = eid_int(best_beam.Id)
        ends = beam_end_workpoints(best_beam)
        near_end = min(ends, key=lambda e: p.DistanceTo(e))
        if BEAM_END_SNAP and p.DistanceTo(near_end) <= SEARCH_R:
            return near_end, "beam {} end".format(bid)
        wp = (ends[0] + ends[1]) * 0.5
        if p.DistanceTo(wp) > MAX_MIDSPAN_SHIFT:
            return None, "beam {} midspan is {:.0f} mm away (> {:.0f} mm limit), not moved".format(
                bid, to_mm(p.DistanceTo(wp)), MAX_MIDSPAN_SHIFT_MM)
        return wp, "beam {} midspan".format(bid)

    if best_col is not None and SNAP_COLUMN_ONLY_END:
        cid = eid_int(best_col.Id)
        base = column_base(best_col)
        if base is not None and p.DistanceTo(base) <= SEARCH_R:
            return base, "column {} base".format(cid)
        ax = column_axis(best_col)
        return closest_on_line(ax[0], ax[1], p), "column {} centerline".format(cid)

    return None, "no beam/column within {:.0f} mm".format(SEARCH_RADIUS_MM)


def deviation_text(p, wp, other_end):
    """Split the move p -> wp into along-frame, out-of-plane and vertical components (mm)."""
    v = wp - p
    dir_h = DB.XYZ(other_end.X - p.X, other_end.Y - p.Y, 0)
    if dir_h.GetLength() > 1e-6:
        dir_h = dir_h.Normalize()
        normal = DB.XYZ(-dir_h.Y, dir_h.X, 0)
        along, out = v.DotProduct(dir_h), v.DotProduct(normal)
    else:
        along, out = math.hypot(v.X, v.Y), 0.0
    return "along frame {:+.1f} / out-of-plane {:+.1f} / vertical {:+.1f} mm".format(
        to_mm(along), to_mm(out), to_mm(v.Z))


# ------------------------------------------------------------------ modification helpers
class _SwallowWarnings(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, fa):
        for f in fa.GetFailureMessages():
            if f.GetSeverity() == DB.FailureSeverity.Warning:
                fa.DeleteWarning(f)
        return DB.FailureProcessingResult.Continue


def set_joins(el, allow):
    """Allow/disallow join at both ends; allow is a bool or a [start, end] pair of bools."""
    flags = allow if isinstance(allow, list) else [allow, allow]
    for end in (0, 1):
        try:
            if flags[end]:
                StructuralFramingUtils.AllowJoinAtEnd(el, end)
            else:
                StructuralFramingUtils.DisallowJoinAtEnd(el, end)
        except Exception:
            pass


def join_states(el):
    """[start, end] join-allowed flags; an end that cannot be read counts as allowed."""
    states = []
    for end in (0, 1):
        try:
            states.append(StructuralFramingUtils.IsJoinAllowedAtEnd(el, end))
        except Exception:
            states.append(True)
    return states


def join_disallowed(el):
    return not all(join_states(el))


def ends_on_target(el, t0, t1):
    ln = line_of(el)
    return (ln is not None
            and ln.GetEndPoint(0).DistanceTo(t0) <= MIN_FIX
            and ln.GetEndPoint(1).DistanceTo(t1) <= MIN_FIX)


def reset_justification(el):
    for bip, val in ((DB.BuiltInParameter.YZ_JUSTIFICATION, 0),
                     (DB.BuiltInParameter.Y_JUSTIFICATION, 1),
                     (DB.BuiltInParameter.Z_JUSTIFICATION, 1)):
        prm = el.get_Parameter(bip)
        if prm is not None and not prm.IsReadOnly:
            prm.Set(val)
    for bip in (DB.BuiltInParameter.Y_OFFSET_VALUE, DB.BuiltInParameter.Z_OFFSET_VALUE):
        prm = el.get_Parameter(bip)
        if prm is not None and not prm.IsReadOnly:
            prm.Set(0.0)


def select(elements):
    ids = [e.Id for e in elements]
    if ids:
        from System.Collections.Generic import List
        uidoc.Selection.SetElementIds(List[DB.ElementId](ids))


def id_list_text(elements, limit=20):
    ids = [str(eid_int(e.Id)) for e in elements]
    text = ", ".join(ids[:limit])
    if len(ids) > limit:
        text += " ... (+{} more)".format(len(ids) - limit)
    return text


# ------------------------------------------------------------------ main
def collect_braces():
    sel_ids = list(uidoc.Selection.GetElementIds())
    if sel_ids:
        elems = [doc.GetElement(i) for i in sel_ids]
    else:
        elems = (DB.FilteredElementCollector(doc, doc.ActiveView.Id)
                 .OfCategory(BIC_FRAMING)
                 .WhereElementIsNotElementType()
                 .ToElements())
    braces = []
    for e in elems:
        if is_brace(e):
            ln = line_of(e)
            if ln is not None and is_vertical_brace(ln):
                braces.append(e)
    return braces


def analyse(braces):
    """Return (items to fix, unresolved, details).

    unresolved is a list of (brace, reasons) for ends that are left unchanged.
    """
    items, unresolved, details = [], [], {}
    for br in braces:
        ln = line_of(br)
        p0, p1 = ln.GetEndPoint(0), ln.GetEndPoint(1)
        bid = eid_int(br.Id)
        w0, info0 = find_workpoint(p0, p1, bid)
        w1, info1 = find_workpoint(p1, p0, bid)
        reasons = ["{}: {}".format(tag, info)
                   for tag, w, info in (("start", w0, info0), ("end", w1, info1)) if w is None]
        t0 = w0 if w0 is not None else p0
        t1 = w1 if w1 is not None else p1
        lines = []
        for tag, p, other, t, info in (("start", p0, p1, t0, info0), ("end", p1, p0, t1, info1)):
            if p.DistanceTo(t) > MIN_FIX:
                lines.append("  {}: {} -> {}".format(tag, info, deviation_text(p, t, other)))
            elif t is p:
                lines.append("  {}: {}".format(tag, info))
        dev = max(p0.DistanceTo(t0), p1.DistanceTo(t1))
        if dev > MIN_FIX and t0.DistanceTo(t1) <= MIN_BRACE_LENGTH:
            reasons = ["both ends would move to almost the same point"]
            lines = ["  " + reasons[0]]
        if reasons:
            unresolved.append((br, reasons))
        details[bid] = lines
        if dev > MIN_FIX and t0.DistanceTo(t1) > MIN_BRACE_LENGTH:
            items.append((br, t0, t1, dev))
        elif ALLOW_JOIN and join_disallowed(br):
            items.append((br, p0, p1, 0.0))
    return items, unresolved, details


def run_check(braces, items, unresolved, details):
    items = [i for i in items if i[3] > MIN_FIX]
    off_ids = set(eid_int(i[0].Id) for i in items)
    flagged = [i[0] for i in items] + [u for u, _ in unresolved if eid_int(u.Id) not in off_ids]
    if not flagged:
        forms.alert("All {} vertical brace(s) are on their work points.".format(len(braces)))
        return
    select(flagged)
    msg = "{} of {} brace(s) are off their work point".format(len(items), len(braces))
    if items:
        msg += " (max {:.1f} mm)".format(to_mm(max(i[3] for i in items)))
    msg += ". They are now selected."
    if REPORT_UNRESOLVED_ENDS and unresolved:
        msg += "\n{} brace(s) have an end that could not be resolved.".format(len(unresolved))
    report = []
    for br in flagged[:8]:
        report.append("Brace {}".format(eid_int(br.Id)))
        report.extend(details.get(eid_int(br.Id), []))
    if len(flagged) > 8:
        report.append("... (+{} more)".format(len(flagged) - 8))
    forms.alert(msg, sub_msg="\n".join(report))


def run_fix(braces, items, unresolved):
    failed = []
    if items:
        t = DB.Transaction(doc, "Fix Brace Workpoints")
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(_SwallowWarnings())
        t.SetFailureHandlingOptions(opts)
        t.Start()
        try:
            applied = []
            for br, t0, t1, _dev in items:
                if br.Pinned:
                    failed.append((br, "pinned"))
                    continue
                joins_before = join_states(br)
                try:
                    if RESET_BRACE_JUSTIFICATION:
                        reset_justification(br)
                    # release joins only while moving the ends, so Revit cannot drag them during the move
                    set_joins(br, False)
                    br.Location.Curve = DB.Line.CreateBound(t0, t1)
                    applied.append((br, t0, t1))
                except Exception as ex:
                    # the move failed: do not leave the brace with its joins released
                    set_joins(br, True if ALLOW_JOIN else joins_before)
                    failed.append((br, str(ex)))
            doc.Regenerate()

            if ALLOW_JOIN:
                for br, _t0, _t1 in applied:
                    set_joins(br, True)
                doc.Regenerate()
                # auto-join may pull some ends off again: re-apply the work points with join allowed
                moved = [a for a in applied if not ends_on_target(*a)]
                for br, t0, t1 in moved:
                    try:
                        br.Location.Curve = DB.Line.CreateBound(t0, t1)
                    except Exception:
                        pass
                if moved:
                    doc.Regenerate()

            for br, t0, t1 in applied:
                if not ends_on_target(br, t0, t1):
                    failed.append((br, "auto-join keeps pulling the end off the work point (join left allowed)"))
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise

    show_unresolved = REPORT_UNRESOLVED_ENDS and unresolved
    failed_ids = set(eid_int(br.Id) for br, _ in failed)
    done = [i for i in items if eid_int(i[0].Id) not in failed_ids]
    n_moved = len([i for i in done if i[3] > MIN_FIX])
    lines = ["{} of {} brace(s) moved to their work points.".format(n_moved, len(braces))]
    if len(done) > n_moved:
        lines.append("{} brace(s) were in place and got join allowed again.".format(
            len(done) - n_moved))
    if not failed and not show_unresolved:
        if not items:
            lines = ["All {} brace(s) are already on their work points.".format(len(braces))]
        forms.alert("\n".join(lines), title="Fix Brace Workpoint", warn_icon=False)
        return

    problem = [f[0] for f in failed]
    if show_unresolved:
        problem += [u for u, _ in unresolved if eid_int(u.Id) not in failed_ids]
    select(problem)
    if failed:
        lines.append("{} brace(s) could not be fixed:".format(len(failed)))
        for br, reason in failed[:15]:
            lines.append("  {} - {}".format(eid_int(br.Id), reason))
        if len(failed) > 15:
            lines.append("  ... (+{} more)".format(len(failed) - 15))
    if show_unresolved:
        lines.append("{} brace(s) have an end that was left unchanged:".format(len(unresolved)))
        for br, reasons in unresolved[:15]:
            lines.append("  {} - {}".format(eid_int(br.Id), "; ".join(reasons)))
        if len(unresolved) > 15:
            lines.append("  ... (+{} more)".format(len(unresolved) - 15))
    forms.alert("\n".join(lines), sub_msg="Affected braces are now selected.")


def main():
    braces = collect_braces()
    if not braces:
        forms.alert("No vertical braces found in the selection or active view.", exitscript=True)

    mode = forms.CommandSwitchWindow.show(
        ["Fix workpoints", "Check only"],
        message="{} vertical brace(s) found.".format(len(braces)))
    if not mode:
        script.exit()

    items, unresolved, details = analyse(braces)
    if mode == "Check only":
        run_check(braces, items, unresolved, details)
    else:
        run_fix(braces, items, unresolved)


main()
