# -*- coding: utf-8 -*-
__title__ = "Update Slab Opening\nfrom Link"
__doc__ = ("Compare each boundary loop of STRC shaft openings with the linked ARCH model "
           "(tolerance 1/256\"). Deviating loops are replaced by the ARCH loop, loops that no "
           "longer exist in ARCH are removed, new ARCH loops are added, and every change is "
           "revision-clouded on a 2D view you choose. STRC floors whose openings are cut by "
           "their own sketch loops (no shaft opening) are updated by editing the floor sketch.")

import math
import traceback
from System.Collections.Generic import List
from Autodesk.Revit.DB import *
from pyrevit import revit, forms, script

doc = revit.doc
output = script.get_output()

# ---------------------------------------------------------------- settings (feet)
TOL = 1.0 / 256.0 / 12.0      # deviation threshold: 1/256"
SEARCH = 3.0 / 12.0           # pairing search padding: 3"
MARGIN = 6.0 / 12.0           # cloud margin around a loop: 6"
CHAIN_TOL = 1.0e-3            # endpoint tolerance when chaining curves into loops
SYM_TOL = 0.05               # feet: how close an existing symbol line must be to a corner to be matched
VIEW_TYPES = (ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.EngineeringPlan,
              ViewType.Section, ViewType.Elevation, ViewType.Detail)


# ---------------------------------------------------------------- geometry helpers
def boundary_curves(op):
    curves = []
    try:
        curves = list(op.BoundaryCurves)
    except Exception:
        pass
    if not curves and op.IsRectBoundary:
        r = op.BoundaryRect
        p0, p1 = r[0], r[1]
        z = p0.Z
        c = [XYZ(p0.X, p0.Y, z), XYZ(p1.X, p0.Y, z), XYZ(p1.X, p1.Y, z), XYZ(p0.X, p1.Y, z)]
        curves = [Line.CreateBound(c[i], c[(i + 1) % 4]) for i in range(4)]
    return curves


def profile_loops(el, xf=None):
    """Boundary loops of a shaft read from its sketch profile (one CurveArray per boundary, so
    several boundaries are always seen). None when the sketch cannot be read."""
    try:
        sk = el.Document.GetElement(el.SketchId)
        loops = []
        for ca in sk.Profile:
            lc = [c.CreateTransformed(xf) if xf else c for c in ca]
            if lc:
                loops.extend(split_loops(lc))
        return loops or None
    except Exception:
        return None


def split_loops(curves):
    """Chain a flat list of curves into closed loops (lists of curves)."""
    left = list(curves)
    loops = []
    while left:
        loop = [left.pop(0)]
        if (not loop[0].IsBound) or loop[0].IsClosed:
            loops.append(loop)
            continue
        start = loop[0].GetEndPoint(0)
        end = loop[0].GetEndPoint(1)
        while left and end.DistanceTo(start) > CHAIN_TOL:
            nxt = None
            for i, c in enumerate(left):
                if not c.IsBound:
                    continue
                if c.GetEndPoint(0).DistanceTo(end) <= CHAIN_TOL:
                    nxt = (i, c)
                    break
                if c.GetEndPoint(1).DistanceTo(end) <= CHAIN_TOL:
                    nxt = (i, c.CreateReversed())
                    break
            if nxt is None:
                break
            left.pop(nxt[0])
            loop.append(nxt[1])
            end = nxt[1].GetEndPoint(1)
        loops.append(loop)
    return loops


def curve_z(c):
    try:
        if c.IsBound:
            return c.GetEndPoint(0).Z
    except Exception:
        pass
    return c.Tessellate()[0].Z


def sample_points(c):
    """Points along a curve: enough to compare lines, arcs, full circles and splines."""
    try:
        if c.IsBound:
            if isinstance(c, Line):
                return [c.GetEndPoint(0), c.Evaluate(0.5, True), c.GetEndPoint(1)]
            return [c.Evaluate(i / 12.0, True) for i in range(13)]
    except Exception:
        pass
    return list(c.Tessellate())      # splines / unbound curves: fall back to tessellation


def key_points(curves):
    pts = []
    for c in curves:
        pts.extend(sample_points(c))
    return pts


def flatten(c):
    return c.CreateTransformed(Transform.CreateTranslation(XYZ(0, 0, -curve_z(c))))


def dist_to_curves(p, curves):
    best = 1.0e9
    for c in curves:
        try:
            r = c.Project(p)
            if r is not None and r.Distance < best:
                best = r.Distance
        except Exception:
            pass
    return best


def one_way(pts, curves):
    return max(dist_to_curves(p, curves) for p in pts)


def deviation(A, B):
    """Max distance (plan view) between two loops, measured point-to-curve both ways."""
    return max(one_way(A.fpts, B.flat), one_way(B.fpts, A.flat))


class Loop(object):
    def __init__(self, parent, curves, idx):
        self.parent = parent
        self.curves = curves
        self.idx = idx
        self.pts = key_points(curves)
        self.flat = [flatten(c) for c in curves]
        self.fpts = key_points(self.flat)
        xs = [p.X for p in self.pts]
        ys = [p.Y for p in self.pts]
        self.minx, self.maxx = min(xs), max(xs)
        self.miny, self.maxy = min(ys), max(ys)
        self.cx = sum(xs) / len(xs)
        self.cy = sum(ys) / len(ys)
        self.z0, self.z1 = parent.z0, parent.z1


class Info(object):
    """One shaft opening element with its boundary loops."""
    is_floor = False

    def __init__(self, el, xf=None):
        self.el = el
        loops_c = profile_loops(el, xf)
        if not loops_c:
            cs = boundary_curves(el)
            loops_c = split_loops([c.CreateTransformed(xf) if xf else c for c in cs])
        self.curves = [c for lc in loops_c for c in lc]
        pts = key_points(self.curves)
        bb = el.get_BoundingBox(None)
        if bb is not None:
            z0, z1 = bb.Min.Z, bb.Max.Z
            if xf:
                z0, z1 = xf.OfPoint(bb.Min).Z, xf.OfPoint(bb.Max).Z
        else:
            zz = [p.Z for p in pts]
            z0, z1 = min(zz), max(zz)
        self.z0, self.z1 = min(z0, z1), max(z0, z1)
        self.loops = [Loop(self, lc, i + 1) for i, lc in enumerate(loops_c)]


errors = []
unread = {"STRC": 0, "ARCH": 0}     # elements that could not be read, per model


def read_failed(tag, text):
    errors.append(text)
    unread[tag] = unread.get(tag, 0) + 1


class Span(object):
    def __init__(self, z0, z1):
        self.z0, self.z1 = z0, z1


def collect(document, xf=None, tag=""):
    res = []
    col = FilteredElementCollector(document).OfCategory(
        BuiltInCategory.OST_ShaftOpening).WhereElementIsNotElementType()
    for e in col:
        if not isinstance(e, Opening):
            continue
        try:
            info = Info(e, xf)
            if not info.loops:
                raise Exception("no boundary found")
            res.append(info)
        except Exception:
            read_failed(tag, "{} {}:\n{}".format(tag, e.Id, traceback.format_exc()))
    return res


# ---------------------------------------------------------------- ARCH floors cut by sketch loops
def _poly(curves):
    pts = []
    for c in curves:
        try:
            pts.extend(list(c.Tessellate()))
        except Exception:
            pass
    return pts


def _inside(x, y, poly):
    """Ray casting point-in-polygon (plan view)."""
    ins = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi, xj, yj = poly[i].X, poly[i].Y, poly[j].X, poly[j].Y
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            ins = not ins
        j = i
    return ins


def floor_sketch_loops(fl):
    """Closed profile loops (lists of curves) of a floor sketch; [] if the floor has no sketch."""
    sk = None
    try:
        sid = fl.SketchId
        if sid is not None and sid != ElementId.InvalidElementId:
            sk = fl.Document.GetElement(sid)
    except Exception:
        pass
    if sk is None:
        try:
            for i in fl.GetDependentElements(ElementClassFilter(Sketch)):
                sk = fl.Document.GetElement(i)
                break
        except Exception:
            pass
    if sk is None:
        return []
    return [[c for c in ca] for ca in sk.Profile]


def floor_hole_loops(fl):
    """Inner loops of the floor sketch = the openings cut in the floor.
    A loop is a hole when it sits inside an odd number of the other loops
    (an island inside a hole is floor again)."""
    loops = floor_sketch_loops(fl)
    if len(loops) < 2:
        return []
    polys = [_poly(l) for l in loops]
    holes = []
    for i, lc in enumerate(loops):
        if not polys[i]:
            continue
        p = polys[i][0]
        depth = sum(1 for j in range(len(loops))
                    if j != i and len(polys[j]) > 2 and _inside(p.X, p.Y, polys[j]))
        if depth % 2 == 1:
            holes.append(lc)
    return holes


class FloorInfo(Info):
    """One ARCH floor: only its hole loops are kept; height = floor thickness (+ FLOOR_Z_PAD)."""
    is_floor = True

    def __init__(self, el, hole_curves, xf=None, pad=0.0):
        self.el = el
        self.curves = []
        loops = []
        for lc in hole_curves:
            t = [c.CreateTransformed(xf) if xf else c for c in lc]
            self.curves.extend(t)
            loops.append(t)
        bb = el.get_BoundingBox(None)
        if bb is not None:
            z0, z1 = bb.Min.Z, bb.Max.Z
            if xf:
                z0, z1 = xf.OfPoint(bb.Min).Z, xf.OfPoint(bb.Max).Z
        else:
            zz = [p.Z for p in key_points(self.curves)]
            z0, z1 = min(zz), max(zz)
        self.z0, self.z1 = min(z0, z1) - pad, max(z0, z1) + pad
        self.loops = [Loop(self, lc, i + 1) for i, lc in enumerate(loops)]


def collect_floor_holes(document, xf=None, tag="", pad=0.0):
    res = []
    for e in FilteredElementCollector(document).OfClass(Floor).WhereElementIsNotElementType():
        try:
            holes = floor_hole_loops(e)
            if holes:
                res.append(FloorInfo(e, holes, xf, pad))
        except Exception:
            read_failed(tag, "{} floor {}:\n{}".format(tag, e.Id, traceback.format_exc()))
    return res


class FloorTarget(object):
    """An STRC floor that can receive a new hole: sketch polygons + height range."""
    def __init__(self, el):
        self.el = el
        self.polys = [_poly(l) for l in floor_sketch_loops(el)]
        bb = el.get_BoundingBox(None)
        if bb is None or not self.polys:
            raise Exception("no sketch / bounding box")
        self.z0, self.z1 = bb.Min.Z, bb.Max.Z

    def has_material_at(self, p):
        n = sum(1 for poly in self.polys if len(poly) > 2 and _inside(p.X, p.Y, poly))
        return n % 2 == 1


def collect_str_floors(document):
    res = []
    for e in FilteredElementCollector(document).OfClass(Floor).WhereElementIsNotElementType():
        try:
            res.append(FloorTarget(e))
        except Exception:
            pass
    return res


def bbox_hit(a, b, pad):
    return not (a.maxx + pad < b.minx or b.maxx + pad < a.minx or
                a.maxy + pad < b.miny or b.maxy + pad < a.miny)


def z_hit(a, b):
    return a.z0 <= b.z1 + TOL and b.z0 <= a.z1 + TOL


def z_near(a, b, tol):
    return a.z0 <= b.z1 + tol and b.z0 <= a.z1 + tol


# ---------------------------------------------------------------- parameter copy
def snapshot(el):
    snap = {}
    for p in el.Parameters:
        try:
            if p.IsReadOnly or not p.HasValue:
                continue
            st = p.StorageType
            if st == StorageType.Double:
                v = p.AsDouble()
            elif st == StorageType.Integer:
                v = p.AsInteger()
            elif st == StorageType.String:
                v = p.AsString()
            elif st == StorageType.ElementId:
                v = p.AsElementId()
            else:
                continue
            snap[p.Definition.Name] = v
        except Exception:
            pass
    return snap


def restore(el, snap):
    for p in el.Parameters:
        try:
            n = p.Definition.Name
            if p.IsReadOnly or n not in snap:
                continue
            p.Set(snap[n])
        except Exception:
            pass


# ---------------------------------------------------------------- rebuild / create / cloud
def level_of(el, bip_name, label):
    p = None
    bip = getattr(BuiltInParameter, bip_name, None)
    if bip is not None:
        p = el.get_Parameter(bip)
    if p is None:
        p = el.LookupParameter(label)
    if p is None:
        raise Exception("Parameter '{}' not found on opening".format(label))
    return doc.GetElement(p.AsElementId())


def pick_levels(z0, z1):
    """STRC base/top levels that enclose the ARCH opening range [z0, z1] (absolute elevations).
    Base = highest level at or below z0, top = lowest level at or above z1; offsets bridge the gap."""
    levels = sorted(FilteredElementCollector(doc).OfClass(Level), key=lambda l: l.Elevation)
    if len(levels) < 2:
        raise Exception("The STRC model needs at least 2 levels")
    below = [l for l in levels if l.Elevation <= z0 + TOL]
    base = below[-1] if below else levels[0]
    above = [l for l in levels if l.Elevation >= z1 - TOL and l.Elevation > base.Elevation]
    top = above[0] if above else levels[-1]
    if top.Elevation <= base.Elevation:
        raise Exception("No STRC level above base level '{}' to use as top".format(base.Name))
    return base, top


