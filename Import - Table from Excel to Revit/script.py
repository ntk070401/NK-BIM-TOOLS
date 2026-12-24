# -*- coding: utf-8 -*-
"""Create a table (detail lines + text notes) in the active view
from data copied from Excel (Ctrl+C on a selected range).

Reads Excel's HTML clipboard format to preserve:
  - merged cells (colspan/rowspan)
  - text alignment (horizontal + vertical), read from inline style OR
    from the cell's CSS class (Excel usually stores alignment there)
  - actual column widths / row heights (from Excel's <col>/<tr> style)
  - Bold / Italic / Underline, per cell or per character run, read from
    Excel's CSS classes, inline styles and <b>/<i>/<u>/<font> tags, and
    applied to each Text Note with Revit FormattedText (the selected Text
    Note Type is used as-is; no Text Note Types are duplicated)

Table geometry is scaled by the current view's Scale so the printed
size on paper matches what you type in inches, regardless of the
view's drawing scale at creation time. (Note: this is a one-time
scale-correct creation; if you change the view scale afterwards,
the table will NOT auto-resize - you would need to recreate it.)

TextNote width is measured against the actual rendered width of each
cell's text (at the chosen Text Note Type's real font/size) so long
text stays on one line (overflowing past the cell, like Excel) rather
than wrapping into two lines just because the cell column is narrow.
Cells with Wrap Text on in Excel do wrap at the cell width.

The table is laid out along the right and up directions of the view, so it
also works in sections, elevations and rotated plans. It is put in a detail
group. Run the tool with that group selected to replace it with the cells
that are on the clipboard now.

Falls back to plain tab-separated text (uniform cell size, no merge,
no alignment) if Excel HTML clipboard data is not available.

Input values are validated before geometry creation, and unavailable fonts
fall back to Arial for text-width measurement.
"""
__title__ = "Table\nExcel to Revit"
__doc__ = "Create a table in the active view from data copied from Excel"
__author__ = "KMNguyen"

import re
import clr

clr.AddReference('System.Windows.Forms')
clr.AddReference('System.Drawing')
clr.AddReference('System')

from System import IO
from System.Collections.Generic import List
from System.Net import WebUtility
from System.Drawing import Size, SizeF, Font, FontStyle, GraphicsUnit, Bitmap, Graphics
from System.Windows.Forms import (
    Clipboard, Form, Label as WinLabel,
    ComboBox as WinComboBox, Button as WinButton, DialogResult,
    FormStartPosition, ComboBoxStyle, FormBorderStyle, AutoScaleMode,
    TableLayoutPanel, FlowLayoutPanel, DockStyle, FlowDirection,
    SizeType, ColumnStyle, RowStyle, Padding, AutoSizeMode, AnchorStyles
)

from Autodesk.Revit.DB import (
    Line, Transaction, TextNote, TextNoteOptions, TextNoteType,
    FilteredElementCollector, HorizontalTextAlignment, VerticalTextAlignment,
    ViewType, BuiltInCategory, GraphicsStyleType, BuiltInParameter, TextRange,
    Element, ElementId, Group, GroupType, DetailCurve, Plane, SketchPlane,
    SubTransaction, TransactionGroup
)
from Autodesk.Revit.Exceptions import (
    InvalidOperationException, OperationCanceledException
)

from pyrevit import forms, revit, script

doc = revit.doc
uidoc = revit.uidoc
view = doc.ActiveView

INCH_TO_FT = 1.0 / 12.0
PT_TO_INCH = 1.0 / 72.0

# Fixed defaults for values that used to be manual Table Setup inputs.
DEFAULT_FALLBACK_WIDTH_IN = 1.0
DEFAULT_FALLBACK_HEIGHT_IN = 0.3
DEFAULT_PADDING_PERCENT = 10.0
BASE_TEXT_SIZE_IN = 3.0 / 32.0  # size-multiplier reference (3/32" text)

GROUP_PREFIX = 'Excel Table '   # name of the detail groups made by this tool

def inch_to_ft(value_inch):
    """Convert an inch value to Revit internal feet."""
    return value_inch * INCH_TO_FT

def pt_to_ft(value_pt):
    """Convert a point (1/72 inch) value to Revit internal feet."""
    return inch_to_ft(value_pt * PT_TO_INCH)

def measure_text_width_ft(text, font_family, point_size, font_style, width_factor):
    """Estimate one-line rendered width in feet (paper-space).

    If the selected font is unavailable on the machine, use Arial as a
    conservative fallback instead of aborting table creation.
    """
    if not text:
        return 0.0

    bmp = Bitmap(1, 1)
    g = Graphics.FromImage(bmp)
    measure_font = None
    try:
        try:
            measure_font = Font(font_family, point_size, font_style, GraphicsUnit.Point)
        except Exception:
            measure_font = Font('Arial', point_size, font_style, GraphicsUnit.Point)

        size = g.MeasureString(text, measure_font)
        width_inch = (size.Width / g.DpiX) * width_factor
        return inch_to_ft(width_inch)
    finally:
        if measure_font is not None:
            measure_font.Dispose()
        g.Dispose()
        bmp.Dispose()

# ---------------------------------------------------------------------------
# 0. Validate active view
# ---------------------------------------------------------------------------
allowed_view_types = [
    ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.Elevation,
    ViewType.Section, ViewType.DraftingView, ViewType.EngineeringPlan,
    ViewType.Legend, ViewType.Detail, ViewType.AreaPlan
]
if view.ViewType not in allowed_view_types:
    forms.alert(
        'Current view type is not supported for Detail Lines / Text Notes.\n'
        'Please switch to a Plan, Section, Elevation, Legend or Drafting view.',
        exitscript=True
    )

view_scale = view.Scale if view.Scale else 1

# The table is drawn along these axes: x to the right and y up on the screen.
AXIS_X = view.RightDirection
AXIS_Y = view.UpDirection


