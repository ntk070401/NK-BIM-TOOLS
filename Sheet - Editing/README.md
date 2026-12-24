Filter sheets by a parameter, then edit Sheet Number and Sheet Name in bulk.

Usage:
- Enter a parameter name to filter by, or leave it empty to use all sheets.
- If a parameter was entered, select one or more of its values.
- Edit Sheet Number / Sheet Name in the table, then click **Apply**:
  - Paste from Excel: copy one or two columns, select the first cell here and
    press Ctrl+V. Rows are filled in the order shown, so sort Excel the same way.
    A single value fills every selected cell.
  - Find and replace: use the bar above the table.

Notes:
- Changed cells are yellow. Nothing changes in Revit before **Apply**.
- Empty values and duplicate numbers are rejected, including numbers used by
  sheets that the filter leaves out of the table.
- Sheet numbers can be swapped between sheets in one run.
- If an error occurs, all changes are rolled back.