def set_param(el, bip_name, label, value, strict=False):
    p = None
    bip = getattr(BuiltInParameter, bip_name, None)
    if bip is not None:
        p = el.get_Parameter(bip)
    if p is None:
        p = el.LookupParameter(label)
    if p is not None and not p.IsReadOnly:
        p.Set(value)
    elif strict:
        raise Exception("Cannot set parameter '{}' on the opening".format(label))


def apply_heights(el, z0, z1):
    """Set Base/Top constraint + offsets so the opening spans absolute elevations z0..z1."""
    base, top = pick_levels(z0, z1)
    set_param(el, "SHAFT_OPENING_BASE_CONSTRAINT", "Base Constraint", base.Id, True)
    set_param(el, "SHAFT_OPENING_TOP_CONSTRAINT", "Top Constraint", top.Id, True)
    doc.Regenerate()
    set_param(el, "SHAFT_OPENING_BASE_OFFSET", "Base Offset", z0 - base.Elevation, True)
    set_param(el, "SHAFT_OPENING_TOP_OFFSET", "Top Offset", z1 - top.Elevation, True)


def curve_array(loops_curves, z):
    """CurveArray of all loops, each moved to elevation z."""
    arr = CurveArray()
    for lc in loops_curves:
        mv = Transform.CreateTranslation(XYZ(0, 0, z - curve_z(lc[0])))
        for c in lc:
            arr.Append(c.CreateTransformed(mv))
    return arr


def rebuild_opening(e, final_loops, heights=None):
    """Delete STRC opening e and recreate it from final_loops (list of curve lists)."""
    old = e.el
    base = level_of(old, "SHAFT_OPENING_BASE_CONSTRAINT", "Base Constraint")
    top = level_of(old, "SHAFT_OPENING_TOP_CONSTRAINT", "Top Constraint")
    if base is None:
        raise Exception("Base constraint missing")
    if top is None:
        # Unconnected top: NewOpening needs a level, so use a temporary one;
        # the original Top Constraint / Unconnected Height are restored below.
        levels = sorted(FilteredElementCollector(doc).OfClass(Level), key=lambda l: l.Elevation)
        above = [l for l in levels if l.Elevation > base.Elevation + 1e-6]
        top = above[0] if above else levels[-1]

    z = curve_z(e.curves[0])
    snap = snapshot(old)
    doc.Delete(old.Id)
    # NewOpening takes ONE closed loop per call: extra boundaries become extra shafts
    new = None
    for lc in final_loops:
        n = doc.Create.NewOpening(base, top, curve_array([lc], z))
        restore(n, snap)
        doc.Regenerate()
        restore(n, snap)
        if heights is not None:
            apply_heights(n, heights[0], heights[1])
        if new is None:
            new = n
    return new


def create_opening(parent, loops, z0=None, z1=None):
    """New STRC opening from ARCH loops of one ARCH element (levels mapped by elevation)."""
    z0 = parent.z0 if z0 is None else z0
    z1 = parent.z1 if z1 is None else z1
    base, top = pick_levels(z0, z1)
    # NewOpening takes ONE closed loop per call: extra boundaries become extra shafts
    first = None
    for l in loops:
        new = doc.Create.NewOpening(base, top, curve_array([l.curves], base.Elevation))
        doc.Regenerate()
        set_param(new, "SHAFT_OPENING_BASE_OFFSET", "Base Offset", z0 - base.Elevation)
        set_param(new, "SHAFT_OPENING_TOP_OFFSET", "Top Offset", z1 - top.Elevation)
        if first is None:
            first = new
    return first


PAPER_MARGIN = 5.0 / 304.8      # cloud margin on the sheet: 5 mm, in feet


def cloud_margin(view):
    """Margin around the changed openings; grows with the view scale so scallops stay clear."""
    try:
        sc = float(view.Scale)
    except Exception:
        sc = 100.0
    return max(MARGIN, sc * PAPER_MARGIN)


def uv_rect(view, pts):
    """Bounding rectangle [u0, u1, v0, v1] of points in the view's own right/up axes."""
    o, r, u = view.Origin, view.RightDirection, view.UpDirection
    us = [(p - o).DotProduct(r) for p in pts]
    vs = [(p - o).DotProduct(u) for p in pts]
    return [min(us), max(us), min(vs), max(vs)]


def merge_rects(rects, gap):
    """Merge rectangles [u0, u1, v0, v1, idents] that overlap or lie within gap of each other."""
    rects = [list(r) for r in rects]
    merged = True
    while merged:
        merged = False
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                if (a[0] - gap <= b[1] and b[0] - gap <= a[1] and
                        a[2] - gap <= b[3] and b[2] - gap <= a[3]):
                    rects[i] = [min(a[0], b[0]), max(a[1], b[1]),
                                min(a[2], b[2]), max(a[3], b[3]), a[4] + b[4]]
                    del rects[j]
                    merged = True
                    break
            if merged:
                break
    return rects


def make_cloud(view, rev, u0, u1, v0, v1):
    """Revision cloud shaped as a rounded rectangle (no sharp corners = no ugly 'ears')."""
    o, r, u = view.Origin, view.RightDirection, view.UpDirection
    w, h = u1 - u0, v1 - v0
    if w < 1e-6 or h < 1e-6:
        raise Exception("view plane does not cut the opening")
    rad = min((w + h) / 12.0, 0.45 * min(w, h))
    k = 0.70710678118

    def P(a, b, z):
        p = o + r * a + u * b
        return XYZ(p.X, p.Y, z) if z is not None else p

    def outline(z):
        return [
            Line.CreateBound(P(u0 + rad, v0, z), P(u1 - rad, v0, z)),
            Arc.Create(P(u1 - rad, v0, z), P(u1, v0 + rad, z),
                       P(u1 - rad + rad * k, v0 + rad - rad * k, z)),
            Line.CreateBound(P(u1, v0 + rad, z), P(u1, v1 - rad, z)),
            Arc.Create(P(u1, v1 - rad, z), P(u1 - rad, v1, z),
                       P(u1 - rad + rad * k, v1 - rad + rad * k, z)),
            Line.CreateBound(P(u1 - rad, v1, z), P(u0 + rad, v1, z)),
            Arc.Create(P(u0 + rad, v1, z), P(u0, v1 - rad, z),
                       P(u0 + rad - rad * k, v1 - rad + rad * k, z)),
            Line.CreateBound(P(u0, v1 - rad, z), P(u0, v0 + rad, z)),
            Arc.Create(P(u0, v0 + rad, z), P(u0 + rad, v0, z),
                       P(u0 + rad - rad * k, v0 + rad - rad * k, z)),
        ]

    zs = [None]
    if isinstance(view, ViewPlan):
        zs = [None, 0.0]
        if view.GenLevel is not None:
            zs.insert(1, view.GenLevel.Elevation)

    last = None
    for z in zs:
        try:
            curves = List[Curve]()
            for c in outline(z):
                curves.Add(c)
            return RevisionCloud.Create(doc, view, rev.Id, curves)
        except Exception as ex:
            last = ex
    raise last


# ---------------------------------------------------------------- STRC floor sketch editing
class _SketchFailures(IFailuresPreprocessor):
    msgs = []

    def PreprocessFailures(self, fa):
        has_err = False
        for m in fa.GetFailureMessages():
            _SketchFailures.msgs.append("{}: {}".format(m.GetSeverity(), m.GetDescriptionText()))
            if m.GetSeverity() == FailureSeverity.Error:
                has_err = True
        fa.DeleteAllWarnings()
        if has_err:
            return FailureProcessingResult.ProceedWithRollBack
        return FailureProcessingResult.Continue


def _flag(obj, name):
    """IsPermitted / IsActive are methods in some Revit versions and properties in others."""
    v = getattr(obj, name)
    return v() if callable(v) else v