def is_plan_view():
    """True when the view looks straight up or down."""
    return abs(view.ViewDirection.Z) > 0.999


# ---------------------------------------------------------------------------
# 0b. An existing table can be selected to update it
# ---------------------------------------------------------------------------
def element_name(element):
    """Element.Name, which some IronPython versions cannot read on types."""
    try:
        return element.Name
    except Exception:
        return Element.Name.GetValue(element)


def find_selected_table():
    """The selected detail group made by this tool, or None."""
    groups = []
    for element_id in uidoc.Selection.GetElementIds():
        element = doc.GetElement(element_id)
        if isinstance(element, Group) and element.OwnerViewId == view.Id:
            if element_name(element.GroupType).startswith(GROUP_PREFIX):
                groups.append(element)
    return groups[0] if len(groups) == 1 else None


def read_table(group):
    """(top-left corner, line style name, Text Note Type name) of an existing table.

    Read from the drawn elements, so it is right even after the table was moved.
    The last two are None when the group has no lines or no text.
    """
    points, style_name, type_name = [], None, None
    for member_id in group.GetMemberIds():
        member = doc.GetElement(member_id)
        if isinstance(member, DetailCurve):
            points.extend(member.GeometryCurve.GetEndPoint(i) for i in (0, 1))
            style_name = style_name or element_name(member.LineStyle)
        elif isinstance(member, TextNote):
            type_name = type_name or element_name(doc.GetElement(member.GetTypeId()))
    if not points:
        return None, style_name, type_name
    base = points[0]
    left = min((p - base).DotProduct(AXIS_X) for p in points)
    top = max((p - base).DotProduct(AXIS_Y) for p in points)
    return base + AXIS_X * left + AXIS_Y * top, style_name, type_name


old_table = find_selected_table()
old_corner = old_style = old_type = None
if old_table is not None:
    UPDATE, CREATE = 'Update the selected table', 'Create a new table'
    choice = forms.CommandSwitchWindow.show(
        [UPDATE, CREATE], message='An Excel table is selected')
    if not choice:
        script.exit()
    if choice == UPDATE:
        old_corner, old_style, old_type = read_table(old_table)
    if old_corner is None:
        old_table = None

# ---------------------------------------------------------------------------
# 1. Read table data from clipboard
#    Preferred: "HTML Format" (Excel writes real table markup with
#    colspan/rowspan/style/col-width/row-height/CSS classes so we can
#    rebuild merges, alignment, and true column/row sizes).
#    Fallback: plain text, tab-separated (uniform size, no merge/align).
# ---------------------------------------------------------------------------

def get_clipboard_html():
    """Return (fragment, raw_html) from clipboard 'HTML Format', or (None, None).
    fragment = content between <!--StartFragment--> / <!--EndFragment-->
    raw_html = the full HTML document (needed to read the <style> block,
    which sits before StartFragment and holds Excel's alignment rules)."""
    if not Clipboard.ContainsData('HTML Format'):
        return None, None
    raw_obj = Clipboard.GetData('HTML Format')
    if raw_obj is None:
        return None, None
    if isinstance(raw_obj, IO.Stream):
        reader = IO.StreamReader(raw_obj)
        raw_html = reader.ReadToEnd()
    else:
        raw_html = str(raw_obj)

    start_marker = '<!--StartFragment-->'
    end_marker = '<!--EndFragment-->'
    start_idx = raw_html.find(start_marker)
    end_idx = raw_html.find(end_marker)
    if start_idx != -1 and end_idx != -1:
        fragment = raw_html[start_idx + len(start_marker):end_idx]
    else:
        fragment = raw_html
    return fragment, raw_html

FLAG_KEYS = ('bold', 'italic', 'underline')
NO_FORMAT = (False, False, False)
VOID_TAGS = ('br', 'img', 'hr', 'meta', 'input', 'col', 'wbr', 'link')
TAG_RE = re.compile(r'<!--.*?-->|<(/?)([a-zA-Z][\w:\-]*)([^>]*)>', re.S)


def parse_style_flags(style_text):
    """Read bold/italic/underline from a CSS declaration string.

    Only properties that are explicitly present are returned, so a nested
    style such as font-weight:400 can switch bold off again.
    """
    flags = {}
    if not style_text:
        return flags

    weight_m = re.search(r'font-weight\s*:\s*["\']?([\w\-]+)', style_text, re.I)
    if weight_m:
        weight = weight_m.group(1).lower()
        if weight.isdigit():
            flags['bold'] = int(weight) >= 600
        else:
            flags['bold'] = weight in ('bold', 'bolder')

    style_m = re.search(r'font-style\s*:\s*["\']?([\w\-]+)', style_text, re.I)
    if style_m:
        flags['italic'] = style_m.group(1).lower() in ('italic', 'oblique')

    deco_m = re.search(r'text-decoration(?:-line)?\s*:\s*([^;"\']+)', style_text, re.I)
    if deco_m:
        deco = deco_m.group(1).lower()
        if 'underline' in deco:
            flags['underline'] = True
        elif 'none' in deco:
            flags['underline'] = False

    # Excel-specific underline property (single, double, accounting, none)
    ul_m = re.search(r'text-underline-style\s*:\s*["\']?([\w\-]+)', style_text, re.I)
    if ul_m:
        flags['underline'] = ul_m.group(1).lower() != 'none'

    return flags


def merge_flags(base, updates):
    """Return a (bold, italic, underline) tuple with updates applied."""
    values = list(base)
    for idx, key in enumerate(FLAG_KEYS):
        if key in updates:
            values[idx] = bool(updates[key])
    return tuple(values)


def get_attr_value(attrs, name):
    """Read an HTML attribute value (double-quoted, single-quoted or bare)."""
    pattern = r'\b' + name + r'\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))'
    m = re.search(pattern, attrs, re.I)
    if not m:
        return None
    for group in m.groups():
        if group is not None:
            return group
    return None


