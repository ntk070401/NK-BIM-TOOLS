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
- Drawing a filled region adds a tiny temporary region to the active view. It is
  marked `__2DFB_TEMP__` in Comments and removed afterwards, or on the next run.
- Favorites and thumbnails are stored in `%APPDATA%\DetailFamilyBrowser`.
