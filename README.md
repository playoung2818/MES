# MES 

Internal Flask app for work-order execution and production scheduling. MRP owns sales-order review and approval.

## Current workflow

```text
Google Sheet: PDF_WO
Worksheet: Open Sales Order
        ↓
MRP → Sync source, review differences and approve SO items
        ↓
MRP → Review material blockers and confirm initial production plan
        ↓
Shared sales_order_workflow + production_overrides database
        ↓
MES → Read approved orders; adjust production dates if needed
        ↓
Select Sales Order → view its approved item order
        ↓
Paste one serial per line into each item text box
        ↓
Preview work order
        ↓
Save work order
```

## Main behavior

- Open SOs, new WO generation, and planning read approved, active `sales_order_workflow` rows.
- **Create a work order without a sales order** opens manual entry without a Google Sheet record or connection.
- Google snapshot sync and SO approval happen only in **MRP** (`/sales_orders`).
- MES reads the approved database directly; no second sync/approval is needed.
- Legacy MES review URLs redirect to MRP; old approval/sync POST requests return HTTP 410 without writing.
- Serial numbers are pruned and sorted using logic based on:
  - https://github.com/playoung2818/Serial-Number-Prune
- One SO can have multiple independent WOs (P1, P2, ...), each with its own Document #.
- Duplicate actual serial numbers across items or saved WOs are rejected. `NA` remains visible and is exempt.
- The generated output is an HTML preview table shown on the SO page.
- Every normal/manual WO preview and revision runs a read-only advisory checker
  (`app/wo_checks.py`). It compares positive-quantity preview rows/item names with
  the current imported `open_sales_orders` (excluding Drop Ship/service lines),
  checks quantity versus real serial count, flags repeated entered serials, and
  batches serial/part lookups against existing `receiving_log` rows. Parts ignore
  case, hyphens and spaces; numeric serials ignore leading zeros without losing
  precision. Latest receiving entry date/id wins. Zero-quantity omitted rows on
  partial releases are warnings, not critical mismatches. Missing reference data
  is explicitly unverified; absent manual SOs and NA/pre-installed units remain
  reviewable. Critical/warning findings are shown beside the preview; successful
  checks are collapsed. Findings are advisory and do not change existing save,
  allocation or uniqueness rules. Checks run on preview only, not on push, and
  are not embedded in copied Word content. No Google/Excel reads, receiving-log
  imports, reference writes or new database tables are used.


## Production Planning

- Weekly labor capacity (90 hours/week), family counts, large-order and review
  indicators; Nuvo / NRU / SEMIL / F = 1 hour/unit, POC = 0.5, regardless of
  customer. Other models need review. 
- Drop Ship lines are excluded by inventory site (case-insensitive, trimmed).
  Warehouse lines on the same SO remain eligible for production planning.
  Pure Drop Ship SOs stay excluded; existing WO/history records are retained.
- **Notes** from MRP carry from material review through production assignment into
  `sales_order_workflow.metadata_fields.notes`. They are displayed read-only on
  scheduled, finished/past-date and unassigned SO cards. MES date adjustments
  preserve the notes.
- Day-by-day production schedule; date edits and finished-goods moves are staged
  until **Save Schedule**. Whole batches commit together, or roll back on error.
- Placeholder 7/4 and 12/31 dates, missing dates, and future weekend dates appear
  under Unassigned L/T. Production assignments must be today/future weekdays.
- The Finished Goods / Past Dates panel includes explicit finished goods and past
  schedule dates, matching the upstream grouping. A past date does not prove completion.

### Picked status and partial-WO rule

- **Any saved WO in `wo_details` automatically marks its SO as Picked.**
  Generating a preview does not count. Only **Save work order** creates a saved WO.
- **Picked Qty is read-only**, calculated from the saved item quantities across
  all partial WOs for the same SO. 
- Match product names (trimmed, case-insensitive), and cap each product's picked
  quantity at its planned quantity. **Remaining = Planned − Picked.**
  Unpicked quantities and their labor remain in production planning.
- A revision replaces that WO's quantities; it does not count as another release.
  Reload planning after saving/revising a WO to update the totals.
- Accessories do not inflate system-unit counts. Remaining labor is calculated
  per product/family, including mixed-family partials. Fully picked unknown
  models have zero remaining labor.