def element_flags(tag_name, attrs, base, css_classes):
    """Formatting of an HTML element: tag semantics, CSS class, inline style."""
    updates = {}
    if tag_name in ('b', 'strong'):
        updates['bold'] = True
    elif tag_name in ('i', 'em'):
        updates['italic'] = True
    elif tag_name in ('u', 'ins'):
        updates['underline'] = True

    class_value = get_attr_value(attrs, 'class')
    if class_value:
        for cls in class_value.split():
            updates.update(css_classes.get(cls, {}).get('format', {}))

    updates.update(parse_style_flags(get_attr_value(attrs, 'style')))
    return merge_flags(base, updates)


def parse_rich_text(inner_html, base_flags, css_classes):
    """Convert cell HTML to plain text plus one format tuple per character.

    Whitespace handling matches a browser: literal source line breaks and
    runs of whitespace collapse to one space; only <br> is a real line break.
    """
    chars = []  # (character, or None for <br>, flags)
    stack = [('', base_flags)]
    pos = 0

    def add_text(chunk, flags):
        if chunk:
            for ch in WebUtility.HtmlDecode(chunk):
                chars.append((ch, flags))

    for m in TAG_RE.finditer(inner_html):
        add_text(inner_html[pos:m.start()], stack[-1][1])
        pos = m.end()
        if m.group(2) is None:  # HTML comment
            continue

        is_closing = m.group(1) == '/'
        tag_name = m.group(2).lower()
        attrs = m.group(3) or ''

        if tag_name == 'br':
            chars.append((None, stack[-1][1]))
            continue
        if is_closing:
            for idx in range(len(stack) - 1, 0, -1):
                if stack[idx][0] == tag_name:
                    del stack[idx:]
                    break
            continue
        if tag_name in VOID_TAGS or attrs.rstrip().endswith('/'):
            continue
        stack.append((tag_name, element_flags(tag_name, attrs, stack[-1][1], css_classes)))

    add_text(inner_html[pos:], stack[-1][1])

    # collapse whitespace, keep intentional <br> line breaks
    collapsed = []
    prev_space = False
    for ch, flags in chars:
        if ch is None:
            collapsed.append((u'\n', flags))
            prev_space = False
        elif ch.isspace():
            if not prev_space:
                collapsed.append((u' ', flags))
            prev_space = True
        else:
            collapsed.append((ch, flags))
            prev_space = False

    # trim spaces at the start/end of every line
    lines = [[]]
    for item in collapsed:
        if item[0] == u'\n':
            lines.append([item])
        else:
            lines[-1].append(item)

    trimmed = []
    for line in lines:
        head = line[:1] if line and line[0][0] == u'\n' else []
        body = line[len(head):]
        while body and body[0][0] == u' ':
            body.pop(0)
        while body and body[-1][0] == u' ':
            body.pop()
        trimmed.extend(head + body)

    # trim leading/trailing blank lines of the whole cell
    while trimmed and trimmed[0][0] in (u' ', u'\n'):
        trimmed.pop(0)
    while trimmed and trimmed[-1][0] in (u' ', u'\n'):
        trimmed.pop()

    text = u''.join(ch for ch, _ in trimmed)
    char_flags = [flags for _, flags in trimmed]
    return text, char_flags


def parse_wrap(style_text):
    """True/False when a CSS text turns Wrap Text on/off, None when it says nothing."""
    m = re.search(r'white-space\s*:\s*([\w\-]+)', style_text or '', re.I)
    return m.group(1).lower() == 'normal' if m else None


def is_hidden(attrs):
    """True for a row or column that is hidden in Excel."""
    return bool(re.search(r'display\s*:\s*none', attrs, re.I))


def parse_hidden_columns(html_fragment):
    """Indexes of the hidden columns, from the <col> tags."""
    hidden, index = set(), 0
    for attrs in re.findall(r'<col\b([^>]*)>', html_fragment, re.I):
        span = int(get_attr_value(attrs, 'span') or 1)
        if is_hidden(attrs):
            hidden.update(range(index, index + span))
        index += span
    return hidden


def drop_hidden(cells, sizes, hidden, start_key, span_key):
    """Take hidden rows (or columns) out of the table. Returns (cells, sizes).

    Merged cells get shorter; cells that are completely hidden disappear.
    """
    kept_cells = []
    for cell in cells:
        first, span = cell[start_key], cell[span_key]
        visible = [i for i in range(first, first + span) if i not in hidden]
        if visible:
            cell[start_key] = visible[0] - len([i for i in hidden if i < visible[0]])
            cell[span_key] = len(visible)
            kept_cells.append(cell)
    if sizes:
        sizes = [size for i, size in enumerate(sizes) if i not in hidden]
    return kept_cells, sizes


def parse_css_classes(raw_html):
    """Parse '.classname { ... }' rules from every <style> block.

    Returns {class_name: {'align': ..., 'valign': ..., 'wrap': ..., 'format': {...}}}.
    Excel stores cell alignment and cell-level Bold/Italic/Underline in
    classes such as .xl65, and rich-text runs in classes such as .font5.
    """
    style_blocks = re.findall(r'<style[^>]*>(.*?)</style>', raw_html, re.S | re.I)
    if not style_blocks:
        return {}

    classes = {}
    for style_block in style_blocks:
        for rule_m in re.finditer(r'\.([\w\-]+)\s*\{([^}]*)\}', style_block, re.S | re.I):
            class_name = rule_m.group(1)
            body = rule_m.group(2)

            align_m = re.search(r'text-align\s*:\s*(\w+)', body, re.I)
            valign_m = re.search(r'vertical-align\s*:\s*(\w+)', body, re.I)

            entry = classes.setdefault(class_name, {})
            wrap = parse_wrap(body)
            if wrap is not None:
                entry['wrap'] = wrap
            if align_m and align_m.group(1).lower() != 'general':
                entry['align'] = align_m.group(1).lower()
            if valign_m:
                entry['valign'] = valign_m.group(1).lower()

            format_flags = parse_style_flags(body)
            if format_flags:
                entry.setdefault('format', {}).update(format_flags)
    return classes


def get_format_runs(char_flags):
    """Group consecutive characters with identical formatting.

    Returns a list of (start, length, (bold, italic, underline)).
    """
    runs = []
    start = 0
    for idx in range(1, len(char_flags) + 1):
        if idx == len(char_flags) or char_flags[idx] != char_flags[start]:
            runs.append((start, idx - start, char_flags[start]))
            start = idx
    return runs


def apply_text_formatting(note, text, char_flags):
    """Apply Bold/Italic/Underline to a Text Note with FormattedText.

    If a whole cell has the same formatting, the whole-text setter is used
    (most robust). Otherwise each character run is formatted by TextRange.
    """
    if not char_flags or not any(any(flags) for flags in char_flags):
        return

    formatted = note.GetFormattedText()
    plain_len = len(formatted.GetPlainText())
    setters = (
        formatted.SetBoldStatus,
        formatted.SetItalicStatus,
        formatted.SetUnderlineStatus,
    )

    visible_flags = [
        flags for ch, flags in zip(text, char_flags) if not ch.isspace()
    ] or char_flags

    for idx, setter in enumerate(setters):
        states = set(flags[idx] for flags in visible_flags)
        if True not in states:
            continue
        if states == set([True]):
            setter(True)
            continue
        for start, length, flags in get_format_runs(char_flags):
            if not flags[idx] or start >= plain_len:
                continue
            length = min(length, plain_len - start)
            if length > 0:
                setter(TextRange(start, length), True)

    note.SetFormattedText(formatted)


def parse_col_widths_pt(html_fragment, n_cols):
    """Parse <col style='width:XXpt'> tags (honoring 'span') into a list
    of per-column widths in points. Returns None if no <col> tags found."""
    col_tags = re.findall(r'<col([^>]*)>', html_fragment, re.I)
    if not col_tags:
        return None

    widths = []
    for attrs in col_tags:
        span_m = re.search(r"span\s*=\s*['\"]?(\d+)['\"]?", attrs, re.I)
        span = int(span_m.group(1)) if span_m else 1
        width_m = re.search(r"width\s*:\s*([\d.]+)\s*pt", attrs, re.I)
        width_pt = float(width_m.group(1)) if width_m else None
        widths.extend([width_pt] * span)

    known = [w for w in widths if w is not None]
    if not known:
        return None
    avg = sum(known) / len(known)
    widths = [w if w is not None else avg for w in widths]

    if len(widths) < n_cols:
        widths.extend([avg] * (n_cols - len(widths)))
    elif len(widths) > n_cols:
        widths = widths[:n_cols]
    return widths

def parse_html_table(html_fragment, css_classes):
    """Parse <tr>/<td> rows directly from the fragment into placed cells,
    plus per-row heights and per-column widths (in points) when available.

    Excel's clipboard StartFragment/EndFragment markers often sit *inside*
    the <table> tag, so we search for <tr> rows directly rather than
    requiring an enclosing <table> wrapper.

    Alignment is read from inline style first, falling back to the
    cell's CSS class (css_classes), since Excel usually stores alignment
    at the class level rather than inline.

    Returns (placed_cells, n_rows, n_cols, col_widths_pt, row_heights_pt).
    col_widths_pt / row_heights_pt are None if not found in the HTML.
    """
    row_iter = re.findall(r'<tr([^>]*)>(.*?)</tr>', html_fragment, re.S | re.I)
    if not row_iter:
        return None

    placed_cells = []
    occupied = {}
    max_cols = 0
    row_heights_pt = []
    hidden_rows = set()

    for r, (tr_attrs, row_html) in enumerate(row_iter):
        if is_hidden(tr_attrs):
            hidden_rows.add(r)
        height_m = re.search(r'height\s*:\s*([\d.]+)pt', tr_attrs, re.I)
        row_heights_pt.append(float(height_m.group(1)) if height_m else None)

        cell_matches = re.findall(
            r'<(td|th)([^>]*)>(.*?)</\1>', row_html, re.S | re.I
        )
        c = 0
        for tag, attrs, inner in cell_matches:
            while occupied.get((r, c)):
                c += 1

            colspan_m = re.search(r"colspan\s*=\s*['\"]?(\d+)['\"]?", attrs, re.I)
            rowspan_m = re.search(r"rowspan\s*=\s*['\"]?(\d+)['\"]?", attrs, re.I)
            colspan = int(colspan_m.group(1)) if colspan_m else 1
            rowspan = int(rowspan_m.group(1)) if rowspan_m else 1

            # class attribute may or may not be quoted: class=xl68 OR class="xl68"
            class_m = re.search(r'class\s*=\s*["\']?([\w\-]+(?:\s+[\w\-]+)*)["\']?', attrs, re.I)
            cell_classes = class_m.group(1).split() if class_m else []

            align_m = re.search(r'text-align\s*:\s*(\w+)', attrs, re.I)
            align = align_m.group(1).lower() if align_m else None
            if align == 'general':
                align = None

            valign_m = re.search(r'vertical-align\s*:\s*(\w+)', attrs, re.I)
            if not valign_m:
                valign_m = re.search(r"valign\s*=\s*['\"]?(\w+)['\"]?", attrs, re.I)
            valign = valign_m.group(1).lower() if valign_m else None

            wrap = parse_wrap(get_attr_value(attrs, 'style'))

            # fall back to CSS class rules (Excel usually puts alignment here)
            for cls in cell_classes:
                class_info = css_classes.get(cls)
                if not class_info:
                    continue
                if align is None and 'align' in class_info:
                    align = class_info['align']
                if valign is None and 'valign' in class_info:
                    valign = class_info['valign']
                if wrap is None and 'wrap' in class_info:
                    wrap = class_info['wrap']

            # numbers with General alignment only have the align attribute
            if align is None:
                align = (get_attr_value(attrs, 'align') or '').lower() or None

            # cell-level formatting: CSS class first, then inline style
            cell_format = {}
            for cls in cell_classes:
                cell_format.update(css_classes.get(cls, {}).get('format', {}))
            cell_format.update(parse_style_flags(get_attr_value(attrs, 'style')))
            base_flags = merge_flags(NO_FORMAT, cell_format)

            text, char_flags = parse_rich_text(inner, base_flags, css_classes)

            for dr in range(rowspan):
                for dc in range(colspan):
                    occupied[(r + dr, c + dc)] = True

            placed_cells.append({
                'row': r, 'col': c,
                'rowspan': rowspan, 'colspan': colspan,
                'text': text, 'align': align, 'valign': valign,
                'flags': char_flags, 'wrap': bool(wrap)
            })
            c += colspan
        max_cols = max(max_cols, c)

    n_rows = len(row_iter)
    n_cols = max_cols

    known_rh = [h for h in row_heights_pt if h is not None]
    if known_rh:
        avg_rh = sum(known_rh) / len(known_rh)
        row_heights_pt = [h if h is not None else avg_rh for h in row_heights_pt]
    else:
        row_heights_pt = None

    col_widths_pt = parse_col_widths_pt(html_fragment, n_cols)

    hidden_cols = set(c for c in parse_hidden_columns(html_fragment) if c < n_cols)
    placed_cells, row_heights_pt = drop_hidden(
        placed_cells, row_heights_pt, hidden_rows, 'row', 'rowspan')
    placed_cells, col_widths_pt = drop_hidden(
        placed_cells, col_widths_pt, hidden_cols, 'col', 'colspan')
    n_rows -= len(hidden_rows)
    n_cols -= len(hidden_cols)
    if not placed_cells:
        return None

    return placed_cells, n_rows, n_cols, col_widths_pt, row_heights_pt

