Browse the Detail Item families and Filled Region types in the project by
thumbnail, then place or sketch the selected type.

Usage:
- Open a 2D view in a project, then run the tool.
- **Detail Items**: select a family and a type, then click **Place**. Press Esc
  to finish placing and return to the browser.
- **Filled Regions**: select a type, then click **Draw Filled Region** to start
  Revit's own sketch command with that type.

Notes:
- The first run opens each family in the background to build its thumbnail, so
  it can take a while. Later runs use the saved thumbnails.
- Click **Rebuild Thumbnails** after editing a family.
- If Revit cannot start the sketch for a type directly, a tiny temporary region
  marked `__2DFB_TEMP__` in Comments is added to the active view and removed after
  the sketch. This adds two Undo steps.
- Favorites and thumbnails are stored in `%APPDATA%\DetailFamilyBrowser`, with
  separate thumbnails for each project.