- **Row colors:** Picked = green, no saved WO = NA/white. **Red takes priority**
  when production is on or after the ship date. No alternating row colors.

**Example:** an SO has 10 units. Saving P1 for 4 units means Picked Qty = 4 and
Remaining = 6. Saving P2 for another 3 means Picked Qty = 7 and Remaining = 3.
The SO is Picked after P1 even though some quantity is still unpicked.

### MRP-owned sales-order review

The review module has moved to MRP at `/sales_orders`. MRP performs explicit
CLI database imports, item/ordered-quantity diffs, manual item ordering and approval, material
review, and initial production planning. MES has no review or approval form.
Set `MRP_BASE_URL` (default `http://localhost:5002`) to the MRP URL reachable by
users' browsers so old review bookmarks redirect correctly.

`sales_order_workflow.workflow_status` is the single shared owner/status:
`needs_material_review`, `needs_production_planning`, `released_to_mes`, `closed`.
MES active SO lists/calendar read only `released_to_mes` orders still present in
the current imported open-sales-order data (`source_present=true`). MRP shows only its two
active stages, never completed history. Initial production-date assignment releases
the SO to MES. Item/total-ordered-quantity changes return it to MRP's Needs Material
Review with the **Returned from MES** badge. Existing WOs remain accessible but
read-only while MRP owns the SO; normal SO releases and additional picking are blocked,
including stale preview pushes. Operator-entered manual WOs are independent of
MRP ownership/source availability and retain normal quantity/serial validation.

Revision approval in MRP returns the SO directly to MES, retaining its schedule,
finished-goods status and WOs. Existing allocation conflicts or additional work
on finished-goods SOs carry **WO reconciliation required**. New releases are
blocked until reconciled. Existing WOs can explicitly be reduced/reconciled;
no automatic rewrite or deletion occurs. Explicit calendar/finished-goods actions
acknowledge finished-goods disposition, but do not erase allocation conflicts.

Dates, item order/IDs and partial shipments do not trigger MRP reapproval.
Imported invoiced quantities are proof of shipment. Allocation conflicts compare
saved WO quantities with the original ordered totals, not the uninvoiced balance.
A partial invoice overlapping one existing WO is not a reconciliation error.
Release capacity preserves existing allocations but excludes invoiced quantities
not already covered, without subtracting whole-WO MES shipments twice. For example,
7 ordered / 7 allocated / 6 invoiced means 1 remaining to ship and 0 available for
a new WO; saved quantities and serial history remain unchanged. The saved-WO detail
page shows SO-level ordered, allocated, shipped/invoiced and remaining quantities.
Invoices above the ordered total still flag reconciliation, as do partial invoices
spanning multiple open WO releases that require shipment-to-release assignment. Missing source SOs are hidden from active SO lists and Production Planning, while
retaining their owner, saved WOs and history. New normal SO releases remain blocked;
absence alone is not cancellation. Proven fully
shipped SOs may close. History remains in the database only.

The shared SO table is now `sales_order_workflow`. Before starting upgraded MES/MRP,
run from the MRP directory:
`python -m mrp_system.cli.rename_sales_order_workflow` (preview), then `--apply`.
This explicitly renames the existing `approved_work_orders` table, backs up its
rows, and preserves all data, indexes, constraints and dependencies. No replacement
table is created. The migration is idempotent and refuses conflicting table names.
Restart both services after the rename and code update.

The source-presence column is now `source_present`. For an existing database
using the former name, first run from the MRP directory:
`python -m mrp_system.cli.rename_source_present` (preview), then `--apply`.
The rename backs up SO rows and preserves every flag value. MES refuses to
silently add a replacement flag when the legacy column still exists.

The one-time ownership backfill and independent SO approval/sync helpers have
been removed. MES only validates the current shared SO schema: it does not infer
ownership from legacy activation flags, add approval columns, or rename old SO
tables. Provision/restore the current schema if validation reports missing fields.
Normal MES eligibility uses `workflow_status`, `source_present`, and `approved_at`.

