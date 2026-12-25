# BIM Automation Tools

A collection of pyRevit tools for automating repetitive BIM 
workflows in Revit

## Goal
This repo serves as a workspace to develop and store tools that support BIM 
workflows, working toward a complete BIM automation toolkit for modeling processes.

## Environment
- Revit 2026
- Dynamo CPython3
- pyRevit

## Install
This repo contains a pyRevit extension, so pyRevit can load the tools straight from it.

1. Install pyRevit, then clone this repo, or download and extract it.
2. In Revit, open pyRevit > Settings > Custom Extension Directories and add the
   repo folder, the one that contains `BIMTools.extension`.
3. Click **Save Settings and Reload**. The tools appear in the **BIM Tools** tab.

To update, run `git pull`, then pyRevit > Reload.

## Tools

| Tool | Description |
|---|---|
| [Brace - Fix workpoint](BIMTools.extension/BIM%20Tools.tab/Brace.panel/Fix%20workpoint.pushbutton/) | Check vertical braces and snap their ends back to the work points |
| [Detail - 2D components browser](BIMTools.extension/BIM%20Tools.tab/Detail.panel/2D%20components%20browser.pushbutton/) | Browse Detail Items and Filled Region types by thumbnail, then place or sketch them |
| [Grids - Editing](BIMTools.extension/BIM%20Tools.tab/Grids.panel/Editing.pushbutton/) | Copy grid and level extents, bubbles and elbows to other views |
| [Import - Table from Excel to Revit](BIMTools.extension/BIM%20Tools.tab/Import.panel/Table%20from%20Excel%20to%20Revit.pushbutton/) | Create or update a table in the active view from cells copied from Excel |
| [Selection - Link selection box](BIMTools.extension/BIM%20Tools.tab/Selection.panel/Link%20selection%20box.pushbutton/) | Create a 3D section box around elements picked in a linked model |
| [Sheet - Editing](BIMTools.extension/BIM%20Tools.tab/Sheet.panel/Editing.pushbutton/) | Filter sheets and edit their numbers and names in bulk |
| [Slab - Update opening from link](BIMTools.extension/BIM%20Tools.tab/Slab.panel/Update%20opening%20from%20link.pushbutton/) | Update shaft and floor openings to match a linked ARCH model, with revision clouds |
| [View - Plans from levels](BIMTools.extension/BIM%20Tools.tab/View.panel/Plans%20from%20levels.pushbutton/) | Create plan views and dependent views from levels, with view template, scope box and names |

## Notes
These tools are under active development while learning — expect ongoing 
updates and refactoring.
