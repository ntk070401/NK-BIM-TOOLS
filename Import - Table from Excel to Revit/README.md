Create a table (detail lines + text notes) in the active view from cells
copied from Excel.

Usage:
- Select a range in Excel and press Ctrl+C.
- Run the tool, then choose a line style and a Text Note Type.
- Pick the top-left corner of the table.
- To update a table, copy the range again, select the table in Revit and run the
  tool. It keeps its position, line style and Text Note Type.

Notes:
- Keeps merged cells, text alignment, Wrap Text, column widths, row heights and
  bold / italic / underline. Hidden rows and columns are left out.
- The table is a detail group named `Excel Table 1`, `Excel Table 2`, ... Changes
  made by hand inside the group are lost when the table is updated.
- The table is sized for the current view scale and the text size of the
  chosen Text Note Type. If the view scale changes later, update the table.
- If Excel formatting is not available on the clipboard, a plain table with
  uniform cells is created instead.
