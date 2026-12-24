Update shaft openings and floor sketch holes to match a linked ARCH model,
and mark every change with a revision cloud.

Usage:
- Open the 2D view that should receive the clouds. An unissued revision is
  required.
- Run the tool and pick the ARCH link. Changes are applied right away, without
  a preview.
- Check the summary. Failed or skipped items are explained there or in the
  pyRevit output window.

Notes:
- The whole model is compared, not only the active view. Openings that do not
  exist in the ARCH link are removed (`AUTO_REMOVE`).
- Set `DEBUG = True` in `script.py` to list the shaft changes without changing
  the model. Other settings are in the same options section.
- Shafts without symbolic X lines are replaced by a copy of one that has them,
  so their ElementId changes.
- A single Undo reverts the whole run.