def _mid_flat(mc):
    pts = list(mc.GeometryCurve.Tessellate())
    p = pts[len(pts) // 2]
    return XYZ(p.X, p.Y, 0.0)


def _close_scope(scope):
    """Make sure a SketchEditScope is closed: an open one blocks every later change to the document.
    Returns None when closed, otherwise the traceback of the failed Cancel."""
    try:
        active = _flag(scope, "IsActive")
    except Exception:
        active = True
    if not active:
        return None
    try:
        scope.Cancel()
        return None
    except Exception:
        return traceback.format_exc()


def edit_floor_sketch(fl, repl, dels, adds):
    """Edit the sketch of one STRC floor: loops in repl {STRC Loop: ARCH Loop} are replaced by the
    ARCH loop, loops in dels are removed, ARCH loops in adds are added as new holes.
    Runs in its own SketchEditScope (no open transaction)."""
    sk = doc.GetElement(fl.SketchId)
    if sk is None:
        raise Exception("Floor has no sketch")
    scope = SketchEditScope(doc, "Update floor opening from ARCH")
    if not _flag(scope, "IsPermitted"):
        raise Exception("SketchEditScope not permitted: doc.IsModifiable={}, doc.IsReadOnly={} "
                        "(IsModifiable=True means a transaction is open; both False means another "
                        "edit mode is still active)".format(doc.IsModifiable, doc.IsReadOnly))
    scope.Start(sk.Id)
    t = Transaction(doc, "Edit floor sketch")
    _SketchFailures.msgs = []
    try:
        t.Start()
        plane = sk.SketchPlane
        z = plane.GetPlane().Origin.Z
        # read every sketch line first (a deleted element cannot be read any more)
        mcs = []
        for i in sk.GetAllElements():
            m = doc.GetElement(i)
            if isinstance(m, ModelCurve):
                mcs.append((m.Id, _mid_flat(m)))
        kill = {}
        for loop in list(repl.keys()) + list(dels):
            hit = [(mid, p) for mid, p in mcs if dist_to_curves(p, loop.flat) < 1.0e-4]
            if not hit:
                raise Exception("Could not find the sketch lines of loop {}".format(loop.idx))
            for mid, p in hit:
                kill[str(mid)] = mid
        for mid in kill.values():
            if doc.GetElement(mid) is not None:
                doc.Delete(mid)
        for a in list(repl.values()) + list(adds):
            for c in a.curves:
                mv = Transform.CreateTranslation(XYZ(0, 0, z - curve_z(c)))
                doc.Create.NewModelCurve(c.CreateTransformed(mv), plane)
        t.Commit()
        scope.Commit(_SketchFailures())
    except Exception:
        err = traceback.format_exc()
        if _SketchFailures.msgs:
            err += "\nRevit failure messages:\n" + "\n".join(_SketchFailures.msgs)
        try:
            if t.GetStatus() == TransactionStatus.Started:
                t.RollBack()
        except Exception:
            err += "\nRollback problem:\n" + traceback.format_exc()
        cerr = _close_scope(scope)
        if cerr:
            err += "\nCleanup problem (edit mode may still be open):\n" + cerr
        raise Exception(err)


# ---------------------------------------------------------------- STRC shaft sketch editing
def _n_styles(m):
    """Symbolic lines accept line styles, boundary lines do not."""
    try:
        return len(list(m.GetLineStyleIds()))
    except Exception:
        return -1


def _to_plane(c, z):
    return c.CreateTransformed(Transform.CreateTranslation(XYZ(0, 0, z - curve_z(c))))


def _circle_of(curves):
    """(center, radius) when the loop is a circle: arcs of one circle, or a regular many-sided
    polygon that approximates one. None for any other shape."""
    if not curves:
        return None
    arcs = [c for c in curves if isinstance(c, Arc)]
    if len(arcs) == len(curves):
        c0, r0 = arcs[0].Center, arcs[0].Radius
        if not all(abs(a.Radius - r0) < 1e-3 and a.Center.DistanceTo(c0) < 1e-3 for a in arcs):
            return None
        try:
            if all(a.IsBound for a in arcs):
                full = 2.0 * math.pi * r0
                if abs(sum(a.Length for a in arcs) - full) > 0.01 * full:
                    return None                     # only part of a circle
        except Exception:
            pass
        return c0, r0
    if len(curves) >= 8 and all(isinstance(c, Line) for c in curves):
        pts = [c.GetEndPoint(0) for c in curves]
        cx = sum(p.X for p in pts) / len(pts)
        cy = sum(p.Y for p in pts) / len(pts)
        rs = [((p.X - cx) ** 2 + (p.Y - cy) ** 2) ** 0.5 for p in pts]
        r = sum(rs) / len(rs)
        if r > 0 and max(abs(x - r) for x in rs) <= 0.02 * r:
            return XYZ(cx, cy, pts[0].Z), r
    return None


def rect_diagonals(curves):
    """Where the shaft's symbolic X goes: the two diagonals of a 4-line loop (corner 1 to 3 and
    corner 2 to 4), or two diameters of a circular loop turned by CIRCLE_SYMBOL_ANGLE degrees.
    None for any other shape."""
    if len(curves) == 4 and all(isinstance(c, Line) for c in curves):
        p = [c.GetEndPoint(0) for c in curves]
        return [(p[0], p[2]), (p[1], p[3])]
    circ = _circle_of(curves)
    if circ is None:
        return None
    c, r = circ
    a0 = math.radians(CIRCLE_SYMBOL_ANGLE)
    out = []
    for ang in (a0, a0 + math.pi / 2.0):
        dx, dy = math.cos(ang) * r, math.sin(ang) * r
        out.append((XYZ(c.X - dx, c.Y - dy, c.Z), XYZ(c.X + dx, c.Y + dy, c.Z)))
    return out


sym_skipped = []                    # symbolic lines that could not be created for extra boundaries


def edit_shaft_sketch(shaft, final_loops):
    """Edit the sketch of an STRC shaft opening in place: every boundary line is replaced by
    final_loops (list of curve lists) and the shaft's own symbolic lines (the X) are re-pointed at
    the corners of each rectangular loop. Keeps ElementId, parameters and symbolic lines.
    Runs in its own SketchEditScope (no open transaction)."""
    sk = doc.GetElement(shaft.SketchId)
    if sk is None:
        raise Exception("Shaft has no sketch")
    scope = SketchEditScope(doc, "Update shaft opening from ARCH")
    if not _flag(scope, "IsPermitted"):
        raise Exception("SketchEditScope not permitted: doc.IsModifiable={}, doc.IsReadOnly={}".format(
            doc.IsModifiable, doc.IsReadOnly))
    scope.Start(sk.Id)
    t = quiet(Transaction(doc, "Edit shaft sketch"))
    _SketchFailures.msgs = []
    try:
        t.Start()
        plane = sk.SketchPlane
        z = plane.GetPlane().Origin.Z
        sym_ids, bnd_ids = [], []
        for i in sk.GetAllElements():
            m = doc.GetElement(i)
            if isinstance(m, ModelCurve):
                (sym_ids if _n_styles(m) > 0 else bnd_ids).append(m.Id)
        moved = [[_to_plane(c, z) for c in lc] for lc in final_loops]
        diags, manage = [], True
        for lc in moved:
            d = rect_diagonals(lc)
            if d is None:
                manage = False          # round / polygon loop: leave the symbolic lines alone
                break
            diags.extend(d)
        for mid in bnd_ids:
            if doc.GetElement(mid) is not None:
                doc.Delete(mid)
        for lc in moved:
            for c in lc:
                doc.Create.NewModelCurve(c, plane)
        if manage and sym_ids:
            for k, (a, b) in enumerate(diags):
                ln = Line.CreateBound(a, b)
                if k < len(sym_ids):
                    doc.GetElement(sym_ids[k]).SetGeometryCurve(ln, True)
                else:
                    try:
                        new_ids = ElementTransformUtils.CopyElement(doc, sym_ids[0], XYZ(0, 0.5, 0))
                        for i in new_ids:
                            doc.GetElement(i).SetGeometryCurve(ln, True)
                            break
                    except Exception:
                        sym_skipped.append(shaft.Id)    # the boundary is still done
            for mid in sym_ids[len(diags):]:
                if doc.GetElement(mid) is not None:
                    doc.Delete(mid)
        t.Commit()
        scope.Commit(_SketchFailures())
    except Exception:
        err = traceback.format_exc()
        if _SketchFailures.msgs:
            err += "\nRevit failure messages:\n" + "\n".join(_SketchFailures.msgs)
        try:
            if t.GetStatus() == TransactionStatus.Started:
                t.RollBack()
        except Exception:
            err += "\nRollback problem:\n" + traceback.format_exc()
        cerr = _close_scope(scope)
        if cerr:
            err += "\nCleanup problem (edit mode may still be open):\n" + cerr
        raise Exception(err)


def _symbolic_count(shaft):
    try:
        d = shaft.Document
        sk = d.GetElement(shaft.SketchId)
        n = 0
        for i in sk.GetAllElements():
            m = d.GetElement(i)
            if isinstance(m, ModelCurve) and _n_styles(m) > 0:
                n += 1
        return n
    except Exception:
        return 0


def find_template(shafts):
    """An STRC shaft that has symbolic lines (preferably one loop + the two diagonals)."""
    best = None
    for e in shafts:
        n = _symbolic_count(e.el)
        if n >= 2 and len(e.loops) == 1:
            return e
        if n > 0 and best is None:
            best = e
    return best


def create_from_template(tmpl, parent, loops):
    """New STRC shaft = copy of a shaft that has symbolic lines, then boundary, symbolic lines and
    height are set from the ARCH loops. Runs outside any transaction."""
    t = quiet(Transaction(doc, "Copy template shaft"))
    t.Start()
    new = None
    try:
        new = copy_template(tmpl)
        if new is None:
            raise Exception("copying the template did not create a shaft opening")
        t.Commit()
    except Exception:
        try:
            if t.GetStatus() == TransactionStatus.Started:
                t.RollBack()
        except Exception:
            pass
        raise
    try:
        edit_shaft_sketch(new, [l.curves for l in loops])
        t2 = quiet(Transaction(doc, "Set shaft height"))
        t2.Start()
        try:
            apply_heights(new, parent.z0, parent.z1)
            t2.Commit()
        except Exception:
            if t2.GetStatus() == TransactionStatus.Started:
                t2.RollBack()
            raise
    except Exception:
        err = traceback.format_exc()
        if "Cleanup problem" not in err:
            try:
                td = quiet(Transaction(doc, "Remove failed copy"))
                td.Start()
                doc.Delete(new.Id)
                td.Commit()
            except Exception:
                err += "\nCould not remove the half-made copy {}".format(new.Id)
        raise Exception(err)
    return new


def quiet(t):
    """Our copy/edit steps pass through short-lived states; do not show Revit warnings for them
    (errors still roll the step back)."""
    try:
        o = t.GetFailureHandlingOptions()
        o.SetFailuresPreprocessor(_SketchFailures())
        t.SetFailureHandlingOptions(o)
    except Exception:
        pass
    return t


class UseDestinationTypes(IDuplicateTypeNamesHandler):
    """When copying from the link, types that already exist in this model are reused."""
    def OnDuplicateTypeNamesFound(self, args):
        return DuplicateTypeAction.UseDestinationTypes


def copy_template(tmpl):
    """Copy the template shaft (an STRC shaft, or a shaft of the ARCH link) into this model and
    return the new shaft. Needs an open transaction."""
    if getattr(tmpl, "from_link", False):
        opts = CopyPasteOptions()
        opts.SetDuplicateTypeNamesHandler(UseDestinationTypes())
        ids = ElementTransformUtils.CopyElements(
            tmpl.el.Document, List[ElementId]([tmpl.el.Id]), doc,
            Transform.CreateTranslation(XYZ(137.5, 91.3, 0)).Multiply(xf), opts)
    else:
        ids = ElementTransformUtils.CopyElement(doc, tmpl.el.Id, XYZ(137.5, 91.3, 0))
    new = None
    for i in ids:
        m = doc.GetElement(i)
        if isinstance(m, Opening):
            new = m
    if new is None:
        raise Exception("copying the template did not create a shaft opening")
    return new


def create_multi(parent, loops):
    """New shaft holding ALL given boundaries of one ARCH shaft in a single sketch. NewOpening takes
    only one loop, so the shaft is created with the first loop and the other boundaries are added
    by editing its sketch. Runs outside any transaction."""
    t = quiet(Transaction(doc, "Create shaft"))
    t.Start()
    try:
        new = create_opening(parent, loops[:1])
        t.Commit()
    except Exception:
        try:
            if t.GetStatus() == TransactionStatus.Started:
                t.RollBack()
        except Exception:
            pass
        raise
    try:
        edit_shaft_sketch(new, [l.curves for l in loops])
    except Exception:
        err = traceback.format_exc()
        if "Cleanup problem" not in err:
            try:
                td = quiet(Transaction(doc, "Remove failed shaft"))
                td.Start()
                doc.Delete(new.Id)
                td.Commit()
            except Exception:
                err += "\nCould not remove the half-made shaft {}".format(new.Id)
        raise Exception(err)
    return new


def replace_with_template(old, tmpl, final_loops, heights=None):
    """Give a shaft that has no symbolic lines its X: replace it by a copy of a shaft that has them.
    The copy gets the old shaft's boundary (final_loops), parameters and levels; the old shaft is
    deleted (so the ElementId changes). The old shaft goes BEFORE the copy is moved onto its place,
    so Revit never sees two identical shafts in the same spot. Everything is one undo step and is
    rolled back as a whole if any part fails. Runs outside any transaction."""
    snap = snapshot(old.el)
    tg = TransactionGroup(doc, "Add symbolic lines to shaft")
    tg.Start()
    new = None
    try:
        t = quiet(Transaction(doc, "Copy template and remove old shaft"))
        t.Start()
        try:
            new = copy_template(tmpl)
            doc.Delete(old.el.Id)
            t.Commit()
        except Exception:
            if t.GetStatus() == TransactionStatus.Started:
                t.RollBack()
            raise
        edit_shaft_sketch(new, final_loops)
        t2 = quiet(Transaction(doc, "Restore shaft parameters"))
        t2.Start()
        try:
            restore(new, snap)
            doc.Regenerate()
            restore(new, snap)
            if heights is not None:
                apply_heights(new, heights[0], heights[1])
            doc.Regenerate()
            # setting the levels must not have moved the boundary
            want = [flatten(c) for lc in final_loops for c in lc]
            got = [flatten(c) for c in boundary_curves(new)]
            moved = max(one_way(key_points(got), want), one_way(key_points(want), got))
            if moved > 1.0 / 64.0 / 12.0:
                raise Exception("boundary moved by {:.3f} in after setting the levels".format(moved * 12.0))
            t2.Commit()
        except Exception:
            if t2.GetStatus() == TransactionStatus.Started:
                t2.RollBack()
            raise
        tg.Assimilate()
    except Exception:
        err = traceback.format_exc()
        try:
            if tg.GetStatus() == TransactionStatus.Started:
                tg.RollBack()
        except Exception:
            err += "\nCleanup problem (could not roll back):\n" + traceback.format_exc()
        raise Exception(err)
    return new


# ---------------------------------------------------------------- opening symbol lines
def corner_pair(loop):
    """Two opposite corners of a loop in plan: the loop points closest to the bounding-box
    lower-left and upper-right corners. Recomputed from the new boundary, so the line follows."""
    pts = loop.pts
    x0, x1 = min(p.X for p in pts), max(p.X for p in pts)
    y0, y1 = min(p.Y for p in pts), max(p.Y for p in pts)
    a = min(pts, key=lambda p: (p.X - x0) ** 2 + (p.Y - y0) ** 2)
    b = min(pts, key=lambda p: (p.X - x1) ** 2 + (p.Y - y1) ** 2)
    if ((a.X - b.X) ** 2 + (a.Y - b.Y) ** 2) ** 0.5 < 1.0e-3:
        return None
    return (XYZ(a.X, a.Y, 0.0), XYZ(b.X, b.Y, 0.0))


def _d2(p, q):
    return ((p.X - q.X) ** 2 + (p.Y - q.Y) ** 2) ** 0.5


def pair_match(p, q, tol=SYM_TOL):
    return ((_d2(p[0], q[0]) <= tol and _d2(p[1], q[1]) <= tol) or
            (_d2(p[0], q[1]) <= tol and _d2(p[1], q[0]) <= tol))


def view_z_range(view):
    """(lowest, highest) elevation a plan view shows between its cut plane and its view depth,
    None for other views. A ceiling plan looks up, so its view depth is the highest one."""
    if not isinstance(view, ViewPlan):
        return None
    vr = view.GetViewRange()
    far = 1.0e6 if view.ViewType == ViewType.CeilingPlan else -1.0e6

    def z(plane):
        lid = vr.GetLevelId(plane)
        if lid == PlanViewRange.Unlimited:
            return far
        lvl = doc.GetElement(lid)
        if not isinstance(lvl, Level):
            lvl = view.GenLevel
            if lvl is None:
                return far if plane == PlanViewPlane.ViewDepthPlane else 0.0
            others = sorted(l.Elevation for l in FilteredElementCollector(doc).OfClass(Level))
            if lid == PlanViewRange.LevelBelow:
                below = [e for e in others if e < lvl.Elevation - TOL]
                return (below[-1] + vr.GetOffset(plane)) if below else far
            if lid == PlanViewRange.LevelAbove:
                above = [e for e in others if e > lvl.Elevation + TOL]
                return (above[0] + vr.GetOffset(plane)) if above else 1.0e6
        return lvl.Elevation + vr.GetOffset(plane)
    ends = (z(PlanViewPlane.ViewDepthPlane), z(PlanViewPlane.CutPlane))
    return min(ends), max(ends)


# ---------------------------------------------------------------- which view shows which change
class CloudRequest(object):
    """The area of one change: points for the cloud and the heights it is visible at."""
    def __init__(self, *loops):
        self.ident = ""
        self.pts = [p for l in loops for p in l.pts]
        self.z0 = min(l.z0 for l in loops)
        self.z1 = max(l.z1 for l in loops)
        if any(l.parent.is_floor for l in loops):
            # Revit also shows floors that are up to 4 feet below the bottom of the view range
            self.z1 += FLOOR_BELOW_VIEW

    def named(self, ident):
        self.ident = ident
        return self


def height_request(e, target):
    """Cloud area of a shaft whose heights change: visible on the levels it had and gets."""
    req = CloudRequest(*e.loops)
    req.z0, req.z1 = min(e.z0, target.z0), max(e.z1, target.z1)
    return req


class CloudView(object):
    """A 2D view that can receive clouds, with the range and the crop that limit what it shows."""
    def __init__(self, view, sheet=""):
        self.view = view
        self.sheet = sheet
        # a primary view and its dependents show the same clouds
        primary = view.GetPrimaryViewId()
        self.family = str(view.Id if primary == ElementId.InvalidElementId else primary)
        self.zr = view_z_range(view)
        self.crop = None
        if self.zr is not None and view.CropBoxActive:
            box = view.CropBox
            self.crop = (box.Transform.Inverse, box.Min, box.Max)

    def shows(self, req):
        if self.zr is None:
            return True                     # section, elevation, detail: not checked
        if req.z0 > self.zr[1] + TOL or req.z1 < self.zr[0] - TOL:
            return False
        if self.crop is None:
            return True
        inv, lo, hi = self.crop
        pts = [inv.OfPoint(p) for p in req.pts]
        return (min(p.X for p in pts) <= hi.X and max(p.X for p in pts) >= lo.X and
                min(p.Y for p in pts) <= hi.Y and max(p.Y for p in pts) >= lo.Y)


def suggest_views(cloud_views, active, requests):
    """The active view, plus the best matching plan for every change it does not show."""
    def rank(cv):
        v = cv.view
        return (cv.family != active.family, v.ViewType != active.view.ViewType, v.GetTypeId() != active.view.GetTypeId(),
                not cv.sheet, cv.family != str(v.Id), v.Name)
    chosen = [active]
    ranked = sorted((cv for cv in cloud_views if cv is not active and cv.zr is not None), key=rank)
    for req in requests:
        if any(cv.shows(req) for cv in chosen):
            continue
        for cv in ranked:
            if cv.shows(req):
                chosen.append(cv)
                break
    return chosen


def sheet_numbers():
    """View Id text -> number of the sheet the view is placed on."""
    res = {}
    for vp in FilteredElementCollector(doc).OfClass(Viewport):
        sheet = doc.GetElement(vp.SheetId)
        if sheet is not None:
            res[str(vp.ViewId)] = sheet.SheetNumber
    return res


def comments_param(el):
    p = el.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
    if p is None:
        p = el.LookupParameter("Comments")
    return p


def symbol_lines(view):
    res = []
    col = FilteredElementCollector(doc, view.Id).OfCategory(
        BuiltInCategory.OST_Lines).WhereElementIsNotElementType()
    for e in col:
        if not isinstance(e, DetailCurve):
            continue
        p = comments_param(e)
        if p is None or p.AsString() != SYMBOL_TAG:
            continue
        if isinstance(e.GeometryCurve, Line):
            res.append(e)
    return res


def line_style(name):
    if not name:
        return None
    cat = Category.GetCategory(doc, BuiltInCategory.OST_Lines)
    for sc in cat.SubCategories:
        if sc.Name == name:
            return sc.GetGraphicsStyle(GraphicsStyleType.Projection)
    raise Exception("Line style '{}' not found".format(name))


def new_symbol(view, pair, gs):
    zs = [view.Origin.Z]
    if isinstance(view, ViewPlan) and view.GenLevel is not None:
        zs.append(view.GenLevel.Elevation)
    zs.append(0.0)
    last = None
    for z in zs:
        try:
            ln = Line.CreateBound(XYZ(pair[0].X, pair[0].Y, z), XYZ(pair[1].X, pair[1].Y, z))
            dl = doc.Create.NewDetailCurve(view, ln)
            p = comments_param(dl)
            if p is None or p.IsReadOnly:
                raise Exception("Detail lines have no writable Comments parameter")
            p.Set(SYMBOL_TAG)
            if gs is not None:
                dl.LineStyle = gs
            return dl
        except Exception as ex:
            last = ex
    raise last


def sync_symbols(view, targets, moves, removes):
    """targets: [(geometry loop, height loop)] = every opening that exists after the sync;
    moves: [(old loop, new loop)] boundaries that were replaced; removes: [old loop] deleted.
    Existing symbol lines on the old corners are moved to the new corners, lines of deleted
    openings are removed, and missing symbols are created. Returns (created, moved, removed)."""
    zr = view_z_range(view)
    if zr is None:
        return None
    gs = line_style(SYMBOL_STYLE)
    tg = []
    for geo, h in targets:
        if not (h.z0 <= zr[1] + TOL and h.z1 >= zr[0] - TOL):
            continue                                    # opening not cut/seen in this plan
        pr = corner_pair(geo)
        if pr is not None and not any(pair_match(pr, t) for t in tg):
            tg.append(pr)
    mv = [(corner_pair(o), corner_pair(n)) for o, n in moves]
    rm = [corner_pair(l) for l in removes]
    sat = [False] * len(tg)
    created = moved = removed = 0
    for e in symbol_lines(view):
        c = e.GeometryCurve
        ep = (c.GetEndPoint(0), c.GetEndPoint(1))
        hit = [i for i, t in enumerate(tg) if pair_match(ep, t)]
        try:
            if hit:
                sat[hit[0]] = True
                continue
            newp = None
            for o, n in mv:
                if o is not None and n is not None and pair_match(ep, o):
                    newp = n
                    break
            if newp is not None:
                z = ep[0].Z
                e.GeometryCurve = Line.CreateBound(XYZ(newp[0].X, newp[0].Y, z),
                                                   XYZ(newp[1].X, newp[1].Y, z))
                moved += 1
                for i, t in enumerate(tg):
                    if pair_match(newp, t):
                        sat[i] = True
                continue
            if any(r is not None and pair_match(ep, r) for r in rm):
                doc.Delete(e.Id)
                removed += 1
        except Exception:
            failed.append(("SYMBOL", "line {}".format(e.Id), traceback.format_exc()))
    for i, t in enumerate(tg):
        if sat[i]:
            continue
        st = SubTransaction(doc)
        st.Start()
        try:
            new_symbol(view, t, gs)
            st.Commit()
            created += 1
        except Exception:
            st.RollBack()
            failed.append(("SYMBOL", "new line", traceback.format_exc()))
    return created, moved, removed


# ---------------------------------------------------------------- UI (WPF)
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Data")
from System import Type
from System.Data import DataTable
from System.Windows import FontWeights, SystemParameters, Visibility
from System.Windows.Controls import ListBoxItem, StackPanel, TextBlock
from System.Windows.Media import BrushConverter

_brush = BrushConverter()


def brush(hex_color):
    return _brush.ConvertFromString(hex_color)


STYLES_XAML = """
    <Style x:Key="PrimaryButton" TargetType="Button">
      <Setter Property="Foreground" Value="White"/>
      <Setter Property="Background" Value="#0F6CBD"/>
      <Setter Property="Padding" Value="22,8"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" CornerRadius="6"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#0B5CA3"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="bd" Property="Background" Value="#B8C4D0"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="GhostButton" TargetType="Button">
      <Setter Property="Foreground" Value="#374151"/>
      <Setter Property="Background" Value="White"/>
      <Setter Property="Padding" Value="22,8"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" CornerRadius="6"
                    BorderBrush="#D0D5DD" BorderThickness="1" Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#F3F4F6"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
"""

PICKER_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="STRC to ARCH" Width="440" Height="500" MinWidth="360" MinHeight="380"
        WindowStartupLocation="CenterScreen" ShowInTaskbar="False"
        Background="White" FontFamily="Segoe UI" FontSize="13">
  <Window.Resources>
""" + STYLES_XAML + """
    <Style TargetType="ListBoxItem">
      <Setter Property="Padding" Value="12,8"/>
      <Setter Property="Margin" Value="0,0,0,2"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ListBoxItem">
            <Border x:Name="bd" CornerRadius="6" Background="Transparent"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#F0F6FC"/>
              </Trigger>
              <Trigger Property="IsSelected" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#D9EAFB"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <Grid Margin="24,22,24,20">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <StackPanel Grid.Row="0">
      <TextBlock x:Name="hdr_title" Text="Where should the clouds go?" FontSize="18" FontWeight="SemiBold"
                 Foreground="#111827"/>
      <TextBlock x:Name="hdr_sub" Text="Pick the 2D view that will show the changed openings."
                 Foreground="#6B7280" Margin="0,4,0,0"/>
    </StackPanel>
    <Border Grid.Row="1" Margin="0,16,0,10" BorderBrush="#D0D5DD" BorderThickness="1"
            CornerRadius="6" Background="#F9FAFB">
      <TextBox x:Name="search" BorderThickness="0" Background="Transparent" Padding="10,8"
               TextChanged="search_changed" ToolTip="Type to filter views"/>
    </Border>
    <ListBox x:Name="lst" Grid.Row="2" BorderThickness="0" Background="Transparent"
             MouseDoubleClick="list_dblclick" SelectionChanged="selection_changed"/>
    <StackPanel Grid.Row="3" Orientation="Horizontal" HorizontalAlignment="Right"
                Margin="0,16,0,0">
      <Button Content="Cancel" Style="{StaticResource GhostButton}" IsCancel="True"
              Click="cancel_click" Margin="0,0,10,0"/>
      <Button x:Name="btn_ok" Content="Select" Style="{StaticResource PrimaryButton}"
              IsDefault="True" Click="select_click"/>
    </StackPanel>
  </Grid>
</Window>
"""

RESULT_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="STRC to ARCH" Width="420" SizeToContent="Height" ResizeMode="NoResize"
        WindowStartupLocation="CenterScreen" ShowInTaskbar="False"
        Background="White" FontFamily="Segoe UI" FontSize="13">
  <Window.Resources>
""" + STYLES_XAML + """
  </Window.Resources>
  <StackPanel Margin="26,24,26,22">
    <StackPanel Orientation="Horizontal">
      <Border x:Name="badge" Width="40" Height="40" CornerRadius="20" Background="#DFF3E7">
        <TextBlock x:Name="badge_icon" Text="&#x2713;" FontSize="20" FontWeight="Bold"
                   Foreground="#1E8E4E" HorizontalAlignment="Center" VerticalAlignment="Center"/>
      </Border>
      <StackPanel Margin="14,0,0,0" VerticalAlignment="Center">
        <TextBlock x:Name="title" Text="Sync complete" FontSize="18" FontWeight="SemiBold"
                   Foreground="#111827"/>
        <TextBlock x:Name="subtitle" Foreground="#6B7280" Margin="0,2,0,0"
                   TextWrapping="Wrap" MaxWidth="300"/>
      </StackPanel>
    </StackPanel>
    <UniformGrid Columns="3" Margin="-4,20,-4,0">
      <Border Background="#F3F4F6" CornerRadius="8" Margin="4" Padding="14,12">
        <StackPanel>
          <TextBlock x:Name="n_upd" FontSize="26" FontWeight="SemiBold" Foreground="#0F6CBD"/>
          <TextBlock Text="Updated" Foreground="#6B7280"/>
        </StackPanel>
      </Border>
      <Border Background="#F3F4F6" CornerRadius="8" Margin="4" Padding="14,12">
        <StackPanel>
          <TextBlock x:Name="n_rem" FontSize="26" FontWeight="SemiBold" Foreground="#B54708"/>
          <TextBlock Text="Removed" Foreground="#6B7280"/>
        </StackPanel>
      </Border>
      <Border Background="#F3F4F6" CornerRadius="8" Margin="4" Padding="14,12">
        <StackPanel>
          <TextBlock x:Name="n_add" FontSize="26" FontWeight="SemiBold" Foreground="#1E8E4E"/>
          <TextBlock Text="Added" Foreground="#6B7280"/>
        </StackPanel>
      </Border>
    </UniformGrid>
    <Border x:Name="note_box" Visibility="Collapsed" Background="#FEF3F2" CornerRadius="8"
            Padding="14,10" Margin="0,12,0,0">
      <TextBlock x:Name="note" TextWrapping="Wrap" Foreground="#B42318"/>
    </Border>
    <Button Content="OK" Style="{StaticResource PrimaryButton}" HorizontalAlignment="Right"
            Margin="0,22,0,0" IsDefault="True" IsCancel="True" Click="ok_click"/>
  </StackPanel>
</Window>
"""


CHECK_COLUMN = """
        <DataGridTemplateColumn Header="Apply" SortMemberPath="Apply" Width="Auto" MinWidth="52">
          <DataGridTemplateColumn.CellTemplate>
            <DataTemplate>
              <CheckBox HorizontalAlignment="Center" VerticalAlignment="Center"
                        IsChecked="{Binding Apply, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"/>
            </DataTemplate>
          </DataGridTemplateColumn.CellTemplate>
        </DataGridTemplateColumn>
"""

GRID_OPTIONS = """AutoGenerateColumns="False" CanUserAddRows="False" CanUserDeleteRows="False"
              CanUserResizeRows="False" SelectionMode="Extended" SelectionUnit="FullRow"
              HeadersVisibility="Column" GridLinesVisibility="Horizontal"
              HorizontalGridLinesBrush="#E5E7EB" BorderBrush="#D0D5DD" Background="White"
              RowHeaderWidth="0" """

PREVIEW_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="STRC to ARCH" WindowStartupLocation="CenterScreen" ShowInTaskbar="False"
        ResizeMode="CanResizeWithGrip" Background="White" FontFamily="Segoe UI" FontSize="13">
  <Window.Resources>
""" + STYLES_XAML + """
    <Style x:Key="Cell" TargetType="TextBlock">
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="TextWrapping" Value="Wrap"/>
      <Setter Property="Margin" Value="6,4"/>
    </Style>
  </Window.Resources>
  <Grid Margin="20,16,20,16">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="3*" MinHeight="90"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="2*" MinHeight="70"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <TextBlock x:Name="heading" Text="Review the changes" FontSize="18" FontWeight="SemiBold"
               Foreground="#111827"/>
    <Border x:Name="warn_box" Grid.Row="1" Visibility="Collapsed" Background="#FEF3F2"
            CornerRadius="6" Padding="12,8" Margin="0,10,0,0">
      <TextBlock x:Name="warn_text" TextWrapping="Wrap" Foreground="#B42318"/>
    </Border>
    <WrapPanel Grid.Row="2" Margin="0,10,0,6">
      <Button Content="Check All" Padding="10,3" Margin="0,0,6,4" Click="check_all_click"/>
      <Button Content="Check None" Padding="10,3" Margin="0,0,6,4" Click="check_none_click"/>
      <Button Content="Check Highlighted" Padding="10,3" Margin="0,0,6,4"
              Click="check_selected_click"/>
      <Button Content="Uncheck Highlighted" Padding="10,3" Margin="0,0,6,4"
              Click="uncheck_selected_click"/>
      <Button Content="Uncheck Removals" Padding="10,3" Margin="0,0,6,4"
              Click="uncheck_removals_click"/>
    </WrapPanel>
    <DataGrid x:Name="changes_grid" Grid.Row="3" """ + GRID_OPTIONS + """>
      <DataGrid.Columns>""" + CHECK_COLUMN + """
        <DataGridTextColumn Header="Change" Binding="{Binding Change}" IsReadOnly="True"
                            Width="Auto" MinWidth="80" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Element" Binding="{Binding Element}" IsReadOnly="True"
                            Width="2*" MinWidth="130" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Level" Binding="{Binding Level}" IsReadOnly="True"
                            Width="2*" MinWidth="110" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Size (ft)" Binding="{Binding Size}" IsReadOnly="True"
                            Width="Auto" MinWidth="90" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Details" Binding="{Binding Details}" IsReadOnly="True"
                            Width="3*" MinWidth="160" ElementStyle="{StaticResource Cell}"/>
      </DataGrid.Columns>
    </DataGrid>
    <TextBlock Grid.Row="4" Text="Views that receive the revision clouds" FontWeight="SemiBold"
               Foreground="#111827" Margin="0,12,0,6"/>
    <DataGrid x:Name="views_grid" Grid.Row="5" """ + GRID_OPTIONS + """>
      <DataGrid.Columns>""" + CHECK_COLUMN + """
        <DataGridTextColumn Header="View" Binding="{Binding View}" IsReadOnly="True"
                            Width="3*" MinWidth="160" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Type" Binding="{Binding Type}" IsReadOnly="True"
                            Width="Auto" MinWidth="100" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Level" Binding="{Binding Level}" IsReadOnly="True"
                            Width="2*" MinWidth="100" ElementStyle="{StaticResource Cell}"/>
        <DataGridTextColumn Header="Sheet" Binding="{Binding Sheet}" IsReadOnly="True"
                            Width="Auto" MinWidth="80" ElementStyle="{StaticResource Cell}"/>
      </DataGrid.Columns>
    </DataGrid>
    <DockPanel Grid.Row="6" Margin="0,12,0,0" LastChildFill="True">
      <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
        <Button Content="Cancel" Style="{StaticResource GhostButton}" IsCancel="True"
                Click="cancel_click" Margin="10,0,10,0"/>
        <Button x:Name="btn_apply" Content="Apply" Style="{StaticResource PrimaryButton}"
                Click="apply_click"/>
      </StackPanel>
      <TextBlock x:Name="count_text" VerticalAlignment="Center" TextWrapping="Wrap"
                 Foreground="#374151"/>
    </DockPanel>
  </Grid>
</Window>
"""


class Change(object):
    """One row of the preview. keep(): takes the change out of the run when it is not ticked."""
    def __init__(self, kind, element, loops, details, keep, ticked=True, cloud=True):
        self.kind = kind
        self.element = element
        self.details = details
        self.keep = keep
        self.ticked = ticked
        self.level = level_text(min(l.z0 for l in loops), max(l.z1 for l in loops))
        self.size = _size(loops[0]) if len(loops) == 1 else "{} boundaries".format(len(loops))
        self.request = CloudRequest(*loops) if cloud else None


def new_table(*names):
    """DataTable with a tick column; every other column is text."""
    table = DataTable("Rows")
    table.Columns.Add("Apply", Type.GetType("System.Boolean"))
    table.Columns.Add("Index", Type.GetType("System.Int32"))
    for name in names:
        table.Columns.Add(name, Type.GetType("System.String"))
    return table


def add_row(table, index, ticked, **values):
    row = table.NewRow()
    row["Apply"] = bool(ticked)
    row["Index"] = index
    for name, value in values.items():
        row[name] = value
    table.Rows.Add(row)


def ticked_rows(table):
    return [int(row["Index"]) for row in table.Rows if row["Apply"] == True]


class PreviewWindow(forms.WPFWindow):
    """Every detected change and the views for the clouds, each with a tick box."""
    def __init__(self, changes, cloud_views, chosen, warning):
        forms.WPFWindow.__init__(self, PREVIEW_XAML, literal_string=True)
        area = SystemParameters.WorkArea                # already in scaled units
        self.Width = min(1100.0, area.Width * 0.94)
        self.Height = min(760.0, area.Height * 0.92)
        self.changes = changes
        self.cloud_views = cloud_views
        self.accepted = False
        self.busy = True
        # which views show which change, worked out once so that ticking stays fast
        self.shown_in = [set(j for j, cv in enumerate(cloud_views)
                             if c.request is not None and cv.shows(c.request)) for c in changes]

        self.changes_table = new_table("Change", "Element", "Level", "Size", "Details")
        for i, c in enumerate(changes):
            add_row(self.changes_table, i, c.ticked, Change=c.kind, Element=c.element,
                    Level=c.level, Size=c.size, Details=c.details)
        self.views_table = new_table("View", "Type", "Level", "Sheet")
        for j, cv in enumerate(cloud_views):
            level = getattr(cv.view, "GenLevel", None)
            add_row(self.views_table, j, cv in chosen, View=cv.view.Name,
                    Type=VIEW_KINDS.get(cv.view.ViewType, str(cv.view.ViewType)),
                    Level=level.Name if level is not None else "", Sheet=cv.sheet)
        self.changes_grid.ItemsSource = self.changes_table.DefaultView
        self.views_grid.ItemsSource = self.views_table.DefaultView
        if warning:
            self.warn_text.Text = warning
            self.warn_box.Visibility = Visibility.Visible
        self.changes_table.ColumnChanged += self.on_ticked
        self.views_table.ColumnChanged += self.on_ticked
        self.busy = False
        self.update_count()

    def update_count(self):
        ticked = ticked_rows(self.changes_table)
        views = set(ticked_rows(self.views_table))
        text = "{} of {} change(s) ticked, {} of them removal(s).".format(
            len(ticked), len(self.changes),
            len([i for i in ticked if self.changes[i].kind == REMOVE]))
        hidden = [i for i in ticked if self.changes[i].request is not None
                  and not (self.shown_in[i] & views)]
        if hidden:
            text += "\n{} ticked change(s) are not visible in any ticked view: no cloud.".format(
                len(hidden))
        self.count_text.Text = text
        self.btn_apply.IsEnabled = bool(ticked)

    def on_ticked(self, sender, args):
        if not self.busy:
            self.update_count()

    def set_rows(self, rows, value):
        self.busy = True
        try:
            for row in list(rows):
                row["Apply"] = value
                row.EndEdit()
        finally:
            self.busy = False
        self.update_count()

    def check_all_click(self, sender, args):
        self.set_rows(self.changes_table.Rows, True)

    def check_none_click(self, sender, args):
        self.set_rows(self.changes_table.Rows, False)

    def check_selected_click(self, sender, args):
        self.set_rows(self.changes_grid.SelectedItems, True)

    def uncheck_selected_click(self, sender, args):
        self.set_rows(self.changes_grid.SelectedItems, False)

    def uncheck_removals_click(self, sender, args):
        self.set_rows([r for r in self.changes_table.Rows if r["Change"] == REMOVE], False)

    def apply_click(self, sender, args):
        for grid in (self.changes_grid, self.views_grid):
            grid.CommitEdit()                           # the cell, then the row
            grid.CommitEdit()
        self.accepted = True
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


class ViewPicker(forms.WPFWindow):
    def __init__(self, entries, title, subtitle):
        forms.WPFWindow.__init__(self, PICKER_XAML, literal_string=True)
        self.entries = entries            # list of (name, kind, object)
        self.result = None
        self.hdr_title.Text = title
        self.hdr_sub.Text = subtitle
        self.fill("")
        self.search.Focus()

    def fill(self, text):
        self.lst.Items.Clear()
        t = (text or "").lower().strip()
        for name, kind, v in self.entries:
            if t and t not in name.lower() and t not in kind.lower():
                continue
            item = ListBoxItem()
            sp = StackPanel()
            a = TextBlock()
            a.Text = name
            a.FontWeight = FontWeights.SemiBold
            a.Foreground = brush("#111827")
            b = TextBlock()
            b.Text = kind
            b.FontSize = 11.5
            b.Foreground = brush("#6B7280")
            sp.Children.Add(a)
            sp.Children.Add(b)
            item.Content = sp
            item.Tag = v
            self.lst.Items.Add(item)
        if self.lst.Items.Count:
            self.lst.SelectedIndex = 0

    def accept(self):
        it = self.lst.SelectedItem
        if it is not None:
            self.result = it.Tag
            self.Close()

    def search_changed(self, sender, args):
        self.fill(self.search.Text)

    def selection_changed(self, sender, args):
        self.btn_ok.IsEnabled = self.lst.SelectedItem is not None

    def list_dblclick(self, sender, args):
        self.accept()

    def select_click(self, sender, args):
        self.accept()

    def cancel_click(self, sender, args):
        self.Close()


def pick_item(entries, title, subtitle):
    w = ViewPicker(entries, title, subtitle)
    w.ShowDialog()
    return w.result


def pick_view(entries):
    return pick_item(entries, "Where should the clouds go?",
                     "Pick the 2D view that will show the changed openings.")


class ResultWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, RESULT_XAML, literal_string=True)

    def ok_click(self, sender, args):
        self.Close()


def show_result(n_upd, n_rem, n_add, cloud_text, note=None, ok=True, sym=None):
    w = ResultWindow()
    w.n_upd.Text = str(n_upd)
    w.n_rem.Text = str(n_rem)
    w.n_add.Text = str(n_add)
    w.subtitle.Text = cloud_text
    if sym:
        w.subtitle.Text += "\n" + sym
    if not ok:
        w.title.Text = "Finished with issues"
        w.badge.Background = brush("#FDECEA")
        w.badge_icon.Text = "!"
        w.badge_icon.Foreground = brush("#B42318")
    if note:
        w.note.Text = note
        w.note_box.Visibility = Visibility.Visible
    w.ShowDialog()


# ---------------------------------------------------------------- options
VERBOSE = False     # True: also print the full tables in the pyRevit output window
DEBUG = False       # True: only print what the tool sees and why (output window), change NOTHING
FLOOR_HOLE_COVERS_SHAFT = False   # True: an STRC floor-sketch hole counts as 'already there' for an ARCH shaft loop, so no shaft is created for it
AUTO_REMOVE = True  # True: removals are ticked in the preview, False: they are listed but not ticked
SYNC_HEIGHTS = True  # True: also sync Base/Top constraint (absolute heights) with ARCH
HEIGHT_TOL = 1.0 / 64.0 / 12.0   # height difference that counts as a change: 1/64"
SHAFT_INPLACE = True    # True: edit the shaft sketch in place and keep/redraw its symbolic X lines
USE_ARCH_TEMPLATE = True    # True: when STRC has no shaft with symbolic lines, copy one from the ARCH link instead
ADD_MISSING_SYMBOLIC = True   # True: a rectangular or round STRC shaft without symbolic lines is replaced by a copy of one that has them
CIRCLE_SYMBOL_ANGLE = 45.0    # degrees: first diameter of the X in a round opening (45 = X, 0 = +)
STRC_FLOOR_HOLES = True   # True: STRC floors cut by their own sketch loops are synced to ARCH
                          #       (the floor sketch is edited, no shaft opening is created)
ARCH_FLOOR_HOLES = True   # True: ARCH floors cut by their sketch loops count as ARCH openings
                          #       (new ones are added to the matching STRC floor sketch)
FLOOR_Z_TOL = 0.5         # feet: floor-vs-floor height tolerance (ARCH finish vs STRC slab)
FLOOR_Z_PAD = 0.0    # (ARCH_FLOOR_HOLES only) feet added above AND below an ARCH floor
FLOOR_BELOW_VIEW = 4.0    # feet: a floor this far below the view range still counts as visible in a plan
FLOOR_MERGE_GAP = 1.0 / 12.0     # same-shape floor holes with heights within 1" become one opening
SYMBOL_LINES = False             # True: keep a DETAIL line across two corners of every opening (view-based, not the shaft symbolic line)
SYMBOL_STYLE = None              # line style name for the symbol lines, e.g. "Medium Lines" (None = current)
SYMBOL_TAG = "OPENING_SYMBOL"    # written in the line's Comments so the tool can find its own lines

# ---------------------------------------------------------------- context (dialogs only when ambiguous)
# Revit refuses document changes while the user is inside an edit mode (editing a shaft/floor
# boundary, in-place family, group...). Detect it now, before any dialog or any change is made.
try:
    _t = Transaction(doc, "Check document is editable")
    _t.Start()
    _t.RollBack()
except Exception:
    forms.alert("Revit is not accepting changes right now.\n\n"
                "Finish or cancel the current edit mode first (green check or red X in the ribbon, "
                "e.g. when editing a shaft opening or floor boundary), then run the tool again.",
                title="STRC to ARCH", exitscript=True)

# A SketchEditScope that an earlier failed run left open keeps Revit in sketch edit mode:
# transactions still work, but no new floor sketch can be edited.
_sketch_ok = True
try:
    _sketch_ok = _flag(SketchEditScope(doc, "Check sketch editing"), "IsPermitted")
except Exception:
    pass
if not _sketch_ok:
    forms.alert("Revit is already in an edit mode (most likely a floor or shaft sketch left open "
                "by an earlier run), or a transaction is still open.\n\n"
                "Press Esc a few times and click the red X in the ribbon "
                "(Modify | Edit Boundary), then run the tool again.\n"
                "If you cannot find any open edit mode: close the project WITHOUT saving "
                "(or save under a new name first) and reopen it.",
                title="STRC to ARCH", exitscript=True)

links = [l for l in FilteredElementCollector(doc).OfClass(RevitLinkInstance)
         if l.GetLinkDocument() is not None]
if not links:
    forms.alert("No loaded Revit link found.", exitscript=True)
link_entries = sorted([(l.Name, "Linked model: " + l.GetLinkDocument().Title, l) for l in links],
                      key=lambda t: t[0])
link = pick_item(link_entries, "Which ARCH link?",
                 "Pick the linked model to compare your openings against.")
if link is None:
    script.exit()
ldoc = link.GetLinkDocument()
xf = link.GetTotalTransform()

VIEW_KINDS = {ViewType.FloorPlan: "Floor plan", ViewType.CeilingPlan: "Ceiling plan",
              ViewType.EngineeringPlan: "Structural plan", ViewType.Section: "Section",
              ViewType.Elevation: "Elevation", ViewType.Detail: "Detail view"}

# clouds go on the view you are working in (a list only appears if it is not a 2D view)
av = doc.ActiveView
if (not av.IsTemplate) and av.ViewType in VIEW_TYPES:
    cloud_view = av
else:
    plan_types = (ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.EngineeringPlan)
    entries = [(v.Name, VIEW_KINDS.get(v.ViewType, str(v.ViewType)), v)
               for v in FilteredElementCollector(doc).OfClass(View)
               if not v.IsTemplate and v.ViewType in VIEW_TYPES]
    entries.sort(key=lambda t: (0 if t[2].ViewType in plan_types else 1, t[0]))
    cloud_view = pick_view(entries)
    if cloud_view is None:
        script.exit()

# latest revision that is not issued yet (clouds cannot go on an issued revision)
open_revs = [doc.GetElement(rid) for rid in Revision.GetAllRevisionIds(doc)]
open_revs = [r for r in open_revs if not r.Issued]
if not open_revs:
    forms.alert("No unissued revision found. Add or un-issue a revision in "
                "Manage > Sheet Issues/Revisions first.", exitscript=True)
rev = max(open_revs, key=lambda r: r.SequenceNumber)

# ---------------------------------------------------------------- scan (loop level)
strc = collect(doc, None, "STRC")
arch = collect(ldoc, xf, "ARCH")
if ARCH_FLOOR_HOLES:
    arch = arch + collect_floor_holes(ldoc, xf, "ARCH", FLOOR_Z_PAD)
str_floors = collect_floor_holes(doc, None, "STRC") if STRC_FLOOR_HOLES else []
s_loops = [l for e in strc for l in e.loops]
f_loops = [l for e in str_floors for l in e.loops]      # STRC floor sketch holes
str_all = collect_str_floors(doc) if STRC_FLOOR_HOLES else []
a_loops = [l for e in arch for l in e.loops]

if errors:
    output.print_md("**Could not read {} element(s):**".format(len(errors)))
    for m in errors[:10]:
        output.print_code(m)
if not arch:
    n_fl = FilteredElementCollector(ldoc).OfClass(Floor).GetElementCount()
    forms.alert("No shaft openings or floor holes found in the ARCH link "
                "({} floors there).".format(n_fl), exitscript=True)

cands = []
for si, s in enumerate(s_loops):
    for ai, a in enumerate(a_loops):
        if z_hit(s, a) and bbox_hit(s, a, SEARCH):
            d = ((s.cx - a.cx) ** 2 + (s.cy - a.cy) ** 2) ** 0.5
            cands.append((d, 1 if a.parent.is_floor else 0, si, ai))
cands.sort()

used_s, used_a, pairs = set(), set(), []
for d, fl_rank, si, ai in cands:
    if si in used_s or ai in used_a:
        continue
    used_s.add(si)
    used_a.add(ai)
    pairs.append((s_loops[si], a_loops[ai]))

# STRC floor sketch holes: each pairs with the closest ARCH loop at its height. Many floors can pair
# with the same ARCH loop (one ARCH shaft cuts several floors), so ARCH loops are not consumed.
f_pairs, f_unmatched = [], []
for f in f_loops:
    best = None
    for ai, a in enumerate(a_loops):
        ok = z_near(f, a, FLOOR_Z_TOL) if a.parent.is_floor else z_hit(f, a)
        if ok and bbox_hit(f, a, SEARCH):
            d = ((f.cx - a.cx) ** 2 + (f.cy - a.cy) ** 2) ** 0.5
            if best is None or d < best[0]:
                best = (d, ai)
    if best is None:
        f_unmatched.append(f)
    else:
        if FLOOR_HOLE_COVERS_SHAFT or a_loops[best[1]].parent.is_floor:
            used_a.add(best[1])
        f_pairs.append((f, a_loops[best[1]]))
f_changed = []                                      # (floor loop, arch loop, deviation)
for f, a in f_pairs:
    dev = deviation(f, a)
    if dev > TOL:
        f_changed.append((f, a, dev))

changed = []                                        # (strc loop, arch loop, deviation)
for s, a in pairs:
    dev = deviation(s, a)
    if dev > TOL:
        changed.append((s, a, dev))
del_loops = [l for i, l in enumerate(s_loops) if i not in used_s]   # not in ARCH any more
new_loops = [l for i, l in enumerate(a_loops) if i not in used_a]   # new in ARCH

# floor holes: skip those already covered by any STRC opening of the same shape and height,
# and merge identical holes of stacked floors (e.g. slab + finish) into one opening
new_floor = []                                      # [rep loop, z0, z1]
shaft_new = []
for l in new_loops:
    if not l.parent.is_floor:
        shaft_new.append(l)
        continue
    if any(z_near(s, l, FLOOR_Z_TOL) and bbox_hit(s, l, TOL) and deviation(s, l) <= TOL
           for s in s_loops + f_loops + [a for f, a in f_pairs]):
        continue
    for cl in new_floor:
        r = cl[0]
        if (l.z0 <= cl[2] + FLOOR_MERGE_GAP and l.z1 >= cl[1] - FLOOR_MERGE_GAP and
                bbox_hit(r, l, TOL) and deviation(r, l) <= TOL):
            cl[1], cl[2] = min(cl[1], l.z0), max(cl[2], l.z1)
            break
    else:
        new_floor.append([l, l.z0, l.z1])

# new ARCH floor holes go into the sketch of every STRC floor that has material there
floor_adds = {}                                     # floor Id text -> (floor element, [ARCH loops])
no_floor = 0
for rep_loop, fz0, fz1 in new_floor:
    p = rep_loop.pts[0]
    span = Span(fz0, fz1)
    targets = [t for t in str_all if z_near(t, span, FLOOR_Z_TOL) and t.has_material_at(p)]
    if not targets:
        no_floor += 1
        continue
    for t in targets:
        floor_adds.setdefault(str(t.el.Id), (t.el, []))[1].append(rep_loop)

# Base/Top constraint: compare each STRC opening with the ARCH opening its loops pair with
height_changes = {}                                 # STRC Info -> ARCH Info (or Span)
if SYNC_HEIGHTS:
    votes = {}
    for s, a in pairs:
        d = votes.setdefault(s.parent, {})
        d[a.parent] = d.get(a.parent, 0) + 1
    for e, d in votes.items():
        ap = max(d.items(), key=lambda kv: (not kv[0].is_floor, kv[1]))[0]
        if ap.is_floor:
            # a floor only dictates that the opening must cut through it: extend, never shrink
            if e.z0 > ap.z0 + HEIGHT_TOL or e.z1 < ap.z1 - HEIGHT_TOL:
                height_changes[e] = Span(min(e.z0, ap.z0), max(e.z1, ap.z1))
        elif abs(e.z0 - ap.z0) > HEIGHT_TOL or abs(e.z1 - ap.z1) > HEIGHT_TOL:
            height_changes[e] = ap


def where(l):
    return "({:.1f}, {:.1f}) ft, Z {:.1f} to {:.1f} ft".format(l.cx, l.cy, l.z0, l.z1)


def _size(l):
    return "{:.2f} x {:.2f}".format(l.maxx - l.minx, l.maxy - l.miny)


def debug_dump():
    """Explain, loop by loop, what the tool sees and decides. Changes nothing."""
    output.print_md("## DEBUG: what the tool sees")
    output.print_md("- STRC: {} shaft(s) with {} loop(s); ARCH: {} shaft(s) with {} loop(s)".format(
        len([e for e in strc]), len([l for l in s_loops if not l.parent.is_floor]),
        len([e for e in arch if not e.is_floor]), len([l for l in a_loops if not l.parent.is_floor])))
    output.print_md("- paired loops: {} | deviating: {} | STRC loops to remove: {} | ARCH loops to "
                    "create: {} | height changes: {}".format(
                        len(pairs), len(changed), len(del_loops), len(shaft_new), len(height_changes)))

    pair_a = dict((id(a), (s, deviation(s, a))) for s, a in pairs)
    pair_s = dict((id(s), (a, deviation(s, a))) for s, a in pairs)
    new_ids = set(id(l) for l in shaft_new)
    del_ids = set(id(l) for l in del_loops)
    covered = set(id(a) for f, a in f_pairs)

    rows = []
    for a in a_loops:
        if a.parent.is_floor:
            continue
        if id(a) in pair_a:
            s, dev = pair_a[id(a)]
            st = "paired with STRC {} / loop {}, off by {:.3f} in".format(s.parent.el.Id, s.idx, dev * 12.0)
        else:
            best = None
            for s in s_loops:
                d = ((s.cx - a.cx) ** 2 + (s.cy - a.cy) ** 2) ** 0.5
                if best is None or d < best[0]:
                    best = (d, s)
            if id(a) in new_ids:
                votes_h = {}
                for s2, a2 in pairs:
                    if a2.parent is a.parent:
                        votes_h[s2.parent] = votes_h.get(s2.parent, 0) + 1
                if votes_h:
                    verdict = "WILL BE ADDED to STRC shaft {}".format(
                        max(votes_h.items(), key=lambda kv: kv[1])[0].el.Id)
                else:
                    verdict = "WILL BE CREATED as a new shaft with its sibling boundaries"
            elif id(a) in covered:
                verdict = "NOT created: an STRC floor-sketch hole covers it"
            else:
                verdict = "not created"
            if best is None:
                st = "UNPAIRED, {} (no STRC loop in the model)".format(verdict)
            else:
                d, s = best
                st = ("UNPAIRED, {}. Nearest STRC loop {} / {} is {:.2f} ft away; height overlap: {}; "
                      "plan overlap: {}").format(verdict, s.parent.el.Id, s.idx, d,
                                                 "yes" if z_hit(s, a) else "NO",
                                                 "yes" if bbox_hit(s, a, SEARCH) else "NO")
        rows.append(["{} / loop {} of {}".format(a.parent.el.Id, a.idx, len(a.parent.loops)),
                     "({:.1f}, {:.1f})".format(a.cx, a.cy), _size(a),
                     "{:.2f} to {:.2f}".format(a.z0, a.z1), st])
    output.print_table(table_data=rows, title="ARCH shaft loops",
                       columns=["ARCH shaft / loop", "centre (ft)", "size (ft)", "Z (ft)", "status"])

    rows = []
    for s in s_loops:
        if s.parent.is_floor:
            continue
        if id(s) in pair_s:
            a, dev = pair_s[id(s)]
            st = "paired with ARCH {} / loop {}, off by {:.3f} in".format(a.parent.el.Id, a.idx, dev * 12.0)
        elif id(s) in del_ids:
            st = "no ARCH counterpart: WILL BE REMOVED"
        else:
            st = "no ARCH counterpart"
        rows.append(["{} / loop {} of {}".format(s.parent.el.Id, s.idx, len(s.parent.loops)),
                     "({:.1f}, {:.1f})".format(s.cx, s.cy), _size(s),
                     "{:.2f} to {:.2f}".format(s.z0, s.z1), st])
    output.print_table(table_data=rows, title="STRC shaft loops",
                       columns=["STRC shaft / loop", "centre (ft)", "size (ft)", "Z (ft)", "status"])
    fp = dict((id(f), a) for f, a in f_pairs)
    rows = []
    for f in f_loops:
        a = fp.get(id(f))
        st = ("pairs with ARCH {} / loop {}".format(a.parent.el.Id, a.idx) if a is not None
              else "no ARCH counterpart")
        rows.append(["floor {} / hole {}".format(f.parent.el.Id, f.idx),
                     "({:.1f}, {:.1f})".format(f.cx, f.cy), _size(f),
                     "{:.2f} to {:.2f}".format(f.z0, f.z1), st])
    if rows:
        output.print_table(table_data=rows, title="STRC floor-sketch holes",
                           columns=["STRC floor / hole", "centre (ft)", "size (ft)", "Z (ft)", "status"])
    output.print_md("---\nNothing was changed. Copy this window (or take a screenshot) and send it back.")


if DEBUG:
    debug_dump()
    script.exit()

if VERBOSE:
    output.print_md("### STRC: {} openings / {} loops | ARCH: {} openings / {} loops | paired: {}".format(
        len(strc), len(s_loops), len(arch), len(a_loops), len(pairs)))
    output.print_table(
        table_data=[["{} / loop {}".format(output.linkify(s.parent.el.Id), s.idx),
                     "{:.4f}".format(deviation(s, a) * 12.0)] for s, a in pairs[:60]],
        title="Paired loops (first 60)", columns=["STRC loop", "Max deviation (inch)"])

_tmpl_cache = []


def get_template():
    if not _tmpl_cache:
        t = find_template(strc)
        if t is None and USE_ARCH_TEMPLATE:
            t = find_template([e for e in arch if not e.is_floor])
            if t is not None:
                t.from_link = True
        _tmpl_cache.append(t)
    return _tmpl_cache[0]


def lacks_symbolic(e, final):
    """True when shaft e has no symbolic lines and its boundary (final) can take the X."""
    return (bool(final) and all(rect_diagonals(lc) is not None for lc in final) and
            _symbolic_count(e.el) == 0)


# shafts that only need their X lines count as work too, as long as there is a shaft to copy from
planned = dict((s, a) for s, a, dev in changed)
no_symbolic = []
if SHAFT_INPLACE and ADD_MISSING_SYMBOLIC:
    for e in strc:
        kept = [l for l in e.loops if l not in del_loops]
        if (lacks_symbolic(e, [l.curves for l in kept]) or
                lacks_symbolic(e, [planned[l].curves if l in planned else l.curves for l in kept])):
            no_symbolic.append(e)
add_symbolic = bool(no_symbolic) and get_template() is not None


def up_to_date_alert():
    extra = ""
    if no_symbolic and not add_symbolic:
        extra = ("\n\n{} shaft(s) without symbolic lines were left as they are: no shaft with "
                 "symbolic lines was found in STRC or in the ARCH link to copy.").format(
                     len(no_symbolic))
    if errors:
        extra += ("\n\n{} element(s) could not be read and were not compared. Details are in the "
                  "output window.").format(len(errors))
    forms.alert("Already up to date - nothing to change.\n"
                "All STRC loops match ARCH within 1/256\".\n\n"
                "STRC: {} shaft-opening loops + {} floor-sketch hole loops ({} floors with holes)\n"
                "ARCH: {} loops ({} from floor sketches)\n"
                "Paired: {} shaft loops, {} floor holes".format(
                    len(s_loops), len(f_loops), len(str_floors),
                    len(a_loops), sum(len(e.loops) for e in arch if e.is_floor),
                    len(pairs), len(f_pairs)) + extra,
                title="STRC to ARCH", warn_icon=False, exitscript=True)


# ---------------------------------------------------------------- preview: choose what to apply
REMOVE, UPDATE, ADD, HEIGHT, X_LINES = "Remove", "Update", "Add", "Height", "Add X lines"
all_levels = sorted(FilteredElementCollector(doc).OfClass(Level), key=lambda l: l.Elevation)


def level_text(z0, z1):
    """STRC level names for a height range; a floor just below its level belongs to that level."""
    def name(z):
        below = [l for l in all_levels if l.Elevation <= z + 0.5]
        return below[-1].Name if below else (all_levels[0].Name if all_levels else "")
    a, b = name(z0), name(z1)
    # a floor lies between two level names only because of its own thickness
    return b if a == b or z1 - z0 < 3.0 else "{} to {}".format(a, b)


def off_text(dev):
    return "Off by {:.3f} in".format(dev * 12.0)


def list_changes():
    """Every detected change as a preview row. keep() is called for the rows that stay ticked."""
    rows = []
    # A shaft that could not be read looks exactly like a shaft that does not exist. Unread ARCH
    # elements make removals doubtful, unread STRC elements make additions doubtful.
    remove_ok = AUTO_REMOVE and not unread["ARCH"]
    add_ok = not unread["STRC"]
    for l in del_loops:
        rows.append(Change(REMOVE, "Shaft {}, boundary {} of {}".format(
            l.parent.el.Id, l.idx, len(l.parent.loops)), [l], "Not in the ARCH link",
            lambda l=l: sel_del.append(l), remove_ok))
    for l in f_unmatched:
        rows.append(Change(REMOVE, "Floor {}, hole {}".format(l.parent.el.Id, l.idx), [l],
                           "Not in the ARCH link", lambda l=l: f_del.append(l), remove_ok))
    for item in all_changed:
        l, a, dev = item
        rows.append(Change(UPDATE, "Shaft {}, boundary {} of {}".format(
            l.parent.el.Id, l.idx, len(l.parent.loops)), [l, a], off_text(dev),
            lambda item=item: sel_changed.append(item)))
        rows[-1].size = "{} to {}".format(_size(l), _size(a))
    for item in all_f_changed:
        l, a, dev = item
        row = Change(UPDATE, "Floor {}, hole {}".format(l.parent.el.Id, l.idx), [l], off_text(dev),
                     lambda item=item: f_changed.append(item))
        row.size = "{} to {}".format(_size(l), _size(a))
        row.request.pts = row.request.pts + list(a.pts)
        rows.append(row)
    for e, target in all_heights.items():
        rows.append(Change(HEIGHT, "Shaft {}".format(e.el.Id), e.loops,
                           "Z {:.2f} to {:.2f} ft becomes {:.2f} to {:.2f} ft".format(
                               e.z0, e.z1, target.z0, target.z1),
                           lambda e=e, target=target: height_changes.__setitem__(e, target)))
        rows[-1].request = height_request(e, target)
    for l in shaft_new:
        rows.append(Change(ADD, "New shaft (ARCH {}, boundary {} of {})".format(
            l.parent.el.Id, l.idx, len(l.parent.loops)), [l], "Only in the ARCH link",
            lambda l=l: sel_new.append(l), add_ok))
    for fid, (floor, reps) in all_floor_adds.items():
        for l in reps:
            row = Change(ADD, "New hole in floor {}".format(floor.Id), [l], "Only in the ARCH link",
                         lambda fid=fid, floor=floor, l=l:
                         floor_adds.setdefault(fid, (floor, []))[1].append(l), add_ok)
            rows.append(row)
    if add_symbolic:
        for e in no_symbolic:
            rows.append(Change(X_LINES, "Shaft {}".format(e.el.Id), e.loops,
                               "Replaced by a copy with X lines: new ElementId",
                               lambda e=e: sel_symbolic.add(e), cloud=False))
    return rows


# the full lists that were detected; the sel_ lists and floor_adds hold what stays ticked
all_changed, all_f_changed = changed, f_changed
all_heights, all_floor_adds = height_changes, floor_adds
sel_changed, sel_del, sel_new, sel_symbolic = [], [], [], set()
f_changed, f_del, height_changes, floor_adds = [], [], {}, {}
clouds_on = []                      # CloudView objects that receive the clouds
n_unticked = 0

changes = list_changes()
if not changes and not SYMBOL_LINES:
    up_to_date_alert()
if changes:
    on_sheet = sheet_numbers()
    active_cv = CloudView(cloud_view, on_sheet.get(str(cloud_view.Id), ""))
    plans = [v for v in FilteredElementCollector(doc).OfClass(ViewPlan)
             if not v.IsTemplate and v.ViewType in VIEW_TYPES and v.Id != cloud_view.Id]
    plans.sort(key=lambda v: (v.GenLevel.Elevation if v.GenLevel is not None else 0.0, v.Name))
    all_views = [active_cv]
    for v in plans:
        try:
            all_views.append(CloudView(v, on_sheet.get(str(v.Id), "")))
        except Exception:
            errors.append("View {}:\n{}".format(v.Name, traceback.format_exc()))
    warnings = []
    if unread["ARCH"]:
        warnings.append("{} ARCH element(s) could not be read, so an opening may look removed when "
                        "it is not. Removals are not ticked: check each one first.".format(
                            unread["ARCH"]))
    if unread["STRC"]:
        warnings.append("{} STRC element(s) could not be read, so an existing opening may look "
                        "missing. Additions are not ticked: check each one first.".format(
                            unread["STRC"]))
    preview = PreviewWindow(
        changes, all_views,
        suggest_views(all_views, active_cv, [c.request for c in changes if c.request is not None]),
        "\n".join(warnings))
    preview.ShowDialog()
    if not preview.accepted:
        script.exit()
    ticked = ticked_rows(preview.changes_table)
    for i in ticked:
        changes[i].keep()
    n_unticked = len(changes) - len(ticked)
    clouds_on = [all_views[j] for j in ticked_rows(preview.views_table)]

# ---------------------------------------------------------------- apply
done, failed, cloud_failed = [], [], []
n_clouds = {}                       # view name -> number of clouds placed


cloud_requests = []                 # CloudRequest: turned into merged clouds at the end
tally = {"upd": 0, "rem": 0, "add": 0}      # what really succeeded, for the result window


def succeeded(kind, ident, clouds=(), upd=0, rem=0, add=0):
    """Record a finished change: its clouds and its numbers for the result window."""
    done.append((kind, ident))
    cloud_requests.extend(c.named(ident) for c in clouds)
    tally["upd"] += upd
    tally["rem"] += rem
    tally["add"] += add


def run_group(kind, ident, action, clouds, **counts):
    """Run action (opening edit) in its own SubTransaction; remember what needs a cloud."""
    st = SubTransaction(doc)
    st.Start()
    try:
        action()
        st.Commit()
    except Exception:
        st.RollBack()
        failed.append((kind, ident, traceback.format_exc()))
        return
    succeeded(kind, ident, clouds, **counts)


def boundary_changes(e):
    """(boundaries to keep or update, clouds, number updated, number removed) of an STRC shaft."""
    final, clouds, n_upd, n_rem = [], [], 0, 0
    for l in e.loops:
        if l in upd_map:
            final.append(upd_map[l].curves)
            clouds.append(CloudRequest(l, upd_map[l]))
            n_upd += 1
        elif l in del_set:
            clouds.append(CloudRequest(l))
            n_rem += 1
        else:
            final.append(l.curves)
    return final, clouds, n_upd, n_rem


def cancel_run():
    """Undo everything this run changed. Returns False when Revit refuses."""
    try:
        if run_tg.GetStatus() == TransactionStatus.Started:
            run_tg.RollBack()
        return True
    except Exception:
        output.print_code(traceback.format_exc())
        return False


NOT_CANCELLED = ("The changes made so far could NOT be rolled back. Press Esc / red X to leave the "
                 "edit mode, then use Undo or close the model without saving.")

upd_map = dict((s, a) for s, a, dev in sel_changed)
del_set = set(sel_del)

# Every change below belongs to one transaction group, so a single Undo reverts the whole run.
# Changes that failed on their own are already rolled back and reported; the rest is kept.
sym_text, sym_total = None, 0
fallbacks = []
run_tg = TransactionGroup(doc, "Update openings from ARCH")
run_tg.Start()
try:
    # STRC floors cut by sketch loops: one SketchEditScope per floor, outside the main transaction
    f_repl = dict((f, a) for f, a, dev in f_changed)
    f_dset = set(f_del)
    ops = {}                                    # floor Id text -> [element, {loop: ARCH loop}, [dels], [adds]]
    for e in str_floors:
        repl = dict((l, f_repl[l]) for l in e.loops if l in f_repl)
        dels = [l for l in e.loops if l in f_dset]
        if repl or dels:
            ops[str(e.el.Id)] = [e.el, repl, dels, []]
    for fid, (fel, reps) in floor_adds.items():
        ops.setdefault(fid, [fel, {}, [], []])[3].extend(reps)
    for fid, (fel, repl, dels, adds) in ops.items():
        ident = "STRC floor {} ({} updated, {} removed, {} added)".format(
            fel.Id, len(repl), len(dels), len(adds))
        try:
            edit_floor_sketch(fel, repl, dels, adds)
        except Exception:
            tb_ = traceback.format_exc()
            failed.append(("FLOOR", ident, tb_))
            if "Cleanup problem" in tb_:
                break                                   # edit mode is stuck: do not start more scopes
            continue
        clouds = [CloudRequest(l) for l in dels + adds]
        for l, a in repl.items():
            # the heights of the STRC floor: the ARCH loop can belong to a shaft of many levels
            clouds.append(CloudRequest(l))
            clouds[-1].pts.extend(a.pts)
        succeeded("FLOOR", ident, clouds, upd=len(repl), rem=len(dels), add=len(adds))

    # STRC shafts: edit the sketch in place (keeps ElementId, parameters and the symbolic X lines);
    # new shafts are copies of an STRC shaft that already has symbolic lines. Outside any transaction.
    inplace, created_ok = set(), set()
    n_inplace = n_template = no_template = 0

    stuck = False
    groups = {}                                 # ARCH opening -> its new loops
    for l in sel_new:
        groups.setdefault(l.parent, []).append(l)

    # A new ARCH boundary whose sibling boundaries (same ARCH shaft) already sit in ONE STRC shaft is
    # added to that STRC shaft, so the shaft keeps several boundaries like in ARCH.
    host_groups = {}                            # STRC shaft Info -> [(ARCH shaft, [new loops])]
    n_hosted = 0
    if SHAFT_INPLACE:
        for parent in list(groups.keys()):
            votes_h = {}
            for s_, a_ in pairs:
                if a_.parent is parent and not s_.parent.is_floor:
                    votes_h[s_.parent] = votes_h.get(s_.parent, 0) + 1
            if votes_h:
                host = max(votes_h.items(), key=lambda kv: kv[1])[0]
                host_groups.setdefault(host, []).append((parent, groups.pop(parent)))

    def host_extra(e):
        """Curves of the new boundaries that are added to STRC shaft e."""
        return [l.curves for parent, ls in host_groups.get(e, []) for l in ls]

    if SHAFT_INPLACE:
        for e in strc:
            final, clouds, n_upd, n_rem = boundary_changes(e)
            boundary = bool(clouds)
            extra = host_extra(e)
            if (not boundary and not extra) or not (final or extra):
                continue
            final_all = final + extra
            ident = "STRC {} ({} of {} loops kept{})".format(
                e.el.Id, len(final), len(e.loops), ", +{} added".format(len(extra)) if extra else "")
            try:
                edit_shaft_sketch(e.el, final_all)
            except Exception:
                tb_ = traceback.format_exc()
                fallbacks.append((ident, tb_))
                if "Cleanup problem" in tb_:
                    stuck = True                        # edit mode is stuck: do not start more scopes
                    break
                continue
            inplace.add(e)
            n_inplace += 1
            hosted = [l for parent, ls in host_groups.get(e, []) for l in ls]
            n_hosted += len(hosted)
            succeeded("SKETCH", ident, clouds + [CloudRequest(l) for l in hosted],
                      upd=n_upd, rem=n_rem, add=len(hosted))
        # hosts that could not be edited in place: their new boundaries are created the usual way
        for h, gl in host_groups.items():
            if h not in inplace:
                for parent, ls in gl:
                    groups[parent] = ls
        if groups and not stuck:
            template = get_template()
            if template is None:
                no_template = len(groups)
            for parent, ls in list(groups.items()):
                ident = "ARCH {} ({} loop(s))".format(parent.el.Id, len(ls))
                makers = []
                if template is not None:
                    makers.append(lambda p=parent, l_=ls: create_from_template(template, p, l_))
                if len(ls) > 1:
                    makers.append(lambda p=parent, l_=ls: create_multi(p, l_))
                made = False
                for mk in makers:
                    try:
                        mk()
                        made = True
                        break
                    except Exception:
                        tb_ = traceback.format_exc()
                        fallbacks.append((ident, tb_))
                        if "Cleanup problem" in tb_:
                            stuck = True
                            break
                if made:
                    created_ok.add(parent)
                    n_template += 1
                    succeeded("CREATE", ident, [CloudRequest(l) for l in ls], add=len(ls))
                if stuck:
                    break

    # shafts without symbolic lines: replaced by a copy of a shaft that has them (new ElementId)
    replaced, n_symbol_added, no_template_fix = set(), 0, 0
    if SHAFT_INPLACE and ADD_MISSING_SYMBOLIC and not stuck:
        todo = []
        for e in strc:
            if e not in sel_symbolic:
                continue
            final = boundary_changes(e)[0]
            if e in inplace:
                final = final + host_extra(e)
            if lacks_symbolic(e, final):
                todo.append((e, final))
        if todo:
            template = get_template()
            if template is None:
                no_template_fix = len(todo)
            else:
                for e, final in todo:
                    if e is template:
                        continue
                    hc = height_changes.get(e)
                    heights = (hc.z0, hc.z1) if hc is not None else None
                    ident = "STRC {} (add symbolic lines)".format(e.el.Id)
                    try:
                        replace_with_template(e, template, final, heights)
                    except Exception:
                        tb_ = traceback.format_exc()
                        failed.append(("SYMBOL", ident, tb_))
                        if "Cleanup problem" in tb_:
                            break
                        continue
                    replaced.add(e)
                    n_symbol_added += 1
                    if e in inplace:                    # its boundary was already recorded
                        succeeded("SYMBOL", ident)
                        continue
                    clouds, n_upd, n_rem = boundary_changes(e)[1:]
                    if not clouds and heights is not None:
                        clouds, n_upd = [height_request(e, hc)], 1
                    succeeded("SYMBOL", ident, clouds, upd=n_upd, rem=n_rem)

    try:
        _t = Transaction(doc, "Check document is editable")
        _t.Start()
        _t.RollBack()
    except Exception:
        output.print_md("### Sketch editing left Revit in edit mode - details:")
        for kind, ident, tb in failed:
            output.print_md("**{}** - {}".format(kind, ident))
            output.print_code(tb)
        causes = []
        for kind, ident, tb in failed:
            lines = [x for x in tb.strip().splitlines() if x.strip()]
            causes.append("{}: {}".format(ident, lines[-1] if lines else "?"))
        forms.alert("Editing a sketch failed and Revit was left in sketch edit mode.\n" +
                    ("The whole run was rolled back: nothing was changed." if cancel_run()
                     else NOT_CANCELLED) + "\n\nCause:\n" +
                    ("\n".join(causes[:3]) if causes else "(none recorded - see output window)"),
                    title="STRC to ARCH", exitscript=True)

    with revit.Transaction("Sync STRC shaft openings to ARCH"):
        # STRC openings: boundary loops updated/removed and/or Base/Top constraint changed
        for e in strc:
            if e in replaced:
                continue
            final, clouds, n_upd, n_rem = boundary_changes(e)
            boundary = bool(clouds)
            hc = height_changes.get(e)
            heights = (hc.z0, hc.z1) if hc is not None else None
            if not boundary and heights is None:
                continue
            ident = "STRC {} ({} of {} loops kept)".format(e.el.Id, len(final), len(e.loops))
            if e in inplace:
                if heights is not None:
                    run_group("HEIGHT", ident,
                              lambda e=e, heights=heights: apply_heights(e.el, heights[0], heights[1]),
                              [])
                continue
            if boundary and not final:
                run_group("DELETE", ident, lambda e=e: doc.Delete(e.el.Id), clouds,
                          rem=n_rem)
            elif boundary:
                run_group("REBUILD", ident,
                          lambda e=e, final=final, heights=heights: rebuild_opening(e, final, heights),
                          clouds, upd=n_upd, rem=n_rem)
            else:
                run_group("HEIGHT", ident,
                          lambda e=e, heights=heights: apply_heights(e.el, heights[0], heights[1]),
                          [height_request(e, hc)], upd=1)

        # new ARCH loops not made from a template: one plain new opening per ARCH opening
        for parent, ls in groups.items():
            if parent in created_ok:
                continue
            run_group("CREATE", "ARCH {} ({} loop(s))".format(parent.el.Id, len(ls)),
                      lambda parent=parent, ls=ls: create_opening(parent, ls),
                      [CloudRequest(l) for l in ls], add=len(ls))

        # clouds: every ticked view gets the changes it shows. Changes close to each other share
        # one cloud, so clouds never overlap.
        clouded = set()
        for cv in clouds_on:
            shown = [i for i, c in enumerate(cloud_requests)
                     if cv.shows(c) and (cv.family, i) not in clouded]
            clouded.update((cv.family, i) for i in shown)
            rects = [uv_rect(cv.view, cloud_requests[i].pts) + [[cloud_requests[i].ident]]
                     for i in shown]
            margin = cloud_margin(cv.view)
            for rc in merge_rects(rects, 2.0 * margin):
                st2 = SubTransaction(doc)
                st2.Start()
                try:
                    make_cloud(cv.view, rev, rc[0] - margin, rc[1] + margin,
                               rc[2] - margin, rc[3] + margin)
                    st2.Commit()
                    n_clouds[cv.view.Name] = n_clouds.get(cv.view.Name, 0) + 1
                except Exception:
                    st2.RollBack()
                    cloud_failed.append(("CLOUD", "{}: {}".format(
                        cv.view.Name, ", ".join(rc[4][:3])), traceback.format_exc()))

    # ---------------------------------------------------------------- symbol lines (corner to corner)
    if SYMBOL_LINES:
        targets, moves, removes = [], [], []
        for e in list(strc) + list(str_floors):
            for l in e.loops:
                a = upd_map.get(l) or f_repl.get(l)
                if a is not None:
                    moves.append((l, a))
                    targets.append((a, l))
                elif l in del_set or l in f_dset:
                    removes.append(l)
                else:
                    targets.append((l, l))
        targets.extend((l, l) for l in sel_new)
        for fid, (fel, reps) in floor_adds.items():
            targets.extend((a, a) for a in reps)
        res = None
        try:
            with revit.Transaction("Update opening symbol lines"):
                res = sync_symbols(cloud_view, targets, moves, removes)
        except Exception:
            failed.append(("SYMBOL", "sync", traceback.format_exc()))
        if res is None:
            if not failed:
                sym_text = "Symbol lines skipped: '{}' is not a plan view.".format(cloud_view.Name)
        else:
            sym_total = sum(res)
            sym_text = "Symbol lines: {} added, {} moved, {} removed".format(*res)

    if done or sym_total:
        run_tg.Assimilate()
    else:
        run_tg.RollBack()
except Exception:
    err = traceback.format_exc()
    cancelled = cancel_run()
    output.print_md("### The run stopped on an unexpected error:")
    output.print_code(err)
    for ident, tb in [(i, tb) for k, i, tb in failed] + fallbacks:
        output.print_md("**{}**".format(ident))
        output.print_code(tb)
    forms.alert("The run stopped on an unexpected error. Details are in the output window.\n\n" +
                ("Nothing was changed." if cancelled else NOT_CANCELLED),
                title="STRC to ARCH", exitscript=True)

if not (done or failed or cloud_failed or cloud_requests or sym_total):
    up_to_date_alert()

# ---------------------------------------------------------------- result
note = None
if failed or cloud_failed:
    # the output window only opens when something went wrong
    output.print_md("### Done: {} | cloud failed: {} | failed: {}".format(
        len(done), len(cloud_failed), len(failed)))
    for kind, ident, tb in cloud_failed:
        output.print_md("**Cloud failed** - {}: {}".format(kind, ident))
        output.print_code(tb)
    for kind, ident, tb in failed:
        output.print_md("**Not done (rolled back)** - {}: {}".format(kind, ident))
        output.print_code(tb)
    note = "{} change(s) failed, {} cloud(s) failed. Details are in the output window.".format(
        len(failed), len(cloud_failed))
if n_unticked:
    extra = "{} change(s) were not ticked and were left as they are.".format(n_unticked)
    note = (note + "\n" + extra) if note else extra
no_cloud = len([c for c in cloud_requests if not any(cv.shows(c) for cv in clouds_on)])
if no_cloud:
    extra = "{} change(s) have no cloud: they are not visible in the chosen views.".format(no_cloud)
    note = (note + "\n" + extra) if note else extra
if fallbacks:
    output.print_md("### In-place sketch edit failed (old delete-and-recreate used, symbolic lines "
                    "may be lost):")
    for ident, tb in fallbacks:
        output.print_md("**{}**".format(ident))
        output.print_code(tb)
    extra = "{} opening(s) could not be edited in place: details in the output window.".format(
        len(fallbacks))
    note = (note + "\n" + extra) if note else extra
if no_template:
    extra = ("{} new shaft(s) were created without symbolic lines: no shaft with symbolic "
             "lines was found in STRC or in the ARCH link to copy.").format(no_template)
    note = (note + "\n" + extra) if note else extra
if sym_skipped:
    extra = "{} symbolic line(s) could not be added to extra boundaries.".format(len(sym_skipped))
    note = (note + "\n" + extra) if note else extra
if no_template_fix:
    extra = ("{} shaft(s) without symbolic lines were left as they are: no shaft with symbolic "
             "lines was found in STRC or in the ARCH link to copy.").format(no_template_fix)
    note = (note + "\n" + extra) if note else extra
if no_floor:
    extra = "{} new ARCH floor hole(s) skipped: no STRC floor found at that location/height.".format(
        no_floor)
    note = (note + "\n" + extra) if note else extra
sym_msgs = []
if n_inplace + n_template:
    sym_msgs.append("{} shaft(s) edited in place, symbolic lines kept".format(n_inplace + n_template))
if n_hosted:
    sym_msgs.append("{} new boundary(ies) added to the shaft they belong to".format(n_hosted))
if n_symbol_added:
    sym_msgs.append("{} shaft(s) given symbolic lines (replaced by a copy, new ElementId)".format(
        n_symbol_added))
cloud_text = ("Clouds placed on: " + ", ".join(sorted(n_clouds)) if n_clouds
              else "No clouds were placed" if cloud_requests
              else "No boundary changes, so no clouds were needed")
show_result(tally["upd"], tally["rem"], tally["add"], cloud_text,
            note=note, ok=not (failed or cloud_failed),
            sym=sym_text or "\n".join(sym_msgs) or None)