**Source and scope:** planning and new WO generation both read approved,
MES-owned `public.sales_order_workflow`. Drop Ship lines are excluded while
warehouse lines on mixed-site SOs remain eligible. Picked quantities come
from `wo_details`. Neither page reads Google or `open_sales_orders` directly.
The MRP-managed `open_sales_orders` table is left untouched. Scheduling remains
per SO/QB number, not per partial-release UUID. Manual WOs without an approved
SO are not added to planning. Upstream PDF-viewer links are not imported.

**Shared writes:** explicit schedule saves update MRP's `production_overrides`;
changes also affect the MRP schedule. MES picked status and quantities now ignore
`wo_structured.Picked` and `wo_picked_qty_overrides` entirely. Legacy overrides are
preserved but cannot be edited from MES (`POST /api/wo_picked_qty` returns 409).
Planning never inserts or modifies `wo_details`. Save quantity changes in the WO editor, then refresh planning. GET/reload only reads data. New or
upgraded installs require syncing and approving SOs in MRP before planning/generation.
Schedule requests validate source keys/dates and require a session CSRF header.
Existing shared tables are not replaced. This MES rule treats a saved WO as
picked by definition; it does not separately confirm physical warehouse picking.

The full-database backup below includes `sales_order_workflow`, `wo_details`,
production schedules, and all other objects/data in the configured database.

## WorkOrder Tracker API

Read-only JSON feed for the WorkOrder Tracker (`192.168.61.252:5000`), so the tracker's
**Create New WorkOrder** form no longer needs manual entry. One tracker entry per saved WO.
Code: `app/tracker_api.py`. No writes, no new tables.

Set `TRACKER_API_KEY=<long random string>` in `.env` and restart. Without it the API returns 503.
Every request must send `X-API-Key: <key>`. Call it server-side from the tracker, not from browser JS.

| Endpoint | Purpose |
|---|---|
| `GET /api/tracker/workorders/<Document #>` | One WO, e.g. `WO-2612-0065` |
| `GET /api/tracker/workorders?since=<ISO>&sales_order=<SO>&limit=<1-500>` | List, newest `updated_at` first; `since` is for incremental polling (revisions re-appear) |

Field mapping (WorkOrder# = MES Document #): `lead_time` (ISO) / `lead_time_display` (mm/dd/yyyy)
from the SO ship date (7/4 and 12/31 placeholders → null); `product_model` and `chassis_serial_number`
from Nuvo/Nuvis/POC/NRU/SEMIL/CSM/FLYC lines; `cpu` (Intel parts and every `Jetson-*` module), `memory` (`16GBX2`), `gpu` (`RTX5070TiX1`),
`disk` (`NVME1TBX1 SSD256GBX1`), `installation_os_name`; booleans `including_wifi/can/4g5g`,
`os_activation`, `os_preinstalled`, `disk_preinstalled`, `*_installation` (true = install needed;
false when absent or pre-installed via `NA` serial / "pre-installed" note); `tags` (`GPU-RTX4080|SSD256GB|WIFI`).
Memory/GPU/disk counts are per unit (line qty ÷ system units). Operator Name and Pack & Go stay manual.
`unclassified_items`, `warnings` and the raw `items` are included for review. MES does not
record which component went into which chassis, so multi-unit WOs share one configuration.

```bash
curl -H "X-API-Key: $TRACKER_API_KEY" http://192.168.60.215:5001/api/tracker/workorders/WO-2612-0065
```

### Push to Tracker

The saved WO page has a **Push to Tracker** button. It opens a form that is filled in from the
feed above. Every field can be edited, and the form adds the entries MES has no data for:
Operator, SIM card and Pack & Go. The tracker's WorkOrder # is the NTA Order ID (SO#), not the
MES Document #, so all releases of one SO share it. Customer and Lead time (the SO ship date,
placeholders included) are copied from the WO. Product model is the WO's first part number, and
the chassis serials are that line's serials. DOC items use the tracker's own format
(as when a Word WO is uploaded there): one `PNxQTY` per picking-table row, separated by `|`,
ending with `|End of Part` (added once, even if the user edits the field), e.g.
`PB-9250J-SAx1|PA-480W-DINx1|Cbl-PC-OW3-180CM1x1|End of Part`. The tracker's packing
calculator reads this list back. Pushing sends `POST /api/v1/workorders` to the tracker.
The tracker creates one work order per chassis serial. If any check fails, it creates nothing
and the form shows each error beside its field. Code: `app/tracker_push.py`.

