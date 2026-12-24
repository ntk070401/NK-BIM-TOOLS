# Brace - Fix workpoint

Check vertical braces against their work points and snap the ends back,
while keeping join allowed at both brace ends.

## Usage
1. Select the braces to process. With nothing selected, the tool uses all
   vertical braces in the active view.
2. Run the tool and choose a mode:
   - **Check only**: reports and selects the braces that are off their work
     point. The model is not changed.
   - **Fix workpoints**: moves the brace ends to their work points. Braces
     that could not be fixed are reported and selected.

Run **Check only** first. A fix is one transaction, so a single Undo
reverts it.

## Work point rules (per brace end)

| Near the brace end | Work point |
|---|---|
| Column and beam | Column centerline x beam work line |
| Beam only, close to a beam end | That beam end work point |
| Beam only (chevron / V / midspan gusset) | Midpoint between the two beam end work points |
| Column only | Column centerline at the bottom of the column; if the base is outside the search radius, the closest point on the centerline |
| Nothing | End is left unchanged and reported |

Only beams in the plane of the brace are used.

## Settings (top of `script.py`)

| Setting | Default | Meaning |
|---|---|---|
| `SEARCH_RADIUS_MM` | 600 | Search radius around each brace end |
| `MIN_FIX_MM` | 0.5 | Smaller deviations are ignored |
| `BEAM_WP_MODE` | `"centroid"` | `"centroid"` = beam mid-depth, `"location"` = beam location line |
| `SNAP_COLUMN_ONLY_END` | `True` | Snap ends that have a column but no beam |
| `BEAM_END_SNAP` | `True` | Snap to the beam end when it is close, instead of midspan |
| `MAX_MIDSPAN_SHIFT_MM` | 1000 | Ends farther than this from midspan are reported, not moved |
| `IN_PLANE_TOL_DEG` | 10 | Maximum angle between beam and brace plane |
| `COLUMN_ALIGN_TOL_MM` | 100 | Maximum distance from column centerline to beam work line |
| `ALLOW_JOIN` | `True` | Keep join allowed at both brace ends |
| `RESET_BRACE_JUSTIFICATION` | `False` | Reset brace Y/Z justification to Center and offsets to 0 |
| `MIN_BRACE_SLOPE_DEG` | 5 | Flatter braces are treated as horizontal and skipped |
| `REPORT_UNRESOLVED_ENDS` | `True` | Warn when an end has no usable work point |

## Notes
- Only straight structural framing placed as a brace (`StructuralType.Brace`)
  is processed.
- Pinned braces are not moved; they are reported.
- Revit warnings raised while fixing are suppressed.
- With `ALLOW_JOIN = False`, braces that were moved are left with join
  disallowed.
