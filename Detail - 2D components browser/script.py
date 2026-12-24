# -*- coding: utf-8 -*-
"""2D Components Browser - browse Detail Items and Filled Region Types by thumbnail."""
__title__ = "2D Components\nBrowser"
__doc__ = ("Browse Detail Item families and Filled Region Types in this project by "
           "thumbnail. Detail Items: pick a type and place it. Filled Regions: pick a "
           "type and sketch it.")

import os
import re
import json
import shutil
import struct
import hashlib
import tempfile
import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System")   # System.Diagnostics.Process lives in System.dll
clr.AddReference("System.Drawing")

from System import Array, Byte
from System.Drawing import Size
from System.Drawing.Imaging import ImageFormat
from System.IO import MemoryStream
from System.Windows import RoutedEventHandler, SystemParameters
from System.Windows.Controls import Button, TreeViewItem
from System.Windows.Media.Imaging import BitmapImage, BitmapCacheOption

from Autodesk.Revit.DB import (
    FilteredElementCollector, FamilySymbol, BuiltInCategory, BuiltInParameter,
    Transaction, ViewType, SaveAsOptions, View
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.DB import (
    Element, ElementId, FilledRegion, FilledRegionType, ViewFamilyType, ViewFamily,
    ViewDrafting, CurveLoop, Line, XYZ, TransactionGroup, ImageExportOptions,
    ExportRange, ImageFileType, ImageResolution, ZoomFitType, FitDirectionType
)
from Autodesk.Revit.UI import RevitCommandId, PostableCommand
from Autodesk.Revit.UI.Events import IdlingEventArgs
from System import EventHandler
from pyrevit import HOST_APP
from System.Collections.Generic import List
from System.Diagnostics import Process
from System.Windows.Media import SolidColorBrush, Color, Brushes
from pyrevit import revit, forms

doc = revit.doc
uidoc = revit.uidoc

HEART_ON = u"\u2665"
HEART_OFF = u"\u2661"
ALL_TAG = "__all__"

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                       "DetailFamilyBrowser")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
# One folder per project: another project may use the same names for other content
PROJECT_ID = doc.CreationGUID.ToString()
THUMB_DIR = os.path.join(APP_DIR, "thumbs", PROJECT_ID)
REGION_THUMB_DIR = os.path.join(APP_DIR, "region_thumbs", PROJECT_ID)   # readable PNGs, one per type

# Detail Item thumbnails: use the preview image that Revit already has, which is fast
# and always up to date. Set to False to always read the image from the family file.
USE_REVIT_PREVIEW = True
REVIT_PREVIEW_PX = 256

# Filled Region preview rendering (a temporary drafting view, rolled back afterwards)
PREVIEW_SCALE = 10        # drafting view scale 1:10
PREVIEW_W = 1.0           # region width  in feet (~305 mm real size)
PREVIEW_H = 0.65          # region height in feet
PREVIEW_PX = 360          # exported image size in pixels


# ---------------------------------------------------------------------------
# Settings (favorites, recent)
# ---------------------------------------------------------------------------
def load_settings():
    data = {"favorites": [], "recent": [], "fr_favorites": [], "fr_recent": []}
    try:
        with open(SETTINGS_FILE, "r") as f:
            data.update(json.load(f))
    except Exception:
        pass
    return data


