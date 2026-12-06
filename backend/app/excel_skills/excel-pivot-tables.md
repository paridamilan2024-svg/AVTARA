<!-- GENERATED FILE. Do not edit by hand. Regenerate with `npm run sync`. -->

# Pivot tables

Generated from `@grid-is/spreadsheet-engine@17.1.1` (`dist/index.d.ts`). Every public symbol listed here exists in that version. If the installed version differs, read `node_modules/@grid-is/spreadsheet-engine/dist/index.d.ts` instead; it is the source of truth.

Pivot table support as exposed by the type definitions. Check the docs for the current release status before relying on it.

## class PivotManager

Owns a workbook's pivot tables and pivot caches and the operations spanning them:
lookup, refresh, JSF (de)serialization, and structural-edit hooks that adjust output
and source ranges when sheets change.

### new PivotManager()

```ts
constructor(workbook: Workbook)
```

### get()

```ts
get(name: string, sheetName?: string): PivotTable | null
```

Look up a pivot table by name. Excel allows same-name pivot tables on
different sheets, so callers that can name a sheet should pass it to
disambiguate; without a sheet, the first match in insertion order wins.

### getAll()

```ts
getAll(): PivotTable[]
```

All pivot tables in the workbook, in insertion order, as a snapshot copy: later additions and
removals do not affect the returned array. Iterate the manager itself for the live sequence.

### [Symbol.iterator]()

```ts
[Symbol.iterator](): IterableIterator<PivotTable>
```

Iterate the workbook's pivot tables in insertion order (live, unlike {@link getAll}).

### refreshCache()

```ts
refreshCache(cacheIndex: number, options?: {
    skipRecalc?: boolean;
    allowDuplicateHeaders?: "firstMatch";
    skipRematerialize?: boolean;
  }): boolean
```

Refresh a pivot cache from its worksheet source. Reads the source range, reconciles field
changes into the cache and every pivot table that references it, rebuilds the cache's records,
writes each affected pivot table's updated output cells onto its sheet, and triggers
recalculation (unless `skipRecalc` is set) so dependents of the changed pivot output pick up
new values.

Field-level changes in source headers are reconciled against the cache
(verified empirically in `excel-test/pivot-refresh-semantics/`):

- REORDERED columns: remap by name; pivot keeps the same logical fields.
- RENAMED or DELETED (header cleared): the cache field is removed and every PT reference
  (data, row/col, page) is silently dropped.
- DUPLICATE column names (case-insensitive): throw {@link PivotDuplicateSourceHeadersError}
  by default. Stricter than Excel, which silently picks the first match by position and
  produces wrong values; the throw preempts that corruption. (Excel throws "PivotTable field
  name is not valid" at pivot *creation* time.) Callers that need Excel's silent-mangle for
  bug-for-bug compatibility can opt in with `allowDuplicateHeaders: 'firstMatch'`.

Derived fields --- calculated (`formula`) and grouped (`fieldGroup`) --- are preserved across a
refresh, and reconciled against the new columns when the source structure changes (reorder /
rename / add / delete): see {@link _computeDerivedFieldPreservingRemap}. Re-materializing
throws `PivotOutputOverlapsDataError` if the refresh would grow a pivot's output footprint
into populated user cells (mirroring Excel's "this action will overlap..." dialog).

On any change --- rebuilt records OR a field-only remap (rename / reorder / drop / add of a
source column, which changes captions and dependent results while records stay identical) ---
marks each affected PT's pre- and post-refresh output ranges as changed in `RecalcState` so
GETPIVOTDATA formulas (whose dependence on individual pivot output cells is not expressed in
the dep graph) get triggered through normal range-overlap propagation, and recalculates.
The range marks happen even with `skipRecalc: true` so a later caller-driven `recalculate()`
picks up the same fanout.

- `cacheIndex`: the 0-based index of the pivot cache to refresh
- `options.skipRecalc`: if true, skip the post-refresh recalculation call (the range marks
are still recorded for a later recalc to pick up)
- `options.allowDuplicateHeaders`: if `'firstMatch'`, mirror Excel's silent-accept
behaviour: duplicate (case-insensitive) headers resolve by first-occurrence position,
producing values from the wrong column when an existing field's name matches multiple new
headers. Default is to throw, which is stricter than Excel but preempts the corruption.
- `options.skipRematerialize`: if true, return right after the records are rebuilt, skipping
the per-PT re-materialize, the GETPIVOTDATA range marks, and the recalc. For the load path
({@link _materializePivotOnLoad}), which materializes each pivot itself --- once, with the
collision check skipped over its own saved output.

Returns: true when the cache's records were actually rebuilt from the source, false when the
cache doesn't exist, isn't a worksheet source, or the freshly-read records (including their
date-formatting encoding) matched the existing records cell-for-cell. Note that `false`
does NOT mean "no work happened": in the records-matched case, header reconciliation may
already have permuted or dropped fields (which also recalculates dependents), and (unless
`skipRematerialize`) every PT that references the cache is re-materialized even when
nothing changed at all.

### findAt()

```ts
findAt(sheetName: string, row: number, col: number): PivotTable | null
```

Find the pivot table whose protected footprint ({@link PivotTable.getProtectedBounds})
contains the given cell, or null if no pivot table covers that cell.

### findIntersecting()

```ts
findIntersecting(sheetName: string, top: number, left: number, bottom: number, right: number): PivotTable | null
```

Find the first pivot table on `sheetName` whose protected footprint
intersects the inclusive cell range `[top..bottom] x [left..right]`, or
null if none. Used by GETPIVOTDATA, whose `pivot_table` argument may be a
multi-cell range that overlaps but does not anchor at the pivot's
top