import clr

clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Application, Form, DataGridView, DataGridViewTextBoxColumn,
    DataGridViewCellStyle, DataGridViewContentAlignment, DataGridViewTriState,
    DataGridViewColumnHeadersHeightSizeMode, DataGridViewSelectionMode,
    DataGridViewAutoSizeRowsMode, Button, Label, FlowLayoutPanel, FlowDirection,
    AutoSizeMode, Padding, DockStyle, DataGridViewAutoSizeColumnsMode,
    MessageBox, MessageBoxButtons, MessageBoxIcon, DialogResult,
    FormStartPosition, FlatStyle, BorderStyle, AutoScaleMode, Screen,
    CheckBox, Clipboard, ComboBox, ComboBoxStyle, DataGridViewClipboardCopyMode,
    Keys, TextBox, AnchorStyles
)
from System.Drawing import (
    Size, SizeF, Point, Font, FontStyle, Color, ContentAlignment
)

import re
from pyrevit import revit, DB, forms, script

doc = revit.doc
output = script.get_output()

DEFAULT_PARAM_NAME = ""

PARAM_NAME = forms.ask_for_string(
    default=DEFAULT_PARAM_NAME,
    prompt="Enter the parameter name to filter Sheets by (leave empty for ALL sheets):",
    title="Filter Parameter"
)

# ask_for_string returns None only when the user cancels the dialog.
# An empty string means the user deliberately cleared the field -> no filter.
if PARAM_NAME is None:
    script.exit()

PARAM_NAME = PARAM_NAME.strip()
USE_ALL_SHEETS = (PARAM_NAME == "")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_param_string(element, param_name):
    """Return the string value of a parameter, or '' if not found/empty."""
    p = element.LookupParameter(param_name)
    if p is None or not p.HasValue:
        return ""
    # AsString works for TEXT parameters; fall back to AsValueString for others
    val = p.AsString()
    if val is None:
        val = p.AsValueString()
    return val or ""


def id_key(element_id):
    """Return a plain int for an ElementId on any Revit version.

    ElementId.Value exists from Revit 2024; IntegerValue was removed in 2026.
    """
    try:
        return int(element_id.Value)
    except AttributeError:
        return int(element_id.IntegerValue)


def natural_sort_key(text):
    """Split text into digit/non-digit chunks so numbers sort numerically
    (e.g. 'DM-9.00' comes before 'DM-10.00' instead of after, as plain
    string comparison would give)."""
    return [
        int(chunk) if chunk.isdigit() else chunk.lower()
        for chunk in re.split(r"(\d+)", text)
    ]


def find_hidden_conflicts(rows, hidden_sheets):
    """Return (number, sheet name) for every number in the table that is
    already used by a sheet that is not shown in the table."""
    hidden_names = {s.SheetNumber: s.Name for s in hidden_sheets}
    return [
        (number, hidden_names[number])
        for _, number, _ in rows if number in hidden_names
    ]


def parse_clipboard_table(text):
    """Split text copied from Excel into rows of cell texts.

    Excel puts a cell in double quotes when it contains a line break, a tab or
    a quote. Line breaks inside a cell become spaces: sheets cannot hold them.
    """
    rows, row, cell = [], [], ""
    quoted = False
    i = 0
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    while i < len(text):
        ch = text[i]
        if quoted:
            if ch == '"' and text[i + 1:i + 2] == '"':
                cell += '"'
                i += 1
            elif ch == '"':
                quoted = False
            else:
                cell += ch
        elif ch == '"' and not cell and closes_quote(text, i):
            quoted = True
        elif ch in "\t\n":
            row.append(cell)
            cell = ""
            if ch == "\n":
                rows.append(row)
                row = []
        else:
            cell += ch
        i += 1
    if cell or row:
        rows.append(row + [cell])
    return [[" ".join(c.split()) for c in r] for r in rows]


def closes_quote(text, start):
    """True when the quote at start opens a quoted cell, not a text such as "A" type."""
    end = re.compile(r'"(?:[^"]|"")*"(?=[\t\n]|$)').match(text, start)
    return end is not None