def save_settings(data):
    try:
        if not os.path.isdir(APP_DIR):
            os.makedirs(APP_DIR)
        with open(SETTINGS_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Read the preview PNG stored inside an .rfa (OLE compound file)
# ---------------------------------------------------------------------------
class CFB(object):
    def __init__(self, f):
        self.f = f
        h = f.read(512)
        if h[:8] != b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1":
            raise ValueError("Not an OLE file")
        self.ss = 1 << struct.unpack("<H", h[30:32])[0]
        self.mss = 1 << struct.unpack("<H", h[32:34])[0]
        (n_fat, dir_start, _tx, self.cutoff, self.minifat_start,
         _n_minifat, difat_start, n_difat) = struct.unpack("<IIIIIIII", h[44:76])

        per = self.ss // 4
        difat = list(struct.unpack("<109I", h[76:512]))
        sid = difat_start
        for _ in range(n_difat):
            vals = struct.unpack("<%dI" % per, self._sector(sid))
            difat.extend(vals[:-1])
            sid = vals[-1]

        self.fat = []
        for sid in difat[:n_fat]:
            self.fat.extend(struct.unpack("<%dI" % per, self._sector(sid)))

        d = self._read_chain(dir_start)
        self.entries = []
        for i in range(len(d) // 128):
            e = d[i * 128:(i + 1) * 128]
            nlen = struct.unpack("<H", e[64:66])[0]
            name = e[:max(nlen - 2, 0)].decode("utf-16-le", "ignore")
            typ = ord(e[66:67])
            start = struct.unpack("<I", e[116:120])[0]
            size = struct.unpack("<I", e[120:124])[0]
            self.entries.append((name, typ, start, size))

        self.root_start = self.entries[0][2]
        self._ministream = None
        self._minifat = None

    def _sector(self, sid):
        self.f.seek((sid + 1) * self.ss)
        return self.f.read(self.ss)

    def _read_chain(self, start):
        out, n = [], 0
        while start < 0xFFFFFFFA and n <= len(self.fat):
            out.append(self._sector(start))
            start = self.fat[start]
            n += 1
        return b"".join(out)

    def _read_mini(self, start, size):
        if self._ministream is None:
            self._ministream = self._read_chain(self.root_start)
            mf = self._read_chain(self.minifat_start)
            self._minifat = struct.unpack("<%dI" % (len(mf) // 4), mf)
        out, n = [], 0
        while start < 0xFFFFFFFA and n <= len(self._minifat):
            out.append(self._ministream[start * self.mss:(start + 1) * self.mss])
            start = self._minifat[start]
            n += 1
        return b"".join(out)[:size]

    def get_stream(self, name):
        for (n, typ, start, size) in self.entries:
            if typ == 2 and n == name:
                if size >= self.cutoff:
                    return self._read_chain(start)[:size]
                return self._read_mini(start, size)
        return None


def read_png(path):
    """Return the preview PNG bytes embedded in an .rfa, or None."""
    f = open(path, "rb")
    try:
        data = CFB(f).get_stream(u"RevitPreview4.0")
    finally:
        f.close()
    if not data:
        return None
    i = data.find(b"\x89PNG\r\n\x1a\n")
    if i < 0:
        return None
    j = data.find(b"IEND", i)
    return data[i:j + 8] if j > 0 else data[i:]


def png_to_image(png):
    if not png:
        return None
    try:
        ms = MemoryStream(Array[Byte](bytearray(png)))
        img = BitmapImage()
        img.BeginInit()
        img.StreamSource = ms
        img.CacheOption = BitmapCacheOption.OnLoad
        img.EndInit()
        img.Freeze()
        return img
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Thumbnails: Revit's own preview image, or else the preview of the family file.
# Opening a family is slow, so images from family files are cached on disk.
# ---------------------------------------------------------------------------
THUMBS = {}      # family name -> (image or None, reason when there is no image)


def is_blank(img):
    """True when every pixel of the image is the same."""
    stride = img.PixelWidth * ((img.Format.BitsPerPixel + 7) // 8)
    pixels = Array.CreateInstance(Byte, stride * img.PixelHeight)
    img.CopyPixels(pixels, stride, 0)
    data = bytes(bytearray(pixels))
    size = stride // img.PixelWidth
    return data == data[:size] * (len(data) // size)


def revit_preview(symbol):
    """The preview image Revit shows for this type, or None."""
    try:
        bitmap = symbol.GetPreviewImage(Size(REVIT_PREVIEW_PX, REVIT_PREVIEW_PX))
        if bitmap is None:
            return None
        ms = MemoryStream()
        bitmap.Save(ms, ImageFormat.Png)
        bitmap.Dispose()
        img = png_to_image(ms.ToArray())
        return None if img is None or is_blank(img) else img
    except Exception:
        return None


def thumb_prefix(family_name):
    return hashlib.md5(family_name.encode("utf-8")).hexdigest()


def thumb_path(family):
    """Cache file of a family. The name changes when a changed family is saved."""
    try:
        version = family.VersionGuid.ToString()
    except Exception:                        # e.g. a project that was never saved
        version = "0"
    return os.path.join(THUMB_DIR, "{}_{}.png".format(thumb_prefix(family.Name), version))


def remove_cached_thumbs(family_name):
    """Delete the cached images of a family, including those of older versions."""
    prefix = thumb_prefix(family_name)
    for fn in os.listdir(THUMB_DIR):
        if fn.startswith(prefix):
            try:
                os.remove(os.path.join(THUMB_DIR, fn))
            except OSError:
                pass


def pick_preview_view(fdoc):
    """A 2D view of the family document to use as the preview."""
    candidates = []
    for v in FilteredElementCollector(fdoc).OfClass(View):
        if v.IsTemplate:
            continue
        if v.ViewType in (ViewType.FloorPlan, ViewType.CeilingPlan,
                          ViewType.EngineeringPlan, ViewType.AreaPlan,
                          ViewType.Elevation, ViewType.Section,
                          ViewType.DraftingView):
            candidates.append(v)
    for v in candidates:
        if v.ViewType == ViewType.FloorPlan:
            return v
    return candidates[0] if candidates else None


def make_family_thumb(family):
    """Open the family in the background, save a temp copy, read its preview PNG.

    Returns (PNG bytes or None, reason when there is no PNG).
    """
    if not family.IsEditable:
        return None, u"Revit does not allow this family to be opened"
    fdoc = None
    tmp_dir = tempfile.mkdtemp(prefix="dib_")
    try:
        fdoc = doc.EditFamily(family)
        opts = SaveAsOptions()
        opts.OverwriteExistingFile = True
        view = pick_preview_view(fdoc)
        if view is not None:
            opts.PreviewViewId = view.Id
        tmp_file = os.path.join(tmp_dir, "preview.rfa")
        fdoc.SaveAs(tmp_file, opts)
        png = read_png(tmp_file)
        return png, u"" if png else u"The family file has no preview image"
    except Exception as ex:
        return None, u"{}".format(ex)
    finally:
        if fdoc is not None:
            try:
                fdoc.Close(False)
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def family_file_thumb(family):
    """(image, reason) from the family file, using the disk cache when possible."""
    path = thumb_path(family)
    reason_path = path + ".txt"              # kept so a failed family is not opened every time
    img = load_thumb_file(path)
    if img is not None:
        return img, u""
    if os.path.exists(reason_path):
        with open(reason_path, "rb") as f:
            return None, f.read().decode("utf-8")
    png, reason = make_family_thumb(family)
    img = png_to_image(png)
    remove_cached_thumbs(family.Name)
    if img is None:
        reason = reason or u"The preview image could not be read"
        with open(reason_path, "wb") as f:
            f.write(reason.encode("utf-8"))
        return None, reason
    with open(path, "wb") as f:
        f.write(png)
    return img, u""


def ensure_thumbs(infos, rebuild=False):
    """Fill THUMBS for families that are not in it yet (for all when rebuild=True)."""
    if not os.path.isdir(THUMB_DIR):
        os.makedirs(THUMB_DIR)
    if rebuild:
        THUMBS.clear()
        for info in infos:
            remove_cached_thumbs(info.Name)
    missing = [i for i in infos if i.Name not in THUMBS]
    if not missing:
        return
    total = len(missing)
    with forms.ProgressBar(title="Loading thumbnails... ({value} of {max_value})",
                           cancellable=True) as pb:
        for n, info in enumerate(missing, 1):
            if pb.cancelled:
                for left in missing[n - 1:]:
                    THUMBS[left.Name] = (None, u"Cancelled. Click Refresh to continue")
                break
            pb.update_progress(n, total)
            img = revit_preview(info.Symbols[0]) if USE_REVIT_PREVIEW else None
            THUMBS[info.Name] = (img, u"") if img else family_file_thumb(info.Family)


# ---------------------------------------------------------------------------
# Collect project data
# ---------------------------------------------------------------------------
def symbol_name(sym):
    return sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM).AsString()


def group_of(name):
    parts = re.split(r"[_\s\-]+", name.strip())
    return parts[0] if parts and parts[0] else name


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


class TypeItem(object):
    """One row in the Types panel."""
    def __init__(self, symbol, placed):
        self.Symbol = symbol
        self.Name = symbol_name(symbol)
        self.Placed = u"({})".format(placed) if placed else u""


class FamInfo(object):
    def __init__(self, family):
        self.Family = family
        self.Name = family.Name
        self.Symbols = []
        self.PlacedCount = 0
        self.TypeCounts = {}


def collect_families():
    counts = {}
    placed = (FilteredElementCollector(doc)
              .OfCategory(BuiltInCategory.OST_DetailComponents)
              .WhereElementIsNotElementType())
    for e in placed:
        k = e.GetTypeId().ToString()
        counts[k] = counts.get(k, 0) + 1

    infos = {}
    symbols = (FilteredElementCollector(doc)
               .OfClass(FamilySymbol)
               .OfCategory(BuiltInCategory.OST_DetailComponents))
    for s in symbols:
        fam = s.Family
        info = infos.get(fam.Name)
        if info is None:
            info = FamInfo(fam)
            infos[fam.Name] = info
        info.Symbols.append(s)
        info.TypeCounts[s.Id.ToString()] = counts.get(s.Id.ToString(), 0)
        info.PlacedCount += counts.get(s.Id.ToString(), 0)
    return sorted(infos.values(), key=lambda i: i.Name.lower())


class FamItem(object):
    """One card = one family."""
    def __init__(self, info):
        self.Info = info
        self.Name = info.Name
        self.Key = info.Name
        self.Group = group_of(info.Name)
        self.Symbols = info.Symbols
        self.Sub = u"Detail Items \u2022 {} Type{}".format(
            len(info.Symbols), u"" if len(info.Symbols) == 1 else u"s")
        self.Placed = u"Placed: {}".format(info.PlacedCount)
        self.TypeNames = [symbol_name(sym).lower() for sym in info.Symbols]
        self.Thumb, self.Problem = THUMBS.get(info.Name, (None, u""))
        self.Tip = info.Name
        if self.Problem:
            self.Tip += u"\nNo preview: " + self.Problem
        self.Heart = HEART_OFF


# ---------------------------------------------------------------------------
# Filled Region Types
# A Filled Region Type has no family file, so its thumbnail is rendered by
# Revit itself: one temporary drafting view holds a single filled region, its
# type is swapped for every thumbnail, the view is exported with
# Document.ExportImage, and the whole thing is rolled back at the end
# (the project is left untouched). PNGs are kept in REGION_THUMB_DIR.
# ---------------------------------------------------------------------------
def type_name(t):
    try:
        return t.Name
    except Exception:
        return Element.Name.GetValue(t)


def _layer(rtype, id_prop, color_prop):
    """(pattern name, (r, g, b) or None) of one pattern layer of a region type."""
    name, color = u"None", None
    try:
        el = doc.GetElement(getattr(rtype, id_prop))
        if el is not None:
            name = el.GetFillPattern().Name
    except Exception:
        pass
    try:
        c = getattr(rtype, color_prop)
        if c is not None and c.IsValid:
            color = (int(c.Red), int(c.Green), int(c.Blue))
    except Exception:
        pass
    return name, color


class RegionInfo(object):
    def __init__(self, rtype, placed):
        self.Type = rtype
        self.Name = type_name(rtype)
        self.Placed = placed
        self.FgName, self.FgColor = _layer(rtype, "ForegroundPatternId", "ForegroundPatternColor")
        self.BgName, self.BgColor = _layer(rtype, "BackgroundPatternId", "BackgroundPatternColor")
        try:
            self.Masking = bool(rtype.IsMasking)
        except Exception:
            self.Masking = False
        # the thumbnail file name changes when the pattern / colors change,
        # so edited types are re-rendered automatically
        self.Sig = u"|".join([self.FgName, self.BgName, u"{}".format(self.FgColor),
                              u"{}".format(self.BgColor), u"{}".format(self.Masking)])


def collect_regions():
    counts = {}
    for r in FilteredElementCollector(doc).OfClass(FilledRegion):
        k = r.GetTypeId().ToString()
        counts[k] = counts.get(k, 0) + 1
    out = []
    for t in FilteredElementCollector(doc).OfClass(FilledRegionType):
        out.append(RegionInfo(t, counts.get(t.Id.ToString(), 0)))
    return sorted(out, key=lambda i: i.Name.lower())


REGION_FAILED = set()    # paths of thumbnails that Revit could not export in this run


def region_thumb_missing(info):
    """True when the thumbnail must be rendered. An empty file is a failed export."""
    path = region_thumb_path(info)
    if path in REGION_FAILED:
        return False                    # tried already: try again the next time the tool runs
    try:
        return os.path.getsize(path) == 0
    except Exception:
        return True


def region_thumb_path(info):
    safe = re.sub(r'[\\/:*?"<>|]+', u"_", info.Name).strip() or u"region"
    h = hashlib.md5((info.Name + u"|" + info.Sig).encode("utf-8")).hexdigest()[:8]
    return os.path.join(REGION_THUMB_DIR, u"{}_{}.png".format(safe, h))


def load_thumb_file(path):
    try:
        if os.path.getsize(path) == 0:
            return None
        with open(path, "rb") as f:
            return png_to_image(f.read())
    except Exception:
        return None


class RegionItem(object):
    """One card = one Filled Region Type."""
    def __init__(self, info):
        self.Info = info
        self.Type = info.Type
        self.Name = info.Name
        self.Key = info.Name
        self.Group = group_of(info.Name)
        self.Sub = info.FgName + (u"  \u2022  Masking" if info.Masking else u"")
        self.Placed = u"Placed: {}".format(info.Placed)
        self.Thumb = load_thumb_file(region_thumb_path(info))
        self.Heart = HEART_OFF


def _make_preview_view(vft, rtype):
    """Create (inside the caller's TransactionGroup) a drafting view with one region."""
    t = Transaction(doc, "Create region preview view")
    t.Start()
    try:
        view = ViewDrafting.Create(doc, vft.Id)
        view.Scale = PREVIEW_SCALE
        w, h = PREVIEW_W, PREVIEW_H
        pts = [XYZ(0, 0, 0), XYZ(w, 0, 0), XYZ(w, h, 0), XYZ(0, h, 0)]
        loop = CurveLoop()
        for i in range(4):
            loop.Append(Line.CreateBound(pts[i], pts[(i + 1) % 4]))
        loops = List[CurveLoop]()
        loops.Add(loop)
        region = FilledRegion.Create(doc, rtype.Id, view.Id, loops)
        doc.Regenerate()
        try:                                    # tight crop around the region
            pad = 0.05
            view.CropBoxActive = True
            bb = view.CropBox
            bb.Min = XYZ(-pad, -pad, bb.Min.Z)
            bb.Max = XYZ(w + pad, h + pad, bb.Max.Z)
            view.CropBox = bb
            view.CropBoxVisible = False
        except Exception:
            pass                                # export still fits to the content
        t.Commit()
        return view, region
    except Exception:
        t.RollBack()
        raise


def _export_view_png(view, out_dir):
    for fn in os.listdir(out_dir):
        try:
            os.remove(os.path.join(out_dir, fn))
        except OSError:
            pass
    ids = List[ElementId]()
    ids.Add(view.Id)
    opts = ImageExportOptions()
    opts.ExportRange = ExportRange.SetOfViews
    opts.SetViewsAndSheets(ids)
    opts.FilePath = os.path.join(out_dir, "region")
    opts.HLRandWFViewsFileType = ImageFileType.PNG
    opts.ShadowViewsFileType = ImageFileType.PNG
    opts.ImageResolution = ImageResolution.DPI_150
    opts.ZoomType = ZoomFitType.FitToPage
    opts.FitDirection = FitDirectionType.Horizontal
    opts.PixelSize = PREVIEW_PX
    doc.ExportImage(opts)
    for fn in os.listdir(out_dir):           # Revit appends the view name to the file name
        if fn.lower().endswith(".png"):
            with open(os.path.join(out_dir, fn), "rb") as f:
                return f.read()
    return None


def ensure_region_thumbs(infos, rebuild=False):
    """Render missing Filled Region thumbnails (all of them when rebuild=True)."""
    if not os.path.isdir(REGION_THUMB_DIR):
        os.makedirs(REGION_THUMB_DIR)
    if rebuild:
        for fn in os.listdir(REGION_THUMB_DIR):
            if fn.lower().endswith(".png"):
                try:
                    os.remove(os.path.join(REGION_THUMB_DIR, fn))
                except OSError:
                    pass
        REGION_FAILED.clear()
    missing = [i for i in infos if region_thumb_missing(i)]
    if not missing or doc.IsReadOnly:
        return
    vft = None
    for v in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if v.ViewFamily == ViewFamily.Drafting:
            vft = v
            break
    if vft is None:
        return

    tmp_dir = tempfile.mkdtemp(prefix="frb_")
    error = None
    tg = TransactionGroup(doc, "Filled Region thumbnails")
    tg.Start()
    try:
        view, region = _make_preview_view(vft, missing[0].Type)
        total = len(missing)
        with forms.ProgressBar(title="Rendering filled region thumbnails... ({value} of {max_value})",
                               cancellable=True) as pb:
            for n, info in enumerate(missing, 1):
                if pb.cancelled:
                    break
                pb.update_progress(n, total)
                if n > 1:
                    # always look the region up again: its id/reference may change
                    # after a type change, so a cached element can become None
                    region = (FilteredElementCollector(doc, view.Id)
                              .OfClass(FilledRegion).FirstElement())
                    if region is None:
                        raise Exception("Preview region not found in the temporary view")
                    t = Transaction(doc, "Set region type")
                    t.Start()
                    try:
                        region.ChangeTypeId(info.Type.Id)
                        t.Commit()
                    except Exception:
                        t.RollBack()
                        raise
                png = _export_view_png(view, tmp_dir)
                if not png:
                    REGION_FAILED.add(region_thumb_path(info))
                    continue
                with open(region_thumb_path(info), "wb") as f:
                    f.write(png)
    except Exception as ex:
        error = u"{}".format(ex)
    finally:
        try:
            tg.RollBack()                    # discard the temporary view and region
        except Exception:
            pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if error:
        forms.alert(u"Could not render filled region thumbnails:\n\n" + error)


TEMP_MARK = "__2DFB_TEMP__"


def delete_temp_regions(d):
    """Remove leftover temporary regions (marked in their Comments parameter)."""
    ids = []
    for r in FilteredElementCollector(d).OfClass(FilledRegion):
        p = r.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and p.AsString() == TEMP_MARK:
            ids.append(r.Id)
    if not ids or d.IsReadOnly:
        return
    t = Transaction(d, "Remove temporary filled regions")
    t.Start()
    try:
        for i in ids:
            d.Delete(i)
        t.Commit()
    except Exception:
        t.RollBack()


def delete_after_sketch(uiapp, ud, temp_id):
    """Delete the temporary region once Revit is idle again after the sketch.

    pyRevit clears the script's global names when the script ends, which is
    before the sketch starts. The handler must therefore use only local names.
    """
    new_transaction = Transaction
    max_tries = 5000
    status = {"tries": 0}

    def on_idling(sender, args):
        status["tries"] += 1
        gave_up = status["tries"] >= max_tries
        try:
            if not gave_up and any(i == temp_id for i in ud.Selection.GetElementIds()):
                return                       # Create Similar has not started yet
            d = ud.Document
            if d.GetElement(temp_id) is not None:
                t = new_transaction(d, "Remove temporary filled region")
                t.Start()
                try:
                    d.Delete(temp_id)
                    t.Commit()
                except Exception:
                    t.RollBack()
                    raise
        except Exception:
            if not gave_up:
                return                       # try again on the next idle
        sender.Idling -= status["handler"]

    status["handler"] = EventHandler[IdlingEventArgs](on_idling)
    uiapp.Idling += status["handler"]


def start_region_sketch(rtype):
    """Start Revit's own Filled Region sketch with this type.

    When Revit accepts a direct placement request for the type, nothing else is
    added to the model. Otherwise a tiny temporary region of that type is
    created in the active view, selected, and 'Create Similar' is posted. The
    temporary region is removed afterwards.
    """
    if uidoc.CanPlaceElementType(rtype):
        uidoc.PostRequestForElementTypePlacement(rtype)
        return

    view = uidoc.ActiveView
    o, r, u = view.Origin, view.RightDirection, view.UpDirection
    c = o
    try:                                  # centre of what the user currently sees
        for uv in uidoc.GetOpenUIViews():
            if uv.ViewId == view.Id:
                a, b = uv.GetZoomCorners()
                c = (a + b) / 2.0
    except Exception:
        pass
    d = c - o
    base = o + r * d.DotProduct(r) + u * d.DotProduct(u)
    k = 0.02
    pts = [base, base + r * k, base + r * k + u * k, base + u * k]
    loop = CurveLoop()
    for i in range(4):
        loop.Append(Line.CreateBound(pts[i], pts[(i + 1) % 4]))
    loops = List[CurveLoop]()
    loops.Add(loop)

    t = Transaction(doc, "Prepare Filled Region")
    t.Start()
    try:
        reg = FilledRegion.Create(doc, rtype.Id, view.Id, loops)
        p = reg.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None:
            p.Set(TEMP_MARK)
        t.Commit()
    except Exception:
        t.RollBack()
        raise

    ids = List[ElementId]()
    ids.Add(reg.Id)
    uidoc.Selection.SetElementIds(ids)
    uiapp = HOST_APP.uiapp
    delete_after_sketch(uiapp, uidoc, reg.Id)
    uiapp.PostCommand(RevitCommandId.LookupPostableCommandId(PostableCommand.CreateSimilar))


def to_brush(rgb):
    if rgb is None:
        return Brushes.Transparent
    return SolidColorBrush(Color.FromRgb(rgb[0], rgb[1], rgb[2]))


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="2D Components Browser" Width="1450" Height="740" Closing="window_closing"
        WindowStartupLocation="CenterScreen" ShowInTaskbar="False"
        Background="#F3F4F6" FontFamily="Segoe UI">
  <Window.Resources>
    <Style TargetType="TabItem">
      <Setter Property="Foreground" Value="#6B7280"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="TabItem">
            <Border x:Name="bd" Padding="24,9" Background="Transparent"
                    BorderBrush="Transparent" BorderThickness="0,0,0,3">
              <ContentPresenter ContentSource="Header"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsSelected" Value="True">
                <Setter Property="Foreground" Value="#111827"/>
                <Setter TargetName="bd" Property="BorderBrush" Value="#5B6CF0"/>
              </Trigger>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter Property="Foreground" Value="#111827"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Pill" TargetType="Button">
      <Setter Property="Padding" Value="14,6"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" CornerRadius="8" Background="White"
                    BorderBrush="#9CA3AF" BorderThickness="1"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#E8EEFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Primary" TargetType="Button">
      <Setter Property="Padding" Value="28,7"/>
      <Setter Property="Foreground" Value="White"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" CornerRadius="8" Background="#5B6CF0"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#4655D6"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Flat" TargetType="Button">
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <!-- Header -->
    <Border Grid.Row="0" Background="#EEF0F4" Padding="20,14"
            BorderBrush="#D1D5DB" BorderThickness="0,0,0,1">
      <StackPanel>
        <TextBlock Text="2D Components Browser" FontSize="22" FontWeight="Bold"/>
        <TextBlock Text="Detail Item families and Filled Region types loaded in this project."
                   Foreground="#6B7280" Margin="0,2,0,0"/>
      </StackPanel>
    </Border>

    <TabControl x:Name="tabs" Grid.Row="1" Background="Transparent"
                BorderThickness="0" Padding="0">
    <TabItem Header="Detail Items">
    <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <!-- Body -->
    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="250"/>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="240"/>
      </Grid.ColumnDefinitions>

      <!-- Left: Recent / Favorites / Groups -->
      <Border Grid.Column="0" Background="#E4E6EA" Padding="14">
        <DockPanel>
          <StackPanel DockPanel.Dock="Top" Margin="0,0,0,10">
            <Button Style="{StaticResource Pill}" Content="&#x23F0;  RECENT"
                    HorizontalContentAlignment="Left" Margin="0,0,0,8"
                    Click="recent_click"/>
            <Button Style="{StaticResource Pill}" Content="&#x2665;  FAVORITES"
                    HorizontalContentAlignment="Left" Click="fav_click"/>
          </StackPanel>
          <TreeView x:Name="tree" Background="Transparent" BorderThickness="0"
                    SelectedItemChanged="tree_changed"/>
        </DockPanel>
      </Border>

      <!-- Middle: search + family cards -->
      <Grid Grid.Column="1" Margin="10,0,10,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
        </Grid.RowDefinitions>

        <DockPanel Grid.Row="0" Margin="4,10,4,6">
          <TextBlock x:Name="txt_count" DockPanel.Dock="Right" Foreground="#6B7280"/>
          <TextBlock x:Name="txt_folder" FontWeight="SemiBold"/>
        </DockPanel>

        <Border Grid.Row="1" CornerRadius="18" Background="White"
                BorderBrush="#9CA3AF" BorderThickness="1" Margin="4,0,4,10">
          <DockPanel Margin="14,0,8,0">
            <Button DockPanel.Dock="Right" Content="&#x2715;" Style="{StaticResource Flat}"
                    Foreground="#6B7280" Width="26" Click="clear_click"/>
            <TextBox x:Name="txt_search" BorderThickness="0" Height="34"
                     ToolTip="Search family names and type names"
                     VerticalContentAlignment="Center" TextChanged="search_changed"/>
          </DockPanel>
        </Border>

        <ListBox x:Name="lb_items" Grid.Row="2" Background="Transparent"
                 BorderThickness="0" SelectionMode="Single"
                 ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                 SelectionChanged="item_selected"
                 MouseDoubleClick="item_double_click">
          <ListBox.ItemsPanel>
            <ItemsPanelTemplate><WrapPanel/></ItemsPanelTemplate>
          </ListBox.ItemsPanel>
          <ListBox.ItemContainerStyle>
            <Style TargetType="ListBoxItem">
              <Setter Property="Template">
                <Setter.Value>
                  <ControlTemplate TargetType="ListBoxItem">
                    <ContentPresenter/>
                  </ControlTemplate>
                </Setter.Value>
              </Setter>
            </Style>
          </ListBox.ItemContainerStyle>
          <ListBox.ItemTemplate>
            <DataTemplate>
              <Border x:Name="card" Width="210" Height="250" Margin="5"
                      CornerRadius="14" Background="White"
                      BorderBrush="#C4C8CF" BorderThickness="1"
                      ToolTip="{Binding Tip}">
                <Grid Margin="10">
                  <Grid.RowDefinitions>
                    <RowDefinition Height="125"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                  </Grid.RowDefinitions>
                  <Grid Grid.Row="0">
                    <TextBlock Text="No preview" Foreground="#C4C8CF"
                               HorizontalAlignment="Center" VerticalAlignment="Center"/>
                    <Image Source="{Binding Thumb}" Stretch="Uniform" Margin="4"/>
                  </Grid>
                  <TextBlock Grid.Row="1" Text="{Binding Name}" TextWrapping="Wrap"
                             MaxHeight="40" FontSize="13" FontWeight="SemiBold"
                             Margin="2,6,2,2"/>
                  <TextBlock Grid.Row="2" Text="{Binding Sub}"
                             Foreground="#6B7280" FontSize="11" Margin="2,0"/>
                  <TextBlock Grid.Row="3" Text="{Binding Placed}"
                             Foreground="#374151" FontSize="11" Margin="2,2,2,0"/>
                  <Button Grid.Row="4" Content="{Binding Heart}"
                          Style="{StaticResource Flat}" FontSize="16"
                          Foreground="#374151" HorizontalAlignment="Right"
                          VerticalAlignment="Bottom" Padding="4"/>
                </Grid>
              </Border>
              <DataTemplate.Triggers>
                <DataTrigger Binding="{Binding RelativeSource={RelativeSource AncestorType=ListBoxItem}, Path=IsSelected}" Value="True">
                  <Setter TargetName="card" Property="BorderBrush" Value="#5B6CF0"/>
                  <Setter TargetName="card" Property="BorderThickness" Value="2"/>
                </DataTrigger>
              </DataTemplate.Triggers>
            </DataTemplate>
          </ListBox.ItemTemplate>
        </ListBox>
      </Grid>

      <!-- Right: Types of the selected family -->
      <Border Grid.Column="2" Background="#EEF0F4" Padding="12"
              BorderBrush="#D1D5DB" BorderThickness="1,0,0,0">
        <Grid>
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <TextBlock x:Name="txt_type_title" Text="Types" FontWeight="SemiBold"
                     TextWrapping="Wrap" Margin="0,2,0,8"/>
          <Border Grid.Row="1" CornerRadius="14" Background="White"
                  BorderBrush="#9CA3AF" BorderThickness="1" Margin="0,0,0,8">
            <TextBox x:Name="txt_type_search" BorderThickness="0" Height="28"
                     Margin="10,0" VerticalContentAlignment="Center"
                     TextChanged="type_search_changed"/>
          </Border>
          <ListBox x:Name="lb_types" Grid.Row="2" Background="White"
                   BorderBrush="#C4C8CF"
                   SelectionChanged="type_selected"
                   MouseDoubleClick="type_double_click">
            <ListBox.ItemTemplate>
              <DataTemplate>
                <DockPanel Margin="2,3">
                  <TextBlock DockPanel.Dock="Right" Text="{Binding Placed}"
                             Foreground="#6B7280" Margin="8,0,0,0"/>
                  <TextBlock Text="{Binding Name}" TextTrimming="CharacterEllipsis"/>
                </DockPanel>
              </DataTemplate>
            </ListBox.ItemTemplate>
          </ListBox>
        </Grid>
      </Border>
    </Grid>

    <!-- Footer -->
    <Border Grid.Row="1" Background="#EEF0F4" Padding="16,10"
            BorderBrush="#D1D5DB" BorderThickness="0,1,0,0">
      <DockPanel>
        <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
          <Button Content="Refresh" Style="{StaticResource Pill}" Width="90"
                  Margin="0,0,8,0" Click="refresh_click"/>
          <Button Content="Rebuild Thumbnails" Style="{StaticResource Pill}"
                  Margin="0,0,14,0" Click="rebuild_click"/>
          <Button Content="Place" Style="{StaticResource Primary}" Click="place_click"/>
        </StackPanel>
        <TextBlock x:Name="txt_status" VerticalAlignment="Center" Foreground="#6B7280"/>
      </DockPanel>
    </Border>
    </Grid>
    </TabItem>

    <!-- ===================== Filled Regions tab ===================== -->
    <TabItem Header="Filled Regions">
    <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="250"/>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="240"/>
      </Grid.ColumnDefinitions>

      <!-- Left: Recent / Favorites / Groups -->
      <Border Grid.Column="0" Background="#E4E6EA" Padding="14">
        <DockPanel>
          <StackPanel DockPanel.Dock="Top" Margin="0,0,0,10">
            <Button Style="{StaticResource Pill}" Content="&#x23F0;  RECENT"
                    HorizontalContentAlignment="Left" Margin="0,0,0,8"
                    Click="fr_recent_click"/>
            <Button Style="{StaticResource Pill}" Content="&#x2665;  FAVORITES"
                    HorizontalContentAlignment="Left" Click="fr_fav_click"/>
          </StackPanel>
          <TreeView x:Name="fr_tree" Background="Transparent" BorderThickness="0"
                    SelectedItemChanged="fr_tree_changed"/>
        </DockPanel>
      </Border>

      <!-- Middle: search + region type cards -->
      <Grid Grid.Column="1" Margin="10,0,10,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
        </Grid.RowDefinitions>

        <DockPanel Grid.Row="0" Margin="4,10,4,6">
          <TextBlock x:Name="fr_count" DockPanel.Dock="Right" Foreground="#6B7280"/>
          <TextBlock x:Name="fr_folder" FontWeight="SemiBold"/>
        </DockPanel>

        <Border Grid.Row="1" CornerRadius="18" Background="White"
                BorderBrush="#9CA3AF" BorderThickness="1" Margin="4,0,4,10">
          <DockPanel Margin="14,0,8,0">
            <Button DockPanel.Dock="Right" Content="&#x2715;" Style="{StaticResource Flat}"
                    Foreground="#6B7280" Width="26" Click="fr_clear_click"/>
            <TextBox x:Name="fr_search" BorderThickness="0" Height="34"
                     VerticalContentAlignment="Center" TextChanged="fr_search_changed"/>
          </DockPanel>
        </Border>

        <ListBox x:Name="fr_list" Grid.Row="2" Background="Transparent"
                 BorderThickness="0" SelectionMode="Single"
                 ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                 SelectionChanged="fr_item_selected"
                 MouseDoubleClick="fr_item_double_click">
          <ListBox.ItemsPanel>
            <ItemsPanelTemplate><WrapPanel/></ItemsPanelTemplate>
          </ListBox.ItemsPanel>
          <ListBox.ItemContainerStyle>
            <Style TargetType="ListBoxItem">
              <Setter Property="Template">
                <Setter.Value>
                  <ControlTemplate TargetType="ListBoxItem">
                    <ContentPresenter/>
                  </ControlTemplate>
                </Setter.Value>
              </Setter>
            </Style>
          </ListBox.ItemContainerStyle>
          <ListBox.ItemTemplate>
            <DataTemplate>
              <Border x:Name="card" Width="190" Height="215" Margin="5"
                      CornerRadius="14" Background="White"
                      BorderBrush="#C4C8CF" BorderThickness="1"
                      ToolTip="{Binding Key}">
                <Grid Margin="10">
                  <Grid.RowDefinitions>
                    <RowDefinition Height="100"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                  </Grid.RowDefinitions>
                  <Grid Grid.Row="0">
                    <TextBlock Text="No preview" Foreground="#C4C8CF"
                               HorizontalAlignment="Center" VerticalAlignment="Center"/>
                    <Image Source="{Binding Thumb}" Stretch="Uniform" Margin="2"/>
                  </Grid>
                  <TextBlock Grid.Row="1" Text="{Binding Name}" TextWrapping="Wrap"
                             MaxHeight="40" FontSize="13" FontWeight="SemiBold"
                             Margin="2,6,2,2"/>
                  <TextBlock Grid.Row="2" Text="{Binding Sub}" TextTrimming="CharacterEllipsis"
                             Foreground="#6B7280" FontSize="11" Margin="2,0"/>
                  <TextBlock Grid.Row="3" Text="{Binding Placed}"
                             Foreground="#374151" FontSize="11" Margin="2,2,2,0"/>
                  <Button Grid.Row="4" Content="{Binding Heart}"
                          Style="{StaticResource Flat}" FontSize="16"
                          Foreground="#374151" HorizontalAlignment="Right"
                          VerticalAlignment="Bottom" Padding="4"/>
                </Grid>
              </Border>
              <DataTemplate.Triggers>
                <DataTrigger Binding="{Binding RelativeSource={RelativeSource AncestorType=ListBoxItem}, Path=IsSelected}" Value="True">
                  <Setter TargetName="card" Property="BorderBrush" Value="#5B6CF0"/>
                  <Setter TargetName="card" Property="BorderThickness" Value="2"/>
                </DataTrigger>
              </DataTemplate.Triggers>
            </DataTemplate>
          </ListBox.ItemTemplate>
        </ListBox>
      </Grid>

      <!-- Right: details of the selected region type -->
      <Border Grid.Column="2" Background="#EEF0F4" Padding="14"
              BorderBrush="#D1D5DB" BorderThickness="1,0,0,0">
        <StackPanel>
          <TextBlock x:Name="fr_title" Text="Filled Region Type" FontWeight="SemiBold"
                     TextWrapping="Wrap" Margin="0,2,0,8"/>
          <Border Background="White" BorderBrush="#C4C8CF" BorderThickness="1"
                  CornerRadius="10" Height="150" Padding="6">
            <Grid>
              <TextBlock Text="No preview" Foreground="#C4C8CF"
                         HorizontalAlignment="Center" VerticalAlignment="Center"/>
              <Image x:Name="fr_preview" Stretch="Uniform"/>
            </Grid>
          </Border>
          <TextBlock Text="Foreground" Foreground="#6B7280" FontSize="11" Margin="0,14,0,3"/>
          <StackPanel Orientation="Horizontal">
            <Border x:Name="fr_sw_fg" Width="16" Height="16" CornerRadius="3"
                    BorderBrush="#9CA3AF" BorderThickness="1" Margin="0,0,8,0"/>
            <TextBlock x:Name="fr_fg_txt" TextWrapping="Wrap" MaxWidth="170"/>
          </StackPanel>
          <TextBlock Text="Background" Foreground="#6B7280" FontSize="11" Margin="0,10,0,3"/>
          <StackPanel Orientation="Horizontal">
            <Border x:Name="fr_sw_bg" Width="16" Height="16" CornerRadius="3"
                    BorderBrush="#9CA3AF" BorderThickness="1" Margin="0,0,8,0"/>
            <TextBlock x:Name="fr_bg_txt" TextWrapping="Wrap" MaxWidth="170"/>
          </StackPanel>
          <TextBlock x:Name="fr_info_txt" Foreground="#374151" Margin="0,14,0,0"
                     TextWrapping="Wrap"/>
        </StackPanel>
      </Border>
    </Grid>

    <!-- Footer -->
    <Border Grid.Row="1" Background="#EEF0F4" Padding="16,10"
            BorderBrush="#D1D5DB" BorderThickness="0,1,0,0">
      <DockPanel>
        <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
          <Button Content="Open Thumbnail Folder" Style="{StaticResource Pill}"
                  Margin="0,0,8,0" Click="fr_open_folder_click"/>
          <Button Content="Refresh" Style="{StaticResource Pill}" Width="90"
                  Margin="0,0,8,0" Click="refresh_click"/>
          <Button Content="Rebuild Thumbnails" Style="{StaticResource Pill}"
                  Margin="0,0,14,0" Click="fr_rebuild_click"/>
          <Button Content="Draw Filled Region" Style="{StaticResource Primary}"
                  ToolTip="Closes this window and starts Revit's Filled Region sketch with the selected type"
                  Click="fr_draw_click"/>
        </StackPanel>
        <TextBlock x:Name="fr_status" VerticalAlignment="Center" Foreground="#6B7280"/>
      </DockPanel>
    </Border>
    </Grid>
    </TabItem>
    </TabControl>
  </Grid>
</Window>
"""


class BrowserWindow(forms.WPFWindow):
    # class-level defaults so event handlers are safe while the XAML is loading
    ready = False
    current_family = None
    updating_types = False
    fr_selected_tvi = None
    fr_mode = "folder"
    fr_group = None

    def __init__(self, settings, items, state, fr_items=None):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        area = SystemParameters.WorkArea            # already in scaled units
        self.Width = min(self.Width, area.Width)
        self.Height = min(self.Height, area.Height)
        self.settings = settings
        self.items = items
        self.fr_items = fr_items or []
        self.fr_result = None           # chosen FilledRegionType
        self.fr_mode = "folder"         # folder | recent | fav
        self.fr_group = state.get("fr_group")
        self.fr_selected_tvi = None
        self.state = state              # remembers group/search/selection between reopenings
        self.result = None              # chosen FamilySymbol
        self.action = None              # None | "refresh" | "rebuild"
        self.mode = "folder"            # folder | recent | fav
        self.group = state.get("group")
        self.selected_tvi = None
        self.ready = False
        self.txt_search.Text = state.get("search", u"")
        self.lb_items.AddHandler(Button.ClickEvent, RoutedEventHandler(self.heart_click))
        self.fr_search.Text = state.get("fr_search", u"")
        self.fr_list.AddHandler(Button.ClickEvent, RoutedEventHandler(self.fr_heart_click))
        self.build_tree()
        self.fr_build_tree()
        self.ready = True
        self.refresh()
        self.fr_refresh()
        self.tabs.SelectedIndex = state.get("tab", 0)

    # ---- tree ------------------------------------------------------------
    def build_tree(self):
        self.tree.Items.Clear()
        self.selected_tvi = None
        if not self.items:
            self.txt_folder.Text = u"No Detail Item families in this project"
            self.txt_status.Text = u"Load a Detail Item family into the project first."
            return

        counts = {}
        for it in self.items:
            counts[it.Group] = counts.get(it.Group, 0) + 1

        root = TreeViewItem()
        root.Header = u"All Detail Items ({})".format(len(self.items))
        root.Tag = ALL_TAG
        target = root
        for g in sorted(counts.keys(), key=lambda s: s.lower()):
            child = TreeViewItem()
            child.Header = u"{} ({})".format(g, counts[g])
            child.Tag = g
            root.Items.Add(child)
            if g == self.group:
                target = child
        self.tree.Items.Add(root)
        root.IsExpanded = True
        target.IsSelected = True

    def deselect_tree(self):
        if self.selected_tvi is not None:
            self.selected_tvi.IsSelected = False
            self.selected_tvi = None

    # ---- family cards ----------------------------------------------------
    def source_items(self):
        by_key = dict((i.Key, i) for i in self.items)
        if self.mode == "recent":
            return [by_key[k] for k in self.settings["recent"] if k in by_key]
        if self.mode == "fav":
            return [by_key[k] for k in self.settings["favorites"] if k in by_key]
        if self.group:
            return [i for i in self.items if i.Group == self.group]
        return list(self.items)

    def refresh(self):
        text = (self.txt_search.Text or u"").strip().lower()
        favs = self.settings["favorites"]
        shown = []
        for it in self.source_items():
            it.Heart = HEART_ON if it.Key in favs else HEART_OFF
            if text in it.Key.lower() or any(text in name for name in it.TypeNames):
                shown.append(it)
        self.lb_items.ItemsSource = shown

        # restore the previously selected family (e.g. after placing and reopening)
        key = self.state.get("selected")
        for it in shown:
            if it.Key == key:
                self.lb_items.SelectedItem = it
                self.lb_items.ScrollIntoView(it)
                break

        if self.mode == "recent":
            self.txt_folder.Text = u"Recent"
        elif self.mode == "fav":
            self.txt_folder.Text = u"Favorites"
        elif self.group:
            self.txt_folder.Text = u"Group:  " + self.group
        else:
            self.txt_folder.Text = u"All Detail Items"
        self.txt_count.Text = u"{} items".format(len(shown))
        self.txt_status.Text = u"{} detail item families in project".format(len(self.items))
        failed = [i for i in self.items if i.Problem]
        if failed:
            self.txt_status.Text += u"  \u2022  {} without preview (hover for details)".format(
                len(failed))
            lines = [u"{}: {}".format(i.Name, i.Problem) for i in failed[:20]]
            if len(failed) > 20:
                lines.append(u"... and {} more".format(len(failed) - 20))
            self.txt_status.ToolTip = u"\n".join(lines)

    # ---- types panel -----------------------------------------------------
    def refresh_types(self):
        fam = self.current_family
        if fam is None:
            self.lb_types.ItemsSource = None
            self.txt_type_title.Text = u"Types"
            return
        text = (self.txt_type_search.Text or u"").strip().lower()
        rows = [TypeItem(s, fam.Info.TypeCounts.get(s.Id.ToString(), 0))
                for s in fam.Symbols]
        rows.sort(key=lambda r: natural_key(r.Name))
        rows = [r for r in rows if text in r.Name.lower()]
        self.lb_types.ItemsSource = rows
        self.txt_type_title.Text = u"Types: {} ({})".format(fam.Name, len(fam.Symbols))
        # the type chosen before, else the first one that matches the main search
        search = (self.txt_search.Text or u"").strip().lower()
        idx = 0
        for n, r in enumerate(rows):
            if r.Name == self.state.get("type"):
                idx = n
                break
        else:
            for n, r in enumerate(rows):
                if search in r.Name.lower():
                    idx = n
                    break
        if rows:
            self.lb_types.SelectedIndex = idx
            self.lb_types.ScrollIntoView(rows[idx])

    def item_selected(self, sender, args):
        if not self.ready:
            return
        sel = self.lb_items.SelectedItem
        self.current_family = sel
        if sel is not None and sel.Key != self.state.get("selected"):
            self.state["selected"] = sel.Key
            self.state["type"] = None
            self.updating_types = True
            self.txt_type_search.Text = u""
            self.updating_types = False
        self.refresh_types()

    def type_selected(self, sender, args):
        t = self.lb_types.SelectedItem
        if self.ready and t is not None:
            self.state["type"] = t.Name

    def type_search_changed(self, sender, args):
        if self.ready and not self.updating_types:
            self.refresh_types()

    def type_double_click(self, sender, args):
        self._accept()

    # ---- events ----------------------------------------------------------
    def tree_changed(self, sender, args):
        tvi = args.NewValue
        if tvi is None:
            return
        self.selected_tvi = tvi
        self.mode = "folder"
        self.group = None if tvi.Tag == ALL_TAG else tvi.Tag
        self.state["group"] = self.group
        if self.ready:
            self.refresh()

    def recent_click(self, sender, args):
        self.mode = "recent"
        self.deselect_tree()
        self.refresh()

    def fav_click(self, sender, args):
        self.mode = "fav"
        self.deselect_tree()
        self.refresh()

    def search_changed(self, sender, args):
        self.state["search"] = self.txt_search.Text or u""
        if self.ready:
            # let a search for another type name choose the type again
            text = self.state["search"].strip().lower()
            if not any(text in (self.state.get(k) or u"").lower() for k in ("selected", "type")):
                self.state["type"] = None
            self.refresh()

    def clear_click(self, sender, args):
        self.txt_search.Text = u""

    def heart_click(self, sender, args):
        btn = args.OriginalSource
        if not isinstance(btn, Button):
            return
        item = btn.DataContext
        if not hasattr(item, "Key"):
            return
        favs = self.settings["favorites"]
        if item.Key in favs:
            favs.remove(item.Key)
            item.Heart = HEART_OFF
        else:
            favs.append(item.Key)
            item.Heart = HEART_ON
        btn.Content = item.Heart
        save_settings(self.settings)
        args.Handled = True
        if self.mode == "fav":
            self.refresh()

    # Refresh / Rebuild close the window; the main loop does the API work
    # outside the dialog, then reopens it.
    def refresh_click(self, sender, args):
        self.action = "refresh"
        self.Close()

    def rebuild_click(self, sender, args):
        self.action = "rebuild"
        self.Close()

    def _accept(self):
        fam = self.lb_items.SelectedItem
        if fam is None:
            self.txt_status.Text = u"Select a family first."
            return
        t = self.lb_types.SelectedItem
        if t is None:
            self.txt_status.Text = u"Select a type first."
            return
        self.result = t.Symbol
        recent = self.settings["recent"]
        if fam.Key in recent:
            recent.remove(fam.Key)
        recent.insert(0, fam.Key)
        del recent[30:]
        save_settings(self.settings)
        self.Close()

    def place_click(self, sender, args):
        self._accept()

    def item_double_click(self, sender, args):
        self._accept()

    def window_closing(self, sender, args):
        try:
            self.state["tab"] = self.tabs.SelectedIndex     # reopen on the same tab
        except Exception:
            pass

    # ======================================================================
    # Filled Regions tab
    # ======================================================================
    def fr_build_tree(self):
        self.fr_tree.Items.Clear()
        self.fr_selected_tvi = None
        if not self.fr_items:
            self.fr_folder.Text = u"No Filled Region types in this project"
            return
        counts = {}
        for it in self.fr_items:
            counts[it.Group] = counts.get(it.Group, 0) + 1

        root = TreeViewItem()
        root.Header = u"All Filled Regions ({})".format(len(self.fr_items))
        root.Tag = ALL_TAG
        target = root
        for g in sorted(counts.keys(), key=lambda x: x.lower()):
            child = TreeViewItem()
            child.Header = u"{} ({})".format(g, counts[g])
            child.Tag = g
            root.Items.Add(child)
            if g == self.fr_group:
                target = child
        self.fr_tree.Items.Add(root)
        root.IsExpanded = True
        target.IsSelected = True

    def fr_deselect_tree(self):
        if self.fr_selected_tvi is not None:
            self.fr_selected_tvi.IsSelected = False
            self.fr_selected_tvi = None

    def fr_source_items(self):
        by_key = dict((i.Key, i) for i in self.fr_items)
        if self.fr_mode == "recent":
            return [by_key[k] for k in self.settings["fr_recent"] if k in by_key]
        if self.fr_mode == "fav":
            return [by_key[k] for k in self.settings["fr_favorites"] if k in by_key]
        if self.fr_group:
            return [i for i in self.fr_items if i.Group == self.fr_group]
        return list(self.fr_items)

    def fr_refresh(self):
        text = (self.fr_search.Text or u"").strip().lower()
        favs = self.settings["fr_favorites"]
        shown = []
        for it in self.fr_source_items():
            it.Heart = HEART_ON if it.Key in favs else HEART_OFF
            if text in it.Key.lower():
                shown.append(it)
        self.fr_list.ItemsSource = shown

        key = self.state.get("fr_selected")
        for it in shown:
            if it.Key == key:
                self.fr_list.SelectedItem = it
                self.fr_list.ScrollIntoView(it)
                break

        if self.fr_mode == "recent":
            self.fr_folder.Text = u"Recent"
        elif self.fr_mode == "fav":
            self.fr_folder.Text = u"Favorites"
        elif self.fr_group:
            self.fr_folder.Text = u"Group:  " + self.fr_group
        else:
            self.fr_folder.Text = u"All Filled Regions"
        self.fr_count.Text = u"{} types".format(len(shown))
        self.fr_status.Text = u"{} filled region types in project".format(len(self.fr_items))

    def fr_show_detail(self, it):
        if it is None:
            self.fr_title.Text = u"Filled Region Type"
            self.fr_preview.Source = None
            self.fr_sw_fg.Background = Brushes.Transparent
            self.fr_sw_bg.Background = Brushes.Transparent
            self.fr_fg_txt.Text = u""
            self.fr_bg_txt.Text = u""
            self.fr_info_txt.Text = u""
            return
        info = it.Info
        self.fr_title.Text = info.Name
        self.fr_preview.Source = it.Thumb
        self.fr_sw_fg.Background = to_brush(info.FgColor)
        self.fr_sw_bg.Background = to_brush(info.BgColor)
        self.fr_fg_txt.Text = info.FgName
        self.fr_bg_txt.Text = info.BgName
        self.fr_info_txt.Text = u"Masking: {}\nPlaced in project: {}".format(
            u"Yes" if info.Masking else u"No", info.Placed)

    def fr_item_selected(self, sender, args):
        if not self.ready:
            return
        it = self.fr_list.SelectedItem
        if it is not None:
            self.state["fr_selected"] = it.Key
        self.fr_show_detail(it)

    def fr_tree_changed(self, sender, args):
        tvi = args.NewValue
        if tvi is None:
            return
        self.fr_selected_tvi = tvi
        self.fr_mode = "folder"
        self.fr_group = None if tvi.Tag == ALL_TAG else tvi.Tag
        self.state["fr_group"] = self.fr_group
        if self.ready:
            self.fr_refresh()

    def fr_recent_click(self, sender, args):
        self.fr_mode = "recent"
        self.fr_deselect_tree()
        self.fr_refresh()

    def fr_fav_click(self, sender, args):
        self.fr_mode = "fav"
        self.fr_deselect_tree()
        self.fr_refresh()

    def fr_search_changed(self, sender, args):
        self.state["fr_search"] = self.fr_search.Text or u""
        if self.ready:
            self.fr_refresh()

    def fr_clear_click(self, sender, args):
        self.fr_search.Text = u""

    def fr_heart_click(self, sender, args):
        btn = args.OriginalSource
        if not isinstance(btn, Button):
            return
        item = btn.DataContext
        if not hasattr(item, "Key"):
            return
        favs = self.settings["fr_favorites"]
        if item.Key in favs:
            favs.remove(item.Key)
            item.Heart = HEART_OFF
        else:
            favs.append(item.Key)
            item.Heart = HEART_ON
        btn.Content = item.Heart
        save_settings(self.settings)
        args.Handled = True
        if self.fr_mode == "fav":
            self.fr_refresh()

    def fr_open_folder_click(self, sender, args):
        try:
            if not os.path.isdir(REGION_THUMB_DIR):
                os.makedirs(REGION_THUMB_DIR)
            Process.Start(REGION_THUMB_DIR)
        except Exception:
            pass

    def fr_rebuild_click(self, sender, args):
        self.action = "rebuild_fr"
        self.Close()

    def _fr_accept(self):
        it = self.fr_list.SelectedItem
        if it is None:
            self.fr_status.Text = u"Select a filled region type first."
            return
        self.fr_result = it.Type
        recent = self.settings["fr_recent"]
        if it.Key in recent:
            recent.remove(it.Key)
        recent.insert(0, it.Key)
        del recent[30:]
        save_settings(self.settings)
        self.action = "draw_fr"
        self.Close()

    def fr_draw_click(self, sender, args):
        self._fr_accept()

    def fr_item_double_click(self, sender, args):
        self._fr_accept()


# ---------------------------------------------------------------------------
# Place
# ---------------------------------------------------------------------------
def place_symbol(sym):
    if not sym.IsActive:
        t = Transaction(doc, "Activate Detail Item Type")
        t.Start()
        sym.Activate()
        t.Commit()
    try:
        uidoc.PromptForFamilyInstancePlacement(sym)   # Esc to finish
    except OperationCanceledException:
        pass


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if doc.IsFamilyDocument:
    forms.alert("Run this tool in a project, not in the Family Editor.", exitscript=True)

if doc.ActiveView.ViewType in (ViewType.ThreeD, ViewType.Schedule,
                               ViewType.ProjectBrowser, ViewType.SystemBrowser):
    forms.alert("The active view does not support 2D detail items.", exitscript=True)

delete_temp_regions(doc)        # clean up any leftover temporary region
settings = load_settings()
state = {"group": None, "search": u"", "selected": None, "type": None,
         "tab": 0, "fr_group": None, "fr_search": u"", "fr_selected": None}
rebuild = False
rebuild_fr = False

while True:
    infos = collect_families()
    ensure_thumbs(infos, rebuild=rebuild)      # all API work happens here, outside the dialog
    rebuild = False
    rinfos = collect_regions()
    ensure_region_thumbs(rinfos, rebuild=rebuild_fr)
    rebuild_fr = False

    win = BrowserWindow(settings, [FamItem(i) for i in infos], state,
                        [RegionItem(i) for i in rinfos])
    win.ShowDialog()

    if win.action == "refresh":
        THUMBS.clear()
        continue
    if win.action == "rebuild":
        rebuild = True
        continue
    if win.action == "rebuild_fr":
        rebuild_fr = True
        continue
    if win.action == "draw_fr":
        if win.fr_result is not None:
            try:
                start_region_sketch(win.fr_result)
            except Exception as ex:
                forms.alert(u"Could not start the Filled Region sketch:\n\n{}".format(ex))
                continue
        break                    # end the script so Revit can run the sketch command
    if win.result is None:
        break

    place_symbol(win.result)