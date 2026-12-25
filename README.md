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

## Tools

| Tool | Description |
|---|---|
| [Brace - Fix workpoint](Brace%20-%20Fix%20workpoint/) | Check vertical braces and snap their ends back to the work points |
| [Detail - 2D components browser](Detail%20-%202D%20components%20browser/) | Browse Detail Items and Filled Region types by thumbnail, then place or sketch them |
| [Grids - Editing](Grids%20-%20Editing/) | Copy grid and level extents, bubbles and elbows to other views |
| [Import - Table from Excel to Revit](Import%20-%20Table%20from%20Excel%20to%20Revit/) | Create or update a table in the active view from cells copied from Excel |
| [Selection - Link selection box](Selection%20-%20Link%20selection%20box/) | Create a 3D section box around elements picked in a linked model |
| [Sheet - Editing](Sheet%20-%20Editing/) | Filter sheets and edit their numbers and names in bulk |
| [Slab - Update opening from link](Slab%20-%20Update%20opening%20from%20link/) | Update shaft and floor openings to match a linked ARCH model, with revision clouds |
| [View - Plans from levels](View%20-%20Plans%20from%20levels/) | Create plan views and dependent views from levels, with view template, scope box and names |

## Notes
These tools are under active development while learning — expect ongoing 
updates and refactoring.