def replace_text(text, find, replacement, match_case):
    """Replace every occurrence of find. The search text is not a pattern."""
    flags = 0 if match_case else re.IGNORECASE
    return re.compile(re.escape(find), flags).sub(lambda m: replacement, text)


def collect_sheets():
    return list(
        DB.FilteredElementCollector(doc)
        .OfClass(DB.ViewSheet)
        .WhereElementIsNotElementType()
        .ToElements()
    )


# ---------------------------------------------------------------------------
# Step 1: collect sheets, optionally filter by parameter value(s)
# ---------------------------------------------------------------------------
all_sheets = collect_sheets()

if not all_sheets:
    forms.alert("No sheets were found in this model.", exitscript=True)

if USE_ALL_SHEETS:
    # No parameter name given -> use every sheet in the model, no value filter.
    filtered_sheets = all_sheets
    selected_values = None
    filter_desc = "All sheets (no filter)"
else:
    param_values = sorted(
        set(get_param_string(s, PARAM_NAME) for s in all_sheets if get_param_string(s, PARAM_NAME))
    )

    if not param_values:
        forms.alert(
            "No sheet was found with a value for parameter '{}'.".format(PARAM_NAME),
            exitscript=True
        )

    selected_values = forms.SelectFromList.show(
        param_values,
        title="Select one or more {} values to filter sheets".format(PARAM_NAME),
        button_name="Select",
        multiselect=True
    )

    if not selected_values:
        script.exit()

    filtered_sheets = [
        s for s in all_sheets if get_param_string(s, PARAM_NAME) in selected_values
    ]

    if not filtered_sheets:
        forms.alert("No sheet matches the selected value(s).", exitscript=True)

    filter_desc = "{} = {}".format(PARAM_NAME, ", ".join(selected_values))

# sort by Sheet Number (natural sort: numeric-aware, not plain string sort)
filtered_sheets.sort(key=lambda s: natural_sort_key(s.SheetNumber))

# sheets left out by the filter: their numbers are still taken in the model
shown_ids = set(id_key(s.Id) for s in filtered_sheets)
hidden_sheets = [s for s in all_sheets if id_key(s.Id) not in shown_ids]


# ---------------------------------------------------------------------------
# Step 2: build the editable grid (WinForms)
# ---------------------------------------------------------------------------
class SheetEditForm(Form):

    # Color palette
    COLOR_HEADER_BG = Color.FromArgb(45, 62, 80)      # dark slate blue
    COLOR_HEADER_FG = Color.White
    COLOR_ALT_ROW = Color.FromArgb(245, 247, 250)     # light gray-blue
    COLOR_SELECTION = Color.FromArgb(52, 152, 219)    # bright blue
    COLOR_APPLY_BTN = Color.FromArgb(39, 174, 96)     # green
    COLOR_CANCEL_BTN = Color.FromArgb(149, 165, 166)  # gray
    COLOR_TITLE_BG = Color.FromArgb(45, 62, 80)
    COLOR_CHANGED = Color.FromArgb(255, 243, 205)     # light yellow

    EDIT_COLUMNS = ("SheetNumber", "SheetName")
    REPLACE_IN = ("Sheet Name", "Sheet Number", "Both")

    def __init__(self, sheets, hidden_sheets):
        Form.__init__(self)
        self.sheets = sheets
        self.hidden_sheets = hidden_sheets
        self.result_rows = None  # filled on Apply

        # Sizes below are for 100% display scaling (96 DPI). WinForms scales
        # them once, in ResumeLayout at the end of __init__. Without
        # AutoScaleDimensions it would not scale them at all.
        self.SuspendLayout()
        self.AutoScaleMode = AutoScaleMode.Dpi
        self.AutoScaleDimensions = SizeF(96, 96)

        self.Text = "Edit Sheets"
        self.ClientSize = Size(1040, 700)
        self.MinimumSize = Size(480, 300)
        self.StartPosition = FormStartPosition.CenterScreen
        self.Font = Font("Segoe UI", 9)
        self.BackColor = Color.White

        # Docked last-added first: title, info line, then find and replace.
        self.Controls.Add(self.make_find_bar())

        # ---- Title bar (colored header strip with context info) ----
        title_panel = Label()
        title_panel.Dock = DockStyle.Top
        title_panel.Height = 36
        title_panel.BackColor = self.COLOR_TITLE_BG
        title_panel.ForeColor = Color.White
        title_panel.Font = Font("Segoe UI", 12, FontStyle.Bold)
        title_panel.Text = "  Edit Sheets"
        title_panel.TextAlign = ContentAlignment.MiddleLeft

        subtitle = Label()
        subtitle.Dock = DockStyle.Top
        subtitle.Height = 24
        subtitle.BackColor = Color.FromArgb(236, 240, 241)
        subtitle.ForeColor = Color.FromArgb(80, 80, 80)
        subtitle.Font = Font("Segoe UI", 9, FontStyle.Italic)
        subtitle.Text = "  {}   |   {} sheet(s) found".format(
            filter_desc, len(sheets)
        )
        subtitle.TextAlign = ContentAlignment.MiddleLeft
        self.Controls.Add(subtitle)
        self.Controls.Add(title_panel)

        # ---- Grid ----
        self.grid = DataGridView()
        self.grid.Dock = DockStyle.Fill
        self.grid.AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.Fill
        self.grid.AllowUserToAddRows = False
        self.grid.AllowUserToDeleteRows = False
        self.grid.AllowUserToResizeRows = False
        self.grid.RowHeadersVisible = False
        self.grid.BorderStyle = getattr(BorderStyle, "None")
        self.grid.BackgroundColor = Color.White
        self.grid.GridColor = Color.FromArgb(224, 224, 224)
        self.grid.SelectionMode = DataGridViewSelectionMode.CellSelect
        self.grid.MultiSelect = True
        self.grid.ClipboardCopyMode = DataGridViewClipboardCopyMode.EnableWithoutHeaderText
        # row and header heights follow the font, so they fit at any scaling
        self.grid.AutoSizeRowsMode = DataGridViewAutoSizeRowsMode.AllCells
        self.grid.ColumnHeadersHeightSizeMode = DataGridViewColumnHeadersHeightSizeMode.AutoSize
        self.grid.EnableHeadersVisualStyles = False

        header_style = DataGridViewCellStyle()
        header_style.BackColor = self.COLOR_HEADER_BG
        header_style.ForeColor = self.COLOR_HEADER_FG
        header_style.Font = Font("Segoe UI", 10, FontStyle.Bold)
        header_style.Alignment = DataGridViewContentAlignment.MiddleLeft
        header_style.WrapMode = getattr(DataGridViewTriState, "False")
        header_style.Padding = Padding(6, 4, 0, 4)
        self.grid.ColumnHeadersDefaultCellStyle = header_style

        default_style = DataGridViewCellStyle()
        default_style.Font = Font("Segoe UI", 10)
        default_style.SelectionBackColor = self.COLOR_SELECTION
        default_style.SelectionForeColor = Color.White
        default_style.WrapMode = getattr(DataGridViewTriState, "False")
        default_style.Padding = Padding(4, 3, 4, 3)
        self.grid.DefaultCellStyle = default_style

        self.grid.AlternatingRowsDefaultCellStyle.BackColor = self.COLOR_ALT_ROW

        col_id = DataGridViewTextBoxColumn()
        col_id.HeaderText = "ElementId"
        col_id.Name = "ElementId"
        col_id.ReadOnly = True
        col_id.Visible = False  # hidden helper column

        col_number = DataGridViewTextBoxColumn()
        col_number.HeaderText = "Sheet Number"
        col_number.Name = "SheetNumber"
        col_number.FillWeight = 30

        col_name = DataGridViewTextBoxColumn()
        col_name.HeaderText = "Sheet Name"
        col_name.Name = "SheetName"
        col_name.FillWeight = 70

        self.grid.Columns.Add(col_id)
        self.grid.Columns.Add(col_number)
        self.grid.Columns.Add(col_name)

        for sh in sheets:
            self.grid.Rows.Add(id_key(sh.Id), sh.SheetNumber, sh.Name)
        self.originals = dict(
            (id_key(sh.Id), (sh.SheetNumber, sh.Name)) for sh in sheets)
        self.grid.CellValueChanged += self.on_cell_changed
        self.grid.KeyDown += self.on_grid_key

        self.Controls.Add(self.grid)
        self.grid.BringToFront()

        # ---- Bottom button bar ----
        # Filled from the right: Cancel first, then Apply to its left.
        button_panel = FlowLayoutPanel()
        button_panel.Dock = DockStyle.Bottom
        button_panel.FlowDirection = FlowDirection.RightToLeft
        button_panel.WrapContents = False
        button_panel.AutoSize = True
        button_panel.AutoSizeMode = AutoSizeMode.GrowAndShrink
        button_panel.Padding = Padding(8, 8, 8, 8)
        button_panel.BackColor = Color.FromArgb(250, 250, 250)
        self.Controls.Add(button_panel)

        btn_cancel = Button()
        btn_cancel.Text = "Cancel"
        btn_cancel.AutoSize = True
        btn_cancel.MinimumSize = Size(90, 28)
        btn_cancel.Margin = Padding(8, 0, 0, 0)
        btn_cancel.TabIndex = 1
        btn_cancel.FlatStyle = FlatStyle.Flat
        btn_cancel.FlatAppearance.BorderColor = self.COLOR_CANCEL_BTN
        btn_cancel.ForeColor = Color.FromArgb(80, 80, 80)
        btn_cancel.BackColor = Color.White
        btn_cancel.Font = Font("Segoe UI", 9)
        btn_cancel.Click += self.on_cancel

        btn_apply = Button()
        btn_apply.Text = "Apply"
        btn_apply.AutoSize = True
        btn_apply.MinimumSize = Size(90, 28)
        btn_apply.Margin = Padding(0, 0, 0, 0)
        btn_apply.TabIndex = 0
        btn_apply.FlatStyle = FlatStyle.Flat
        btn_apply.FlatAppearance.BorderSize = 0
        btn_apply.ForeColor = Color.White
        btn_apply.BackColor = self.COLOR_APPLY_BTN
        btn_apply.Font = Font("Segoe UI", 9, FontStyle.Bold)
        btn_apply.Click += self.on_apply

        button_panel.Controls.Add(btn_cancel)
        button_panel.Controls.Add(btn_apply)

        self.status = Label()
        self.status.AutoSize = True
        self.status.Anchor = AnchorStyles.Left
        self.status.ForeColor = Color.FromArgb(80, 80, 80)
        self.status.Margin = Padding(0, 0, 16, 0)
        self.status.Text = "Tip: copy cells in Excel, select the first cell here and press Ctrl+V."
        button_panel.Controls.Add(self.status)

        self.Load += self.on_load
        self.ResumeLayout(False)
        self.PerformLayout()

    # ---- Find and replace, paste from Excel ----
    def make_find_bar(self):
        bar = FlowLayoutPanel()
        bar.Dock = DockStyle.Top
        bar.AutoSize = True
        bar.AutoSizeMode = AutoSizeMode.GrowAndShrink
        bar.Padding = Padding(8, 6, 8, 6)

        self.find_box = TextBox()
        self.replace_box = TextBox()
        self.replace_in = ComboBox()
        self.replace_in.DropDownStyle = ComboBoxStyle.DropDownList
        for name in self.REPLACE_IN:
            self.replace_in.Items.Add(name)
        self.replace_in.SelectedIndex = 0
        self.match_case = CheckBox()
        self.match_case.Text = "Match case"
        self.selected_only = CheckBox()
        self.selected_only.Text = "Selected cells only"
        btn_replace = Button()
        btn_replace.Text = "Replace All"
        btn_replace.Click += self.on_replace

        for text, control, width in (
                ("Find", self.find_box, 170), ("Replace with", self.replace_box, 170),
                ("In", self.replace_in, 120), (None, self.match_case, 0),
                (None, self.selected_only, 0), (None, btn_replace, 0)):
            target = bar
            if text:
                # keep the label and its box together when the bar wraps
                target = FlowLayoutPanel()
                target.AutoSize = True
                target.AutoSizeMode = AutoSizeMode.GrowAndShrink
                target.WrapContents = False
                target.Margin = Padding(0)
                bar.Controls.Add(target)
                label = Label()
                label.Text = text
                label.AutoSize = True
                label.Anchor = AnchorStyles.Left
                label.Margin = Padding(0, 0, 4, 0)
                target.Controls.Add(label)
            if width:
                control.Width = width
            else:
                control.AutoSize = True
            control.Anchor = AnchorStyles.Left
            control.Margin = Padding(0, 3, 12, 3)
            target.Controls.Add(control)
        return bar

    def on_cell_changed(self, sender, args):
        """Mark cells that differ from the model."""
        if args.RowIndex < 0:
            return
        row = self.grid.Rows[args.RowIndex]
        old = self.originals[int(row.Cells["ElementId"].Value)]
        for name, old_value in zip(self.EDIT_COLUMNS, old):
            cell = row.Cells[name]
            changed = (cell.Value or "") != old_value
            cell.Style.BackColor = self.COLOR_CHANGED if changed else Color.Empty

    def on_grid_key(self, sender, args):
        if args.Control and args.KeyCode == Keys.V:
            args.Handled = True
            self.paste(Clipboard.GetText() if Clipboard.ContainsText() else "")

    def paste(self, text):
        """Paste cells copied from Excel. One value fills every selected cell."""
        table = parse_clipboard_table(text)
        cells = [c for c in self.grid.SelectedCells if not c.ReadOnly]
        if not table or not cells:
            self.status.Text = "Nothing to paste. Copy cells in Excel and select a cell here."
            return
        if len(table) == 1 and len(table[0]) == 1:
            for cell in cells:
                cell.Value = table[0][0]
            self.status.Text = "Pasted into {} cell(s).".format(len(cells))
            return

        top = min(c.RowIndex for c in cells)
        left = self.EDIT_COLUMNS.index(
            self.grid.Columns[min(c.ColumnIndex for c in cells)].Name)
        names = self.EDIT_COLUMNS[left:]
        rows = table[:self.grid.Rows.Count - top]
        for offset, values in enumerate(rows):
            for name, value in zip(names, values):
                self.grid.Rows[top + offset].Cells[name].Value = value
        self.status.Text = "Pasted {} row(s).".format(len(rows))
        if len(table) > len(rows):
            self.status.Text += " {} row(s) did not fit.".format(len(table) - len(rows))
        if max(len(r) for r in table) > len(names):
            self.status.Text += " Extra columns were ignored."

    def on_replace(self, sender, args):
        find = self.find_box.Text
        if not find:
            self.status.Text = "Type the text to find first."
            return
        self.grid.EndEdit()
        names = {"Sheet Name": ("SheetName",), "Sheet Number": ("SheetNumber",)}.get(
            self.replace_in.SelectedItem, self.EDIT_COLUMNS)
        if self.selected_only.Checked:
            cells = [c for c in self.grid.SelectedCells if c.OwningColumn.Name in names]
        else:
            cells = [row.Cells[name] for row in self.grid.Rows for name in names]
        count = 0
        for cell in cells:
            old = cell.Value or ""
            new = replace_text(old, find, self.replace_box.Text, self.match_case.Checked)
            if new != old:
                cell.Value = new
                count += 1
        self.status.Text = "Replaced in {} cell(s).".format(count)

    def on_load(self, sender, args):
        """Shrink the scaled window if it does not fit the current screen."""
        area = Screen.FromControl(self).WorkingArea
        self.MinimumSize = Size(
            min(self.MinimumSize.Width, area.Width),
            min(self.MinimumSize.Height, area.Height)
        )
        self.Size = Size(
            min(self.Width, area.Width), min(self.Height, area.Height)
        )
        self.Location = Point(
            area.Left + (area.Width - self.Width) // 2,
            area.Top + (area.Height - self.Height) // 2
        )

    def on_apply(self, sender, args):
        rows = []
        for row in self.grid.Rows:
            if row.IsNewRow:
                continue
            eid = int(row.Cells["ElementId"].Value)
            number = (row.Cells["SheetNumber"].Value or "").strip()
            name = (row.Cells["SheetName"].Value or "").strip()
            if not number or not name:
                MessageBox.Show(
                    "Sheet Number and Sheet Name cannot be empty.",
                    "Validation Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                )
                return
            rows.append((eid, number, name))

        # check duplicate sheet numbers within the edited set itself
        numbers = [r[1] for r in rows]
        if len(numbers) != len(set(numbers)):
            MessageBox.Show(
                "Some Sheet Numbers are duplicated in the table. Please review and try again.",
                "Validation Error",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning
            )
            return

        # check against sheets that the filter left out of the table
        conflicts = find_hidden_conflicts(rows, self.hidden_sheets)
        if conflicts:
            lines = ["{}  ({})".format(num, name) for num, name in conflicts[:10]]
            if len(conflicts) > 10:
                lines.append("... and {} more".format(len(conflicts) - 10))
            MessageBox.Show(
                "These Sheet Numbers are already used by sheets that are not "
                "shown in the table:\n\n{}\n\nPlease use other numbers.".format(
                    "\n".join(lines)
                ),
                "Validation Error",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning
            )
            return

        self.result_rows = rows
        self.DialogResult = DialogResult.OK
        self.Close()

    def on_cancel(self, sender, args):
        self.DialogResult = DialogResult.Cancel
        self.Close()


edit_form = SheetEditForm(filtered_sheets, hidden_sheets)
dialog_result = edit_form.ShowDialog()

if dialog_result != DialogResult.OK or edit_form.result_rows is None:
    script.exit()

edited_rows = edit_form.result_rows


# ---------------------------------------------------------------------------
# Step 3: apply changes inside a Transaction
# ---------------------------------------------------------------------------
# Build lookup: ElementId -> ViewSheet, and original values
sheet_by_id = {id_key(s.Id): s for s in filtered_sheets}

changes = []  # (sheet, new_number, new_name, old_number)
for eid, new_number, new_name in edited_rows:
    sheet = sheet_by_id.get(eid)
    if sheet is None:
        continue
    old_number = sheet.SheetNumber
    old_name = sheet.Name
    if new_number != old_number or new_name != old_name:
        changes.append((sheet, new_number, new_name, old_number, old_name))

if not changes:
    forms.alert("No changes to apply.", exitscript=True)

t = DB.Transaction(doc, "Edit Sheets")
t.Start()

try:
    # Pass 1: any sheet whose SheetNumber is changing gets a temporary unique
    # number first, to avoid "duplicate sheet number" errors when numbers
    # are being swapped/rotated between sheets.
    temp_map = {}
    for sheet, new_number, new_name, old_number, old_name in changes:
        if new_number != old_number:
            temp_number = "TMP_{}".format(id_key(sheet.Id))
            sheet.SheetNumber = temp_number
            temp_map[id_key(sheet.Id)] = temp_number

    # Pass 2: set final Sheet Number and Sheet Name
    for sheet, new_number, new_name, old_number, old_name in changes:
        if new_name != old_name:
            sheet.Name = new_name
        if new_number != old_number:
            sheet.SheetNumber = new_number

    t.Commit()
except Exception as ex:
    t.RollBack()
    forms.alert("An error occurred, changes were rolled back:\n{}".format(ex), exitscript=True)

output.print_md("### Updated {} sheet(s):".format(len(changes)))
for sheet, new_number, new_name, old_number, old_name in changes:
    output.print_md("- `{}` -> `{}`  |  `{}` -> `{}`".format(
        old_number, new_number, old_name, new_name
    ))