def parse_plain_text_table():
    """Fallback: parse tab-separated plain text clipboard content.
    No merge/alignment/size information; every cell is a single 1x1 cell."""
    if not Clipboard.ContainsText():
        forms.alert(
            'Clipboard has no usable data.\n'
            'Copy a range from Excel first (Ctrl+C).',
            exitscript=True
        )
    raw_text = Clipboard.GetText()
    raw_rows = raw_text.replace('\r\n', '\n').strip('\n').split('\n')
    rows_split = [row.split('\t') for row in raw_rows]
    n_rows = len(rows_split)
    n_cols = max(len(r) for r in rows_split)

    placed_cells = []
    for r, row in enumerate(rows_split):
        for c in range(n_cols):
            text = row[c] if c < len(row) else ''
            placed_cells.append({
                'row': r, 'col': c,
                'rowspan': 1, 'colspan': 1,
                'text': text, 'align': None, 'valign': None,
                'flags': []
            })
    return placed_cells, n_rows, n_cols

html_fragment, raw_html = get_clipboard_html()
css_classes = parse_css_classes(raw_html) if raw_html else {}
parsed = parse_html_table(html_fragment, css_classes) if html_fragment else None
using_html = parsed is not None

if using_html:
    placed_cells, n_rows, n_cols, col_widths_pt, row_heights_pt = parsed
else:
    placed_cells, n_rows, n_cols = parse_plain_text_table()
    col_widths_pt = None
    row_heights_pt = None

# ---------------------------------------------------------------------------
# 2. Combined input dialog
#    - Fallback cell size (only used when Excel width/height not detected)
#    - Overall size multiplier (applies in both cases)
#    - Cell padding
#    - Line style + text note type
# ---------------------------------------------------------------------------
lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
line_style_dict = {}
for subcat in lines_cat.SubCategories:
    gstyle = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
    if gstyle:
        line_style_dict[subcat.Name] = gstyle

text_types = FilteredElementCollector(doc).OfClass(TextNoteType).ToElements()
text_type_dict = {}
for tnt in text_types:
    name_param = tnt.LookupParameter('Type Name')
    name = name_param.AsString() if name_param else tnt.Name
    text_type_dict[name] = tnt

if not line_style_dict:
    forms.alert(
        'No projection line styles are available in this document.\n'
        'Create or load a line style, then run the tool again.',
        exitscript=True
    )

if not text_type_dict:
    forms.alert(
        'No Text Note Types are available in this document.\n'
        'Create or load a Text Note Type, then run the tool again.',
        exitscript=True
    )

class TableSetupForm(Form):
    """DPI-safe setup dialog.

    The layout uses TableLayoutPanel instead of fixed y-coordinates. WinForms
    performs one DPI scaling pass for the form; no manual coordinate or font
    multiplication is used, which prevents double-scaling on 125%-250% displays.
    """

    def __init__(self):
        # Sizes below are for 100% display scaling (96 DPI). WinForms scales them
        # once, in ResumeLayout at the end of __init__. Without AutoScaleDimensions
        # it would not scale them at all.
        self.SuspendLayout()
        self.AutoScaleMode = AutoScaleMode.Dpi
        self.AutoScaleDimensions = SizeF(96, 96)
        self.Font = Font('Segoe UI', 9.0, FontStyle.Regular, GraphicsUnit.Point)

        self.Text = 'Table Setup'
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.Sizable
        self.AutoSize = False
        self.ClientSize = Size(560, 220)
        self.MinimumSize = Size(480, 200)
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.ShowInTaskbar = False
        self.Padding = Padding(12, 12, 12, 12)
        # Keep AutoSize disabled so the user can resize the form manually.
        # The content panel is docked to Fill below.

        layout = TableLayoutPanel()
        layout.AutoSize = False
        layout.AutoSizeMode = AutoSizeMode.GrowAndShrink
        layout.Dock = DockStyle.Fill
        layout.ColumnCount = 2
        layout.RowCount = 0
        layout.Padding = Padding(0, 0, 0, 0)
        layout.ColumnStyles.Add(ColumnStyle(SizeType.AutoSize))
        layout.ColumnStyles.Add(ColumnStyle(SizeType.Percent, 100.0))
        self.Controls.Add(layout)
        self.layout = layout

        # Fallback column/row size, size multiplier and cell padding are no
        # longer user-editable: they use fixed defaults (see DEFAULT_* constants
        # below) so the dialog only shows what actually needs a choice.
        line_style_combo = self._make_combo_box()
        for name in sorted(line_style_dict.keys()):
            line_style_combo.Items.Add(name)
        if line_style_combo.Items.Count > 0:
            line_style_combo.SelectedIndex = 0
        self._add_labeled_row('Line style (grid):', line_style_combo)
        self.cb_line_style = line_style_combo

        text_type_combo = self._make_combo_box()
        for name in sorted(text_type_dict.keys()):
            text_type_combo.Items.Add(name)
        if text_type_combo.Items.Count > 0:
            text_type_combo.SelectedIndex = 0
        self._add_labeled_row('Text Note Type:', text_type_combo)
        self.cb_text_type = text_type_combo

        # Buttons occupy a final row and stay aligned to the right.
        button_panel = FlowLayoutPanel()
        button_panel.AutoSize = True
        button_panel.AutoSizeMode = AutoSizeMode.GrowAndShrink
        button_panel.Dock = DockStyle.Fill
        button_panel.FlowDirection = FlowDirection.RightToLeft
        button_panel.WrapContents = False
        button_panel.Margin = Padding(0, 10, 0, 0)

        btn_cancel = WinButton(Text='Cancel')
        btn_cancel.AutoSize = True
        btn_cancel.AutoSizeMode = AutoSizeMode.GrowAndShrink
        btn_cancel.MinimumSize = Size(80, 28)
        btn_cancel.DialogResult = DialogResult.Cancel
        btn_cancel.Margin = Padding(6, 0, 0, 0)

        btn_ok = WinButton(Text='OK')
        btn_ok.AutoSize = True
        btn_ok.AutoSizeMode = AutoSizeMode.GrowAndShrink
        btn_ok.MinimumSize = Size(80, 28)
        btn_ok.DialogResult = DialogResult.OK
        btn_ok.Margin = Padding(6, 0, 0, 0)

        button_panel.Controls.Add(btn_cancel)
        button_panel.Controls.Add(btn_ok)

        row = layout.RowCount
        layout.RowCount += 1
        layout.RowStyles.Add(RowStyle(SizeType.AutoSize))
        layout.Controls.Add(button_panel, 0, row)
        layout.SetColumnSpan(button_panel, 2)

        self.AcceptButton = btn_ok
        self.CancelButton = btn_cancel
        self.ResumeLayout(False)
        self.PerformLayout()

    def _make_combo_box(self):
        control = WinComboBox()
        control.Dock = DockStyle.Fill
        control.MinimumSize = Size(320, 0)
        control.DropDownWidth = 500
        control.DropDownStyle = ComboBoxStyle.DropDownList
        control.Margin = Padding(0, 4, 0, 4)
        return control

    def _add_labeled_row(self, label_text, control):
        row = self.layout.RowCount
        self.layout.RowCount += 1
        self.layout.RowStyles.Add(RowStyle(SizeType.AutoSize))

        label = WinLabel(Text=label_text)
        label.AutoSize = True
        label.Anchor = AnchorStyles.Left
        label.Margin = Padding(0, 6, 12, 6)

        self.layout.Controls.Add(label, 0, row)
        self.layout.Controls.Add(control, 1, row)
        self._last_control = control

if old_style in line_style_dict and old_type in text_type_dict:
    # an updated table keeps its line style and Text Note Type
    chosen_line_style_name, chosen_text_type_name = old_style, old_type
else:
    setup_form = TableSetupForm()
    if setup_form.ShowDialog() != DialogResult.OK:
        script.exit()
    chosen_line_style_name = setup_form.cb_line_style.SelectedItem
    chosen_text_type_name = setup_form.cb_text_type.SelectedItem

if not chosen_line_style_name or not chosen_text_type_name:
    forms.alert('Missing input. Please select a line style and a Text Note Type.', exitscript=True)

# Fallback size / padding are fixed defaults; they only matter when a cell has
# no Excel-detected width/height to begin with.
fallback_w_inch = DEFAULT_FALLBACK_WIDTH_IN
fallback_h_inch = DEFAULT_FALLBACK_HEIGHT_IN
padding_percent = DEFAULT_PADDING_PERCENT

pad_fraction = padding_percent / 100.0
chosen_line_style = line_style_dict[chosen_line_style_name]
chosen_text_type = text_type_dict[chosen_text_type_name]

min_width_limit = TextNote.GetMinimumAllowedWidth(doc, chosen_text_type.Id)
max_width_limit = TextNote.GetMaximumAllowedWidth(doc, chosen_text_type.Id)

# font/size info of the chosen Text Note Type, needed to measure text width
font_param = chosen_text_type.get_Parameter(BuiltInParameter.TEXT_FONT)
size_param = chosen_text_type.get_Parameter(BuiltInParameter.TEXT_SIZE)
bold_param = chosen_text_type.get_Parameter(BuiltInParameter.TEXT_STYLE_BOLD)
italic_param = chosen_text_type.get_Parameter(BuiltInParameter.TEXT_STYLE_ITALIC)
width_scale_param = chosen_text_type.get_Parameter(BuiltInParameter.TEXT_WIDTH_SCALE)

