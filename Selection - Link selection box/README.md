Create/refresh a dedicated 3D view with a Section Box around elements
picked from a linked model. Works from any view type (plan, section,
elevation, 3D) and automatically opens the 3D view when done.

Usage:
- Ctrl+Click one or more elements inside a linked model, then run the tool.
- If nothing is pre-selected, the tool will prompt you to pick elements.

Notes:
- The section box is set in your own default 3D view: `{3D - username}`, or
  `{3D}` in a model that is not workshared. Without it, a view named
  `3D - username` is created.
- Elements that could not be used are listed at the end.
