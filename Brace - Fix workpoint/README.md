Check vertical braces against their work points and snap the ends back,
while keeping join allowed at both brace ends.

Usage:
- Select braces, or select nothing to use all vertical braces in the active view.
- **Check only** reports and selects the braces that are off. Run this first.
- **Fix workpoints** moves the brace ends. A single Undo reverts it.

Notes:
- Pinned braces and ends with no beam or column nearby are reported, not moved.
- Revit warnings raised while fixing are suppressed.
- Search radius and other settings are at the top of `script.py`.
