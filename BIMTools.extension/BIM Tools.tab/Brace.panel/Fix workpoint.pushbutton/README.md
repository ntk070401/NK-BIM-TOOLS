Check vertical braces against their work points and snap the ends back,
while keeping join allowed at both brace ends.

Usage:
- Select braces, or select nothing to use all vertical braces in the active view.
- **Check only** reports and selects the braces that are off. Run this first.
- **Fix workpoints** moves the brace ends. A single Undo reverts it.

Notes:
- A summary shows how many braces were moved. Pinned braces and ends that were
  left unchanged are listed with the reason.
- Revit warnings raised while fixing are suppressed.
- Search radius and other settings are at the top of `script.py`.