- Set `TRACKER_URL` in `.env` if the tracker is not at `http://192.168.61.252:5000`.
- Set `TRACKER_EMAIL` and `TRACKER_PASSWORD` in `.env` and restart. Every push then uses that
  account, and the new work orders are recorded as created by it. The form has no login fields;
  if either key is empty, the Push button is disabled.
- MES does not record that a WO was pushed. The tracker refuses a WO# + CSN# that already
  exists, so a second push fails safely and does not create duplicates.
- Basic auth sends the password in plain text. Use it only on the internal network or over HTTPS.

## Copy into the Word template

Preview and saved WO detail pages provide two separate rich-text copy areas,
matching the layout inspected in `WO09-2026.docx`:

1. **Copy header for Word**: copies only the Customer, Customer PO #,
   and NTA Order ID values as a three-row, one-column table. The on-screen
   labels and Customer details heading are not copied. Document Number and Date
   are not included.
2. **Copy picking table for Word**: item data rows only, retaining the Product
   Number / QTY / S/N / Notes-Deviation / Check column positions. The heading,
   column labels, End of Part row, and signature fields are not copied.

Paste each area in the corresponding place in Word using **Keep Source Formatting**.
The copy uses HTML tables plus plain text, with a selection-copy fallback for
browsers without the rich clipboard API. It does not modify the Word file directly.
Document Number and Generated Date remain stored in DB and displayed on saved
WO details, but neither is included in the copied content.
Browser clipboard formatting is implemented but actual Word paste rendering should
be checked on the operator workstation.

## Database

The app reuses these existing tables; the approval workflow adds **no tables**:

| Table | Purpose |
|---|---|
| `sales_order_workflow` | Shared SO workflow at every stage, reviewed content and bounded source snapshots (not saved WO releases) |
| `wo_details` | Saved WO releases and serials |
| `production_overrides` | Shared MRP production dates / finished goods |
| `wo_picked_qty_overrides` | Legacy MRP table, ignored for MES picked quantities |

The current shared SO table must be named `sales_order_workflow`. Startup stops
if it detects `approved_work_orders` (run the explicit rename above), or former
`sales_order` or `approved_sales_orders` tables rather than
renaming, merging, or creating another SO table alongside them. Historical
upgrade backups remain available, but automatic legacy migration is removed.
The SO-number column remains named `sales_order`; `open_sales_orders` is unchanged.

Current review fields include `metadata_fields` (ship date/terms/site),
`previous_snapshot`, `latest_snapshot`, `approved_snapshot`, `source_present`,
`synced_at`, `approved_at`, `source_revision`, and `revision`. MES validates the
current schema without adding missing approval columns or backfilling ownership.
Restart both applications after code upgrades before removing retired columns.

Saved WO model/table:

```python
__tablename__ = "wo_details"
```

Model:

```text
SalesOrder
```

Columns:

| Column | Description |
|---|---|
| `id` | UUID primary key identifying one WO |
| `sales_order` | SO reference; multiple WOs can share an SO |
| `release_number` | P1/P2/... number; unique within an SO |
| `is_manual` | Marks a manually entered blank WO (no Google Sheet quantity limits) |
| `customer` | Customer name |
| `customer_po` | Customer PO |
| `items` | JSON array containing item lines, serials, notes, and display order |
| `pushed_at` | Timestamp when this WO was last pushed to DB |
| `Generated Date` | First save timestamp (UTC); immutable on revision |
| `Document #` | Unique `WO-YYMM-NNNN` identity; immutable on revision |

New previews display an estimated Document Number using the same monthly
allocation function as the actual push. Preview does not reserve or save the number;
other pushes or a month change can change the final number. Revisions preview the
existing document number. The preview number is not included in Word copy areas.

Document numbers are allocated only on the first push, using the UTC month.
`SO-20261207` is seeded as `WO-2609-0127`; the next September 2026
record is `WO-2609-0128`. A new month starts at `0001`.
PostgreSQL allocations use a transaction lock and a unique constraint.
For existing records, the original creation date was not recorded; the migration
uses the existing `pushed_at` as the best available date (not a proven creation date).

Each item inside `items` contains data like:

```json
{
  "id": 1,
  "item": "Product Number",
  "quantity": 1,
  "serials": ["SN001", "SN002"],
  "notes": "Notes or deviation"
}
```

