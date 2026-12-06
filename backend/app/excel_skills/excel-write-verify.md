---
name: excel-write-verify
description: Use when you must change an existing Excel workbook (.xlsx or .xlsm) without breaking it, or prove that a change to a workbook is right. Covers surgical edits inside the file (values, formulas, table column formulas) that keep Power Query, tables, notes and formatting intact, a cell-by-cell diff of two versions, a structural check for the "Excel found a problem with some content" kind of damage, an independent recalculation, and a safe replace of a workbook that other people use in OneDrive, SharePoint or a shared drive. Use it whenever the task is to edit, patch, fix, update or verify a workbook that already exists ("editar", "modificar", "verificar un Excel"), even if the user only says "change this cell". Not needed to create a new workbook from nothing.
---

# Excel Write And Verify

A workbook that people depend on holds much more than cells: tables, queries, notes, styles, links, stored results. Most tools that "save an Excel file" write a new package and keep only what they understand. This skill changes the file from the inside, proves what changed, and puts it back without stepping on anybody.

The script paths below are relative to the folder of this skill. The scripts need Python 3.8 or later. `xlsxpatch.py`, `colinsert.py`, `xlsx_diff.py` and `lo_recalc.py` also need `openpyxl`, which they use only to read and to parse references. On Windows, use `python` or `py` in place of `python3`.

## First Decide Which Case You Have

| Case | What to do |
|---|---|
| A person has the workbook open (lock file `~$Name.xlsx`, Excel process, or a collaborator in the browser) | Do not replace the file under them. Ask them to close it, or make the change through Excel itself. A missing lock file does not prove that nobody edits it in the browser. |
| Existing workbook, closed, with structure that must survive | The method in this file. |
| Existing workbook, closed, plain data only and nobody depends on its structure | A library is acceptable for plain data only, and then run the checks of step 4. |
| New workbook | Use any tool. Still run `xlsx_check.py` on the result. |

In any workbook, do not turn a range into an Excel table and do not apply table formatting unless the user asked for it. It changes how formulas and queries read the range.

## Why Not Save With A Library

In a test, a plain load and save with openpyxl gave a copy with 26 fewer parts than the 89 of a real workbook. The Power Query definitions, the connections, the query tables and the threaded comments were gone; the legacy notes survived. The file still opened and looked normal. pandas `to_excel` and similar writers behave the same way, because they write a new package. Reading with a library is safe. Writing is the problem.

Writing cells through Excel automation is not the answer either. On macOS, cell writes through AppleScript crashed Excel on a 9 MB workbook and closed every workbook the user had open. Use Excel only to open, calculate, save and close.

## The Method

### 1. Copy and fingerprint

Copy the live workbook to a local work folder and record its SHA-256. That hash is the base: it names the exact version your change is built on. In a synced folder, read the file in blocks; see `references/shared-folders.md`.

Keep the copy from before the change in a folder that survives a restart. A backup kept in `/tmp` was lost one day later.

### 2. Patch inside the package

```bash
python3 scripts/xlsxpatch.py apply base.xlsx new.xlsx spec.json
```

The spec lists the operations; run the script with no arguments to see all of them. Example:

```json
{
  "set_value":   [{"sheet": "Data", "cell": "C9", "value": 40}],
  "set_formula": [{"sheet": "Data", "cell": "D9", "formula": "=C9*2"}],
  "rewrite":     [{"sheet": "Data", "cells": "N2:N147", "old": "A{r}*2", "new": "A{r}*3"}],
  "table_rewrite": [{"table": "Sales", "column": "Net", "old": "...", "new": "..."}]
}
```

These operations compare first and stop if the workbook is different: `rewrite`, `formula_replace`, `table_rewrite`, `table_formula_replace`, `table_add_default`. That is the point: a patch that applies "somewhere near" is how workbooks get damaged. `set_value` refuses a cell that holds a formula; `set_formula` replaces whatever the cell holds (it refuses the master of a formula group of several cells). A leading "=" in `old`, `new` and `formula` is removed. The script refuses when SRC and DST are the same file. All other parts of the file stay byte-identical. By default the patch tells Excel to recalculate at the next open and removes the stale calculation chain.

To insert columns, also inside an Excel table or a table that Power Query loads:

```bash
python3 scripts/colinsert.py base.xlsx new.xlsx columns.json
```

It moves everything that sits to the right (cells, formula references, merged cells, hyperlinks, formats, validations, notes, the table with its query fields and saved filter columns, defined names). It stops, and writes nothing, if another sheet, a conditional format or validation of another sheet, another table, a chart or a pivot cache points at the columns that would move, or if the sheet has a saved autofilter. Pictures and charts of the sheet keep their position. The formula of a new column is written unchanged into every row, so use structured references. Run it with no arguments for the spec.

For changes these two tools do not cover (new rows, new notes, new parts), edit the XML by hand with the patterns and traps in `references/xml-patching.md`.

### 3. Give new formulas a stored result

A formula written by a script has no result in the file until Excel calculates and saves it. A formula that `rewrite` or `formula_replace` changed also loses its old result, because that result is no longer true. Excel itself recalculates at the next open, so a person sees correct numbers. Every other reader sees an empty cell: Power Query, pandas, a link from another workbook, a preview. `xlsx_check.py` count