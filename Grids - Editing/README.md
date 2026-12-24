Copy grid and level 2D extents, bubble visibility and elbows from the
active view to many other views.

Usage:
- Open the source view and adjust the grids or levels as desired.
- Select them, then run the tool.
- Choose the target views, then choose what to copy.

Notes:
- Works in plan, elevation and section views. Target views must be the same
  kind of view as the source, parallel to it and at the same scale. The number
  of views left out by their scale is shown above the table.
- Dependent views are supported. Revit may share extents between a primary
  view and its dependents; the tool warns when a primary view also changed.