## Partial WOs

Select an SO to **create a new WO**. The editable quantities default to remaining
quantities after subtracting previously allocated WOs. Saved serials are never
copied into a new release. Example: SO quantity 10 → P1 quantity 5 → P2 quantity 5.

From a generated detail page:
- **Revise work order** edits only that record. Its Document # and Generated Date stay unchanged.
- **Create next release** creates a separate release with a new Document # when saved.

Preview is read-only. Push accepts the signed preview, rechecks allocations and
serial uniqueness, and saves one WO. If inputs change after preview, regenerate
before pushing. Retrying the same new-WO push does not create another release.
PostgreSQL pushes use a transaction lock to protect quantity and number allocation.

Quantity limits are aggregated by product across the SO; duplicate product lines
share that limit. Approved SO Qty is assumed to be the original ordered quantity,
not a shrinking unshipped balance. Allocation is not shipment confirmation.

New SO-based releases require approved, active `sales_order_workflow` data, not Google
access. Existing WOs remain independently revisable; without active approved
limits, revisions cannot increase total allocated quantities. WO preview is
read-only, and only **Save work order** saves the WO.

## Blank / manual WO

Click **Create a work order without a sales order** below the sales-order list (`/wo/new`).
Enter the NTA Order ID, Customer, and optional Customer PO.
Use **Add item** and **Remove** to manage product rows.
Product, Qty, Serial numbers, and Notes / deviation are editable.

**Preview work order** previews these fields without writing to the database.
**Save work order** creates a WO with its own document number and generated date. Multiple manual WOs
can share an NTA Order ID. Saved manual WOs can be revised without Google Sheet access.

Manual quantities are operator-defined: there is no authoritative sheet quantity
against which to validate remaining allocation. Actual serial uniqueness and
nonnegative integer quantity validation still apply. `NA` is preserved and exempt
from duplicate checks. Changing a preview requires generating a new table before push.

```text
instance/wo_generator.db
```

## Run

Install dependencies:

```bash
pip install -r requirements.txt
```

Start the app:

```bash
python run.py
```

Open:

```text
http://localhost:5001
```

## Google Sheet read

The importer reads:

```text
Google Sheet file: PDF_WO
Worksheet/tab: Open Sales Order
```

The Google Sheet must be shared with the service-account email from the JSON credential.

The importer matches common column names including:

- `QB Num` / Sales Order / SO
- Customer
- Customer PO
- Item
- Qty / Quantity (finite, nonnegative whole numbers)
- Lead Time / Lead_Time / Ship Date
- Terms
- Inventory Site
- Configuration / Description

If the sheet uses different headers, update aliases in:

```text
app/importer.py
```

## Serial pruning

Serial parsing code is in:

```text
app/serial_pruner.py
```

Examples:

```text
Pcie-poe, SN0023783  →  23783
S/N: ZX-12           →  ZX-12
ABC-456              →  ABC-456
S75CNS0L518419        →  S75CNS0L518419
04842010792403       →  4842010792403
00123                →  123
000                  →  0
```

A bare leading `S` is part of the serial and is not stripped. Numeric-only
serials of **any length** lose all leading zeros (Excel-style); an all-zero
serial becomes `0`. Alphanumeric serials retain their leading zeros. Values
remain strings, with no floating-point conversion or loss of precision.
Normalization happens before deduplication and duplicate-SN validation.
Previously saved serials are not automatically changed; revise and push those
WOs again if correction is needed.

Input can be separated by Enter, comma, or semicolon.
Duplicates are removed and results are sorted.

## Daily full-database backup

The table-only Python backup and its wrapper were removed. The replacement is
native PowerShell + PostgreSQL client tools, with editable settings in
`scripts/database_backup.json` and complete setup instructions in
[`scripts/DATABASE_BACKUP.md`](scripts/DATABASE_BACKUP.md).

Default destination:

```text
D:\OneDrive - neousys-tech\Share NTA Warehouse\Database Backup\postgres_latest.dump
```

This includes **every schema/table and all database objects** in the configured
`postgres` database, not just wo_details. It does not include other databases or
server-wide roles/tablespaces. Default is latest-file **overwrite**; optionally
set `Mode` to `dated` for timestamped archives and `RetentionDays` retention.
Dated copies are recommended for recovery from accidentally deleted/bad data.

