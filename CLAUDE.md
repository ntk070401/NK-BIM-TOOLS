# BIM Automation Tools

pyRevit tools for structural BIM work in Revit. This repository is public.

## Working with the user
- Reply in Vietnamese. Keep code, comments, UI text, READMEs and commit
  messages in English.
- Do only what was asked. Report other problems you find instead of fixing
  them unasked.

## Structure
The repo holds a pyRevit extension that pyRevit loads directly. One folder per tool:
`BIMTools.extension/BIM Tools.tab/<Category>.panel/<Name>.pushbutton`, for
example `Sheet.panel/Editing.pushbutton`. In text, a tool is called
`Category - Name` (`Sheet - Editing`). Categories follow the kind of work
(Sheet, View, Slab...); reuse an existing panel where one fits. Each tool folder has:
- `script.py`: the tool
- `icon.png`: 256 x 256 px, supplied by the user
- `README.md`: short, about 10-15 lines: one-sentence description, Usage,
  Notes. No settings tables.

When adding or renaming a tool, update the Tools table in the root `README.md`.

## Code rules
- Support Revit 2024 to 2026.
- Never use `ElementId.IntegerValue` directly: it was removed in Revit 2026.
  Use `ElementId.Value` and fall back to `IntegerValue` for older versions,
  as `id_key()` does in the `Sheet - Editing` script.
- Windows must stay readable at 250% display scaling. In WinForms, use
  `AutoScaleMode.Dpi` with layout panels, and do not multiply sizes by hand.
  `TableSetupForm` in the `Import - Table from Excel to Revit` script is the
  reference.
- Put model changes in a transaction and roll back on error, so one Undo
  reverts the whole run.
- Tell the user about elements that were skipped or failed.

## Testing
Revit is not available in cloud sessions. Check syntax and test logic with a
fake Revit API, then say clearly that the tool has not been run in real Revit.
Ask the user to try it on a copy of a model first.

## Git
- Work on a branch. Changes reach `main` through a pull request.
- Open a pull request only when the user asks. The user merges it.
- Never commit Revit files, client data, passwords or company information.
- In `.gitignore`, put comments on their own line. Git does not support
  comments after a pattern.
