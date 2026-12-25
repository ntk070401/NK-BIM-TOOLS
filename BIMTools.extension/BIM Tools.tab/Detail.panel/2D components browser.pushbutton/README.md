Browse the Detail Item families and Filled Region types in the project by
thumbnail, then place or sketch the selected type.

Usage:
- Open a 2D view in a project, then run the tool.
- **Detail Items**: select a family and a type, then click **Place**. Press Esc
  to finish placing and return to the browser.
- **Filled Regions**: select a type, then click **Draw Filled Region** to start
  Revit's own sketch command with that type.

Notes:
- Search matches family names and type names.
- The first run in a project makes all thumbnails before the window opens. Later
  runs use the saved images. **Cancel** opens the window right away, and thumbnails
  are then made for the cards on the screen.
- Thumbnails are rendered in a temporary project that is never saved. If that
  fails, the family is opened in the background, which is slower.
- A changed family gets a new thumbnail after the project is saved. Click
  **Rebuild Thumbnails** to update it sooner, or to retry items without preview.
- Hover the status line to see which items have no preview and how long loading took.
- If Revit cannot start the sketch for a type directly, a tiny temporary region
  marked `__2DFB_TEMP__` in Comments is added to the active view and removed after
  the sketch. This adds two Undo steps.
- Favorites and thumbnails are stored in `%APPDATA%\DetailFamilyBrowser`, with
  separate thumbnails for each project.
