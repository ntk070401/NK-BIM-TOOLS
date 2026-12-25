Update shaft openings and floor sketch holes to match a linked ARCH model,
and mark every change with a revision cloud.

Usage:
- Open the 2D view that should receive the clouds. An unissued revision is
  required.
- Run the tool and pick the ARCH link. The whole model is compared.
- Untick the changes you do not want, such as openings that are not in the ARCH
  link on purpose, and tick the views that should receive clouds. Click **Apply**.
- Check the summary. Failed or skipped items are explained there or in the
  pyRevit output window.

Notes:
- For changes that the open view does not show, a matching plan is suggested.
- If an ARCH element cannot be read, removals start unticked.
- Set `DEBUG = True` in `script.py` to list the shaft changes in the output
  window only. Other settings are in the same options section.
- Shafts without symbolic X lines are replaced by a copy of one that has them,
  so their ElementId changes.
- A single Undo reverts the whole run.