The script stages a custom-format `pg_dump`, reads/decompresses the full archive
with `pg_restore` without executing SQL, verifies SHA256 after copying, then
atomically replaces the finalized file. Failures before publication retain the
previous archive. A file lock and Task Scheduler settings prevent overlaps.
Logs are under `D:\DatabaseBackupStaging\logs`, with success/hash or failure details.

**Client tools verified:** PostgreSQL **18.6** at `D:\PostgreSQL\18\bin` can
back up server 17.2. `PgBinDirectory` now explicitly selects this installation,
not the older version 16 on C:. Configure the database password locally, then
register the task:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup_database_backup_credentials.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_database_backup_task.ps1
```

Credential setup stores a dedicated ACL-protected pgpass file **outside OneDrive**.
Task setup first requires a successful full backup, then prompts for the same
account's Windows sign-in password to schedule unattended daily runs. Default:
**23:00**, missed-run recovery, wake request, battery operation, and failure retries.
Rerun task setup after changing `DailyTime`, task identity/path, or Windows password.
The task is **not registered automatically** by creating these files.

OneDrive upload must be checked separately; local backup success is not cloud
sync confirmation. Keep the backup folder on this device, restrict access, and
regularly test restoration into a separate test database.

## Workspace UI

The Flask pages use the approved design from `design-preview/index.html`.
The home page shows search, order number, customer, and Open order.
Search still matches hidden PO and product fields.
Order details, approved ship dates, allocation limits, and saved releases appear inside the editor.
The history, manual-entry, approval, and planning pages use the same navigation and green styling.
Bootstrap 5.3.3 is served locally from `app/static/vendor` with its MIT license.
The UI does not need a CDN connection.

Paste one serial per line. The browser compares nonempty line counts with Qty only after **Preview work order**.
Blank lines are ignored. Repeated values and `NA` each count as one line.
Commas and semicolons do not create extra lines in this browser check.
A mismatch blocks preview and tells you how many lines to add or remove.
Input changes clear old errors, hide an old preview, and disable saving until you preview again.

The browser retains the original pasted text through preview.
The existing server still normalizes and sorts serials for the saved record and Word output.
Numeric leading zeros are removed by that existing server rule.
Repeated `NA` lines become one stored `NA` value.
Cross-item and saved-WO serial checks remain unchanged.
The line-count check is a browser aid, not a new server or database constraint.
All routes, POST field names, signed preview checks, approvals, and MRP schedule writes remain intact.
No database migration is needed for this UI update.

## Tests

Run:

```bash
python -m unittest discover -s tests -v
```

For browser tests, use the isolated fixture below. It creates an in-memory SQLite database with sample orders.
It does not load production configuration or sync Google Sheets.
Start it from the repository root in one terminal:

```bash
PYTHONPATH=. python tests/ui_fixture.py
```

In another terminal, install the browser-test tools outside the repository and run the checks:

```bash
npm install --prefix /tmp/mes-ui-tools playwright axe-core
/tmp/mes-ui-tools/node_modules/.bin/playwright install chromium
NODE_PATH=/tmp/mes-ui-tools/node_modules node tests/ui-browser.cjs
```

Do not point the browser script at production. It saves sample work orders, approves an order, and changes a schedule.
The script rejects servers without the isolated-fixture response header.
`MES_UI_TEST_URL` changes the fixture URL. The default is `http://127.0.0.1:5057`.
`MES_BROWSER_EXECUTABLE` selects an existing Chrome installation instead of the installed Chromium browser.
Screenshots and the accessibility report go to `/tmp/mes-ui-check`.
The script checks nine pages at five widths, plus preview, save, revision, manual entry, approval, and scheduling.
Restart the fixture before each run to reset its sample data.

## Legacy migration

On startup, `app/schema.py` migrates the former SO-primary-key table to a WO UUID
primary key. Existing records become P1 and retain their items, document numbers,
and timestamps. A backup is written under `data/backups` before migration.

`migrate_single_table.py` is an older, pre-multi-WO migration tool; do not run it
against a database already upgraded to multiple WOs.

It backs up legacy data under:

```text
data/backups
```

and consolidates legacy records into the current table structure.