font_family_name = font_param.AsString() if font_param else 'Arial'
text_size_ft = size_param.AsDouble() if size_param else inch_to_ft(3.0 / 32.0)
point_size = text_size_ft * 12.0 * 72.0  # feet -> inch -> point

# Size multiplier is no longer a manual input: it is derived from the chosen
# Text Note Type's own "Text Size" parameter, relative to a 3/32" baseline.
# e.g. a 1/4" Text Note Type gives a bigger multiplier than a 3/32" one, so the
# table grid grows automatically to match the text size actually being used.
text_size_in = text_size_ft * 12.0
size_multiplier = (
    text_size_in / BASE_TEXT_SIZE_IN if BASE_TEXT_SIZE_IN > 0 else 1.0
)

font_style = FontStyle.Regular
if bold_param and bold_param.AsInteger() == 1:
    font_style |= FontStyle.Bold
if italic_param and italic_param.AsInteger() == 1:
    font_style |= FontStyle.Italic

width_factor = width_scale_param.AsDouble() if width_scale_param else 1.0
SAFETY_MARGIN = 1.08  # small buffer so measured width isn't a tight fit

# ---------------------------------------------------------------------------
# 3. Pick insertion point (top-left corner of the table)
# ---------------------------------------------------------------------------
def pick_corner():
    """Ask for the top-left corner. Returns None when the user presses Esc.

    PickPoint needs a work plane that faces the view. Sections and elevations
    often have none, so one is set for the pick and rolled back afterwards.
    """
    prompt = 'Pick the top-left corner of the table'
    if is_plan_view():
        try:
            return uidoc.Selection.PickPoint(prompt)
        except OperationCanceledException:
            return None
        except InvalidOperationException:
            pass                    # no work plane: set one below

    group = TransactionGroup(doc, 'Pick table position')
    group.Start()
    try:
        t = Transaction(doc, 'Set work plane')
        t.Start()
        plane = Plane.CreateByNormalAndOrigin(view.ViewDirection, view.Origin)
        view.SketchPlane = SketchPlane.Create(doc, plane)
        t.Commit()
        point = uidoc.Selection.PickPoint(prompt)
    except OperationCanceledException:
        return None
    finally:
        group.RollBack()
    # detail lines must lie exactly in the plane of the view
    normal = view.ViewDirection
    return point - normal * (point - view.Origin).DotProduct(normal)


if old_table is not None:
    origin = old_corner
else:
    try:
        origin = pick_corner()
    except Exception as pick_ex:
        forms.alert('Could not pick a point in this view:\n{}'.format(pick_ex), exitscript=True)
    if origin is None:
        script.exit()


def at(x, y):
    """Model point at a distance right of (x) and above (y) the top-left corner."""
    return origin + AXIS_X * x + AXIS_Y * y

# ---------------------------------------------------------------------------
# 4. Build geometry: per-column/row sizes (from Excel if available),
#    scaled by size_multiplier and by the current view's Scale so the
#    printed result matches the requested inch sizes on paper.
# ---------------------------------------------------------------------------
overall_factor = size_multiplier * view_scale

if col_widths_pt:
    col_widths_ft = [pt_to_ft(w) * overall_factor for w in col_widths_pt]
else:
    col_widths_ft = [inch_to_ft(fallback_w_inch) * overall_factor] * n_cols

if row_heights_pt:
    row_heights_ft = [pt_to_ft(h) * overall_factor for h in row_heights_pt]
else:
    row_heights_ft = [inch_to_ft(fallback_h_inch) * overall_factor] * n_rows

# add vertical breathing room so text doesn't touch top/bottom grid lines
row_heights_ft = [h * (1.0 + pad_fraction) for h in row_heights_ft]

col_x = [0.0]
for w in col_widths_ft:
    col_x.append(col_x[-1] + w)

row_y = [0.0]
for h in row_heights_ft:
    row_y.append(row_y[-1] - h)  # going downward

# owner matrix: which master cell (row, col) each grid unit belongs to
owner = [[None] * n_cols for _ in range(n_rows)]
for cell in placed_cells:
    for dr in range(cell['rowspan']):
        for dc in range(cell['colspan']):
            owner[cell['row'] + dr][cell['col'] + dc] = (cell['row'], cell['col'])

align_map = {
    'left': HorizontalTextAlignment.Left,
    'center': HorizontalTextAlignment.Center,
    'right': HorizontalTextAlignment.Right,
}
valign_map = {
    'top': VerticalTextAlignment.Top,
    'middle': VerticalTextAlignment.Middle,
    'bottom': VerticalTextAlignment.Bottom,
}

format_errors = []
notices = []


def remove_table(group):
    """Delete a table and return its group name, or None when copies still use it."""
    group_type = group.GroupType
    name = element_name(group_type)
    if group_type.Groups.Size > 1:
        doc.Delete(group.Id)
        return None
    doc.Delete(group_type.Id)       # deletes the group with it
    return name


def new_group_name():
    used = set(element_name(gt) for gt in FilteredElementCollector(doc).OfClass(GroupType))
    number = 1
    while GROUP_PREFIX + str(number) in used:
        number += 1
    return GROUP_PREFIX + str(number)


def group_table(name):
    """Put the new table in a detail group. The table stays usable when this fails."""
    st = SubTransaction(doc)
    st.Start()
    try:
        doc.Regenerate()
        group = doc.Create.NewGroup(created_ids)
        group.GroupType.Name = name or new_group_name()
        st.Commit()
    except Exception as group_ex:
        st.RollBack()
        notices.append('The table could not be grouped, so it cannot be updated later:\n{}'.format(
            group_ex))


created_ids = List[ElementId]()
t = Transaction(doc, 'Update Table from Clipboard' if old_table is not None
                else 'Create Table from Clipboard')
t.Start()

try:
    group_name = None
    if old_table is not None:
        group_name = remove_table(old_table)
        if group_name is None:
            notices.append('Copies of this table exist. Only the selected one was updated.')

    # horizontal grid lines - merge consecutive drawable segments into
    # a single continuous Detail Line instead of one line per unit cell
    for i in range(n_rows + 1):
        j = 0
        while j < n_cols:
            if i == 0 or i == n_rows:
                draw = True
            else:
                draw = owner[i - 1][j] != owner[i][j]

            if not draw:
                j += 1
                continue

            run_start = j
            while j < n_cols:
                if i == 0 or i == n_rows:
                    still_draw = True
                else:
                    still_draw = owner[i - 1][j] != owner[i][j]
                if not still_draw:
                    break
                j += 1
            run_end = j  # exclusive

            line = Line.CreateBound(
                at(col_x[run_start], row_y[i]),
                at(col_x[run_end], row_y[i])
            )
            dl = doc.Create.NewDetailCurve(view, line)
            dl.LineStyle = chosen_line_style
            created_ids.Add(dl.Id)

    # vertical grid lines - merge consecutive drawable segments into
    # a single continuous Detail Line instead of one line per unit cell
    for j in range(n_cols + 1):
        i = 0
        while i < n_rows:
            if j == 0 or j == n_cols:
                draw = True
            else:
                draw = owner[i][j - 1] != owner[i][j]

            if not draw:
                i += 1
                continue

            run_start = i
            while i < n_rows:
                if j == 0 or j == n_cols:
                    still_draw = True
                else:
                    still_draw = owner[i][j - 1] != owner[i][j]
                if not still_draw:
                    break
                i += 1
            run_end = i  # exclusive

            line = Line.CreateBound(
                at(col_x[j], row_y[run_start]),
                at(col_x[j], row_y[run_end])
            )
            dl = doc.Create.NewDetailCurve(view, line)
            dl.LineStyle = chosen_line_style
            created_ids.Add(dl.Id)

    # text notes, respecting merged bounding box + alignment + padding
    for cell in placed_cells:
        content = cell['text']
        if content.strip() == '':
            continue

        r, c = cell['row'], cell['col']
        rs, cs = cell['rowspan'], cell['colspan']
        x0 = col_x[c]
        x1 = col_x[c + cs]
        y0, y1 = row_y[r], row_y[r + rs]  # y0 = top edge, y1 = bottom edge

        cell_width_ft = x1 - x0
        cell_height_ft = y0 - y1
        h_pad = cell_width_ft * pad_fraction
        v_pad = cell_height_ft * pad_fraction

        h_align = align_map.get(cell['align'], HorizontalTextAlignment.Left)
        if h_align == HorizontalTextAlignment.Left:
            anchor_x = x0 + h_pad / 2.0
        elif h_align == HorizontalTextAlignment.Right:
            anchor_x = x1 - h_pad / 2.0
        else:
            anchor_x = (x0 + x1) / 2.0

        v_align = valign_map.get(cell['valign'], VerticalTextAlignment.Middle)
        if v_align == VerticalTextAlignment.Top:
            anchor_y = y0 - v_pad / 2.0
        elif v_align == VerticalTextAlignment.Bottom:
            anchor_y = y1 + v_pad / 2.0
        else:
            anchor_y = (y0 + y1) / 2.0

        text_options = TextNoteOptions(chosen_text_type.Id)
        text_options.HorizontalAlignment = h_align
        text_options.VerticalAlignment = v_align

        # IMPORTANT: TextNote.Width is an annotation-scale property - Revit
        # automatically multiplies it by view.Scale internally (same
        # mechanism as TextNoteType's Text Size) to compute the actual
        # rendered box size. Since cell_width_ft already includes view_scale
        # (needed to match the Detail Line grid), we must divide it back
        # out here so Revit's own internal multiplication lands on the
        # correct true (paper-space) width instead of double-scaling it.
        desired_width_cell = max((cell_width_ft - h_pad) / view_scale, 0.001)

        # measure how wide this text actually renders on ONE line, at the
        # Text Note Type's real font/size; if that's wider than the cell,
        # use it instead so the note stays single-line (overflowing past
        # the cell, like Excel) rather than word-wrapping into 2+ lines
        cell_flags = cell.get('flags') or []
        cell_font_style = font_style
        if any(flags[0] for flags in cell_flags):
            cell_font_style |= FontStyle.Bold
        if any(flags[1] for flags in cell_flags):
            cell_font_style |= FontStyle.Italic

        measured_width_ft = measure_text_width_ft(
            content, font_family_name, point_size, cell_font_style, width_factor
        ) * SAFETY_MARGIN

        if cell.get('wrap'):
            desired_width = desired_width_cell
        else:
            desired_width = max(desired_width_cell, measured_width_ft)

        safe_width = desired_width
        if safe_width < min_width_limit:
            safe_width = min_width_limit
        elif safe_width > max_width_limit:
            safe_width = max_width_limit

        note = TextNote.Create(
            doc, view.Id, at(anchor_x, anchor_y),
            safe_width, content, text_options
        )
        created_ids.Add(note.Id)

        # formatting errors must never remove or roll back the text itself
        try:
            apply_text_formatting(note, content, cell_flags)
        except Exception as format_ex:
            format_errors.append('Cell ({}, {}): {}'.format(r + 1, c + 1, format_ex))

    group_table(group_name)
    t.Commit()

    if format_errors:
        notices.append(
            'Bold/Italic/Underline could not be applied to {} cell(s).\n'
            'First error: {}'.format(len(format_errors), format_errors[0])
        )
    if notices:
        forms.alert('The table is in the view, but:\n\n' + '\n\n'.join(notices))

except Exception as ex:
    t.RollBack()
    forms.alert('Table creation failed:\n{}'.format(ex))
