# Schema Registry

Departments (PWD, Samaj Kalyan, ...) send us lists of their table columns.
This project checks those lists, tags sensitive columns, keeps every version
in storage, and publishes them to OpenMetadata.

Everything in OpenMetadata comes from these scripts, never from clicking in
the UI. If a server is wiped or a new one is set up, **one command rebuilds it**.

**Contents:**
[At a glance](#at-a-glance) ·
[How it works](#how-it-works) ·
[First-time setup](#first-time-setup) ·
[Environments](#environments-local-development-production) ·
[Adding a department's file](#adding-a-departments-file) ·
[Changing data later](#changing-data-later) ·
[Blank fields in catalog.yaml are cleared, not kept](#blank-fields-in-catalogyaml-are-cleared-not-kept) ·
[Publish to OpenMetadata](#publish-to-open-metadata) ·
[Tests](#tests) ·
[Backups](#backups) ·
[Restoring](#restoring) ·
[When something fails](#when-something-fails) ·
[Reference](#reference) ·
[For developers](#for-developers)

---

## At a glance

**One time**

| What | How |
|---|---|
| Set up your machine | [First-time setup](#first-time-setup) |
| Turn on backups (only for a new Wasabi account) | [Backups → One-time setup](#one-time-setup) |

**Every time a department sends a new or updated file**

| Step | Command |
|---|---|
| 1. Upload the file and update the catalog | `python3 -m src.schema_registry.add <file> --department <dept> --dataset <dataset> --table <table>` |
| 2. Fill in dataset details, commit `catalog.yaml`, open a PR, merge | git |
| 3. Store and publish | `python3 -m src.schema_registry.sync` |

Before validation, `add` archives the submitted file and optional metadata
byte-for-byte in primary storage under
`intake/add/<dept>/<dataset>/<submission-id>/`, with a manifest and SHA-256
sidecars. It checks the source's required headers/schema (including
`Mandatory (Y/N)` for standard field dictionaries) while allowing additional
columns. Only after validation succeeds does it copy the raw archive to the
configured secondary backup. If validation fails, the primary raw copy
remains and the catalog-referenced `inputs/` files are not replaced.

If the secondary backup fails, `add` stops before changing the catalog or
`inputs/`; the primary archive is retained for retry. A successful `add`
backs up again after uploading the validated inputs. `sync` also backs up its
changes after it runs.

**Once a month:** `python3 -m src.storage.backup verify` to check the backup is complete.

### Deleting and purging catalog entities

The default deletion is a reversible soft-delete. It hides the selected
OpenMetadata entities, marks the selected department, dataset, or table and
its descendants as deleted in the lookup CSVs, and retains storage and
history. Use `--list` to review soft-deleted tables and `--restore` to
reactivate a scope.

```bash
python3 -m src.schema_registry.delete --table pwd.vishwakarma.works
python3 -m src.schema_registry.delete --dataset pwd.vishwakarma
python3 -m src.schema_registry.delete --department pwd
python3 -m src.schema_registry.delete --list
python3 -m src.schema_registry.delete --table pwd.vishwakarma.works --restore
```

The lifecycle marker is stored in a `deleted` column in
`_lookups/tables.csv`, `_lookups/datasets.csv`, and
`_lookups/departments.csv`. Deleting a dataset marks its tables too; deleting
a department marks its datasets and tables too. Restoring a parent clears the
markers for the entire scope.

Permanent deletion is a separate, explicit purge. The target must already be
soft-deleted; `--purge` permanently removes OpenMetadata, storage, and registry
rows. Review a dry run before approving it:

```bash
python3 -m src.schema_registry.delete --table pwd.vishwakarma.works --purge --dry-run
python3 -m src.schema_registry.delete --table pwd.vishwakarma.works --purge --yes
```

Both operations require the environment-specific dedicated
`<ENV>_OPENMETADATA_ADMIN_JWT_TOKEN` (for example,
`DEV_OPENMETADATA_ADMIN_JWT_TOKEN`).
The regular ingestion token is intentionally rejected. For S3/Wasabi,
`<ENV>_WASABI_DELETE_ACCESS_KEY_ID` and
`<ENV>_WASABI_DELETE_SECRET_ACCESS_KEY` are also required; they must belong
to a key permitted to delete the selected environment's objects. Local
filesystem storage does not need S3 credentials.

The command asks for environment confirmation before making changes. `--yes`
bypasses the prompt for approved automation. Every lifecycle operation is
recorded in `_lookups/deletions.csv` with the operator, environment, target,
counts, and status. Dedicated S3 deletion credentials are required only for
`--purge`.

---

## How it works

```
Department's file ──add──▶ Wasabi ──────────┐
                                            │
catalog.yaml (in git) ──────────────────────┤  "what should be in OpenMetadata"
                                            ▼
                                      sync command
                      read ─▶ check ─▶ store ─▶ publish to OpenMetadata
                                            │
                                            └──▶ backup bucket (automatic)
```

- **Wasabi** stores the files: what departments sent, every processed version, and the lists of departments, datasets and tables.
- **`catalog.yaml`** lists what should be in OpenMetadata and which file each table comes from. It's in git, so every change is reviewed.
- **`add`** uploads a file and writes its entry in `catalog.yaml`.
- **`sync`** makes Wasabi and OpenMetadata match `catalog.yaml`. Running it twice changes nothing.
- **Every run leaves an audit trail**: `add` keeps its original submission under `intake/add/` before validation; `sync` copies the exact source it processed to `raw/source/<ts>__<file>` (with its SHA-256 next to it), writes the diff to `<table>/diffs/<ts>.csv`, and appends a row to `_lookups/runs.csv`.

---

## Two ways in (only one reaches OpenMetadata)

Agriculture submits **one CSV holding several tables side by side**, so there
are two ways to turn it into one CSV per table. They deliberately coexist, but
they are not interchangeable:

| | `sync` + **`catalog.yaml`** | `preprocess_dataset` + **manifests** |
|---|---|---|
| What it reads | the department's submission in storage (`storage:inputs/...`) | the submission on disk at `datasets/<file>.csv` |
| Splits it with | `parsers/agriculture_parser.py`, at ingest time | `parsers/dept/Agriculture/preprocessors/` |
| Writes | storage + OpenMetadata | per-table CSVs under `data_services/source/` and a manifest in `configs/` |
| Read by | **`sync`** — the path that reaches OpenMetadata | `batch` (`MANIFEST_FILE=configs/<dataset>_manifest.csv python3 -m src.schema_registry.batch`) |

**`catalog.yaml` is the source of truth.** `sync` reads only it, so any table
that is not listed there is invisible to `sync` and to a rebuild — a manifest
row on its own does nothing for the catalog. The preprocessed CSVs under
`data_services/source/` and the `configs/*_manifest.csv` files are the dev-time
convenience for running many tables through `batch` without uploading anything;
they are committed so the pipeline can be exercised from a clone.

**The raw submissions are not committed.** `preprocess_dataset` points at
`datasets/*.csv` — the department's original multi-table workbooks — which are
deliberately left out of the repo (raw department data, and large). To run it,
drop the file at the path named in
`src/schema_registry/parsers/dept/Agriculture/preprocessors/registry.py`
(`PREPROCESSOR_CONFIG[<dataset>]["input_file"]`) and re-run. `sync` needs no
local copy at all: it reads the submission from storage.

---

## First-time setup

```bash
cd data_services
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in .env -- each setting has a comment
```

- **Never commit `.env`.** It holds keys and tokens.
- **OpenMetadata token:** in that server's UI, go to Settings → Bots → ingestion-bot and copy the token into `.env`. Without a token, commands still save files but don't publish.
- **Every new terminal:** `cd data_services && source .venv/bin/activate`

---

## Environments (local, development, production)

**The git branch you're on decides where everything goes.** Leave `ENVIRONMENT=` blank in `.env`.

| Git branch | Environment | Files go to (Wasabi) | OpenMetadata |
|---|---|---|---|
| any feature branch | `local` | your own Wasabi, folder `local/` | `LOCAL_OPENMETADATA_...` (your laptop) |
| `main` | `development` | company Wasabi, folder `dev/` | `DEV_OPENMETADATA_...` (BIPP2, 10.0.96.105; needs office network or VPN) |
| `production` | `production` | company Wasabi, folder `prod/` | `PROD_OPENMETADATA_...` (not set up yet) |

- Each branch can only use its own environment. Anything else is refused, so dev and production data only come from reviewed code.
- **`sync` enforces this a second time, at the point of the write.** Every command gets the rule from `load_env()`, but `sync()` also checks the branch it is running on before it reads anything: company Wasabi (`dev/` or `prod/`) only from the branch that owns it — `main` for `dev/`, `production` for `prod/`. That covers a direct `sync()` call built from `WASABI_BUCKET`/`WASABI_PREFIX` left over in the shell by an earlier `main` session, which nothing else would notice. `local/` is unrestricted: it is this branch's own account.
- If git can't tell the branch, it counts as a feature branch (`local`).
- Try things on a feature branch first. It writes only to `local/` and your laptop's OpenMetadata.
- `main` and `production` use the company Wasabi (`WASABI_...` in `.env`). **Feature branches never do:** they use your own Wasabi account from the `LOCAL_WASABI_...` lines (section 3b of `.env`), and stop with an error if those are blank.
- **In this project that "own account" is a local MinIO server** (`infrastructure/minio/`, buckets `sda-local` / `sda-local-backup`), so feature branches run the real S3 code path with zero company credentials in play — see `infrastructure/minio/README.md`. `LOCAL_ONLY=1` (`.env` section 3b) enforces it: local runs refuse any storage or OpenMetadata address that isn't this machine, so local data can never reach a shared server by a mistyped or copied host.
- **Going live:** merge `main` into `production`, check out `production`, then run `add`/`sync` there.
- **Every command that changes data asks first.** `add`, `sync`, `backup setup/copy/restore`, `inputs upload`, `inputs upload-batch` and the other writing commands show where they will write (environment, branch, Wasabi folder, OpenMetadata) and ask twice: type `yes`, then the environment's name. Anything else cancels with nothing changed. Read-only commands (`--dry-run`, `verify`, `inputs list`) don't ask. For scripts, add `--yes` to skip the questions.

---

## Adding a department's file

Do it the same way every time. Examples use PWD; replace the file, department, dataset and table with your own.

### Step 1: Run `add`, picking the one case that fits

| Your situation | Case |
|---|---|
| Department is already in `catalog.yaml`, one file = one table (also for an **updated** file) | A |
| Department is **not** in `catalog.yaml` yet | B |
| You also have a file with column descriptions/tags | C |
| One file contains a field dictionary, with or without table names | D |

**A: existing department**
```bash
python3 -m src.schema_registry.add samples/pwd_vishwakarma_full_raw_columns.txt \
    --department pwd --dataset vishwakarma --table vishwakarma_T
```

**B: new department.** Add its full name (first time only):
```bash
python3 -m src.schema_registry.add samples/cmsvy_applications.csv \
    --department samaj_kalyan --department-name "Department of Social Welfare" \
    --dataset cmsvy --table cmsvy_application
```

**C: with descriptions/tags.** Same as A or B, plus `--metadata`:
```bash
python3 -m src.schema_registry.add samples/pwd_vishwakarma_full_raw_columns.txt \
    --department pwd --dataset vishwakarma --table vishwakarma_T \
    --metadata samples/pwd_vishwakarma_metadata.csv
```

**D: one file contains field definitions.** `--field-dictionary` instead of `--table`:
```bash
python3 -m src.schema_registry.add samples/kanya_sumangla_field_dictionary.csv \
    --department samaj_kalyan --dataset cmsvy --field-dictionary
```
For the Irrigation format, which has no `Table Name` values, the dataset id is
used as the table id.
The shared field-dictionary parser also accepts optional `Classification`
and `Unit` columns. Do not include sample-value columns in the submitted
metadata file.

`add` fills tags only where the submission and the latest curated snapshot
have no tag. It prefers `ANTHROPIC_API_KEY`; otherwise configure
`TAG_GENERATION_CLI` as a JSON argument array. The command must return a JSON
object with a `columns` array; pass `{prompt}` as an argument or let the command
read the prompt from stdin. For example:

```dotenv
TAG_GENERATION_CLI=["copilot","-p","{prompt}"]
```

If neither model provider is configured, the shared deterministic tag rules
still apply and any fields they cannot classify are logged for manual review.
Tags must use the existing approved vocabulary; new taxonomy terms are not
created from model output. The original source and metadata submission are
archived byte-for-byte before enrichment. Run `sync` after reviewing the
catalog change to publish the final tags.

#### Irrigation source update handoff — 2026-11-05

**Implemented and deployed to development**
- The department supplied a new source with both `Name (Hindi)` and an English
  `Description` for all 18 fields. It is uploaded under the existing key
  `inputs/irrigation_dept/restoration_and_renovation_works/Monitoring_Management_System_Details(S17).csv`,
  so `catalog.yaml` is unchanged.
- `irrigation_parser.py` reads `Name (Hindi)` (or `Hindi Name`) into
  `name_hindi`; `Description` remains the business description. The header is
  optional, so older exports without it still parse and keep their
  descriptions.
- `field_dictionary_ingest.py` carries `name_hindi` through the split columns
  CSV; `curate.py` merges it and `publish.py` maps it to OpenMetadata
  `Column.displayName`.
- `publish.py` now also PATCHes each column's `description` explicitly.
  OpenMetadata 2.0.2's table PUT ignores a changed description on an existing
  column, so without this a corrected source description never reached the
  catalogue (verified live against local OpenMetadata 2.0.2).
- Tests cover the parser, a legacy file without `Name (Hindi)`, English
  descriptions, Hindi display names in the curated snapshot, and the
  description patch.

**Local verification (2026-11-05)**
- Uploaded the new source to local MinIO (`sda-local`), ran
  `sync --department irrigation_dept`, and verified all 18 columns:
  Hindi `displayName` on all 18, English descriptions on all 18, 17 FieldTags
  (`cropName` untagged), 4 MDSF levels (`gadhamuktiId`/`khand`/`status` =
  Internal, `cropName` = Public), 14 columns left unclassified, and dataset
  `DataSensitivity.CAT-3` with `datasetOwner=Irrigation Department`,
  `datasetType=Administrative`.

**Development deployment (2026-11-05)**
- Uploaded the same source to the dev Wasabi bucket under the existing key
  (`5744 bytes`, sha256 starting `43ad89d773e7`), then ran
  `sync --department irrigation_dept` on `main` after a clean dry run
  (`2 table(s), 0 failed`).
- Dev OpenMetadata verification matches local: 18 columns, a display name on
  every column (`ID` and `Status` stay English, the other 16 are Hindi),
  English descriptions on 18/18, 17 FieldTags (`cropName` untagged), 4 MDSF
  levels, 14 unclassified columns, and dataset `DataSensitivity.CAT-3` with
  `datasetOwner=Irrigation Department`, `datasetType=Administrative`.
- OpenMetadata warned that no user or team matched `Irrigation Department`, so
  the built-in Owners field stayed unset. Added the missing department as a
  **Group** team `Irrigation Department` (parent `Organization`) and republished
  the table without re-ingesting. The dataset's built-in **Owners** now lists
  that team, and the republish ran without the warning.
- The new team is configured exactly like the existing department teams
  (`Agriculture Department`, `Public Works Department (PWD)`,
  `Rural Development Department`): Group type under `Organization`, joinable,
  and no explicit members, owners, policies, default roles or domains. Dev
  OpenMetadata has no users in any department team, so no membership was added
  and the ownership rules currently see the team, not a list of people.

#### Irrigation expanded delivery — 2026-11-18

The department's second delivery adds 16 datasets (19 tables, 350 columns) to the
17 already catalogued. It is three workbooks:
`Monitoring_Management_System_Details.xlsx`, `Open_Access_Portals.xlsx` and
`Flood Bulletin (OA).xlsx`.

- `parsers/irrigation_xlsx.py` converts the workbooks into one Field Dictionary
  CSV per dataset. The dataset roster is the monitoring workbook's own `Index`
  sheet (`S17` is skipped: it is catalogued already). Both department layouts are
  mapped onto the parser's header spellings, and `Sample Value` is dropped
  because one contractor row contains a firm's name and street address.
- The monitoring sheets put the Hindi column label in a column headed
  `Description` and ship no English description at all. That header is renamed
  `Name (Hindi)` in the department's workbook, so the parser reads it as
  `name_hindi` (the OpenMetadata `displayName`). The pre-patch workbook and the
  one-off patch script are kept next to the delivery under
  `.source-backup-20261118/`.
- The English descriptions are drafted from metadata only (field name, Hindi
  label, format, allowed values, validations and the department's own remarks;
  never records), using the rules in `ai_metadata.py`. They live in
  `prepared/monitoring_descriptions.csv` next to the source, with a readable
  `monitoring_descriptions_review.md`. Terms the source does not define
  (`ppa`, `si4`, `Sup`/`Exe`/`Div`) say so in the description instead of being
  guessed.
- `irrigation_xlsx.py --descriptions <csv>` fills only blank descriptions, so a
  description the department supplies always wins, and
  `--require-descriptions` refuses to write a dataset that still has a gap
  instead of publishing a column without one.
- Every description, table name and field name is checked by
  `src/schema_registry/text_quality.py` before the CSV is written. A known
  misspelling (`Abtract`, `todate`), a word repeated in one sentence
  (`Proposed Potential Area proposed`), a copied `[cite: ...]` marker,
  Devanagari-only text, or a description that is just its label is an error;
  a US spelling where the house style is Indian English is a warning.
  `--strict-descriptions` refuses the dataset on an error instead of logging
  it, and `ai_metadata.py` gives agent drafts the same spelling/style rules.
- Verification ran locally (MinIO `sda-local`, OpenMetadata `:8585`) and then
  on dev (`up-sda-schema-registry/dev/`, OpenMetadata `10.0.96.105:8585`).
  Local: 273/273 monitoring columns carry a Hindi `displayName` and an English
  description, CAT-3 classification and `Irrigation Department` ownership; the
  app API returns the same columns and the dictionary download keeps its
  `column_name,data_type,description,tags,data_classification` shape. Dev
  read-back: 17 datasets, 20 tables, 368 columns, **0 columns missing a
  description, 0 missing a Hindi `displayName`**; `sync --department
  irrigation_dept` finished with 0 failures and backed up 184 files.

Other options: `--format csv|postgres_ddl` (normally guessed from the file name: `.csv` → csv, anything else → postgres_ddl), and `--schema <name>` if the table isn't in the `public` schema.

`add` uploads the file to Wasabi (`dev/inputs/<dept>/<dataset>/<file>`) and updates `catalog.yaml`. It prints what it did:
```
  - uploaded samples/pwd_vishwakarma_full_raw_columns.txt -> inputs/pwd/vishwakarma/pwd_vishwakarma_full_raw_columns.txt
  - added table pwd/vishwakarma/vishwakarma_T
```
If it says *"catalog.yaml already up to date"*, skip to step 4.

### Step 2: Fill in the dataset details

For a new dataset, `add` leaves these blank. Fill in what you know in `catalog.yaml`:
```yaml
      vishwakarma:
        display_name: "Application/system name"
        frontend_display_name: "Name shown on the website"
        category: CAT-3            # CAT-1 | CAT-2 | CAT-3 | CAT-4
        owner: PWD IT Cell
        steward: PWD data steward
        frequency: monthly
        timeline: 2019-2026
        api_available: N           # Y or N
        description: Works and tenders managed by PWD
```

### Step 3: Check, then commit and open a PR

```bash
python3 -m src.schema_registry.sync --dry-run
```
Every table should show `would ingest` or `unchanged`, with `0 failed`. Fix anything that `failed` first (see [When something fails](#when-something-fails)).

```bash
git add catalog.yaml
git commit -m "PWD: new vishwakarma file"
git push
```
Open the PR on GitHub and get it reviewed and merged.

### Step 4: After the merge, run sync

Nothing runs it automatically yet.
```bash
python3 -m src.schema_registry.sync                    # all departments
python3 -m src.schema_registry.sync --department pwd   # just one
```
All catalog tables are ingested in parallel with a bounded worker pool
(8 workers by default), regardless of department. New departments added to
`catalog.yaml` use the same path automatically. Change the limit for a large
or rate-limited environment with `--workers`, or set `SYNC_MAX_WORKERS` for
automation:
```bash
python3 -m src.schema_registry.sync --department pwd --workers 4
```
Each table still has its own storage lock and audit row, and publishing stays
after ingestion. Field-dictionary datasets and their tables also use bounded
parallelism across every department (defaults: 4 concurrent dictionary
datasets, sharing the table pool). For two or more eligible tables,
OpenMetadata table upserts use synchronous batches bounded to 25 tables and
4 MiB per request. Successful rows are read back and receive the existing
extension, tag, and description patches. `--publish-workers` controls bounded
preparation and readback work (default 4). Tune these limits with
`--field-dictionary-workers` and `--publish-workers`, or the corresponding
`SYNC_FIELD_DICTIONARY_WORKERS` and `SYNC_PUBLISH_WORKERS` environment
variables. Use lower limits if Wasabi or OpenMetadata is rate-limited; raising
them can help with network-bound workloads but should be benchmarked against
the target services.

Three things keep ingestion fast (measured 2026-11-30 on local MinIO, storage
only, all 9 departments / 225 tables: 109.3 s → 26.8 s, stored output identical):
- **Registry files are written once per run.** During sync's ingest phase,
  `lookups.batched()` queues every `datasets.csv` / `tables.csv` / `runs.csv`
  row and writes each file once at the end, under one lock, instead of a
  locked read-modify-write per table (which made workers queue behind each
  other). Rows are still merged under the lock against a fresh read, so
  carry-forward and cross-machine safety are unchanged; the batch is flushed
  even when ingestion fails. Publishing starts after the flush.
- **The OpenMetadata SDK is imported only when a run publishes** (~6 s), so
  `--dry-run` and storage-only runs don't pay for it.
- **The S3 client keeps up to 50 connections** (botocore's default is 10).
  Override with `S3_MAX_POOL_CONNECTIONS`.
- **The change check reads folder listings, not files.** Before ingesting,
  sync lists each department's `inputs/<dept>/` and `department/<dept>/`
  folders once and compares S3 fingerprints (single-part ETag = MD5): a table
  is skipped as unchanged only when its input file equals the newest archived
  copy (whose `.sha256` must exist). Anything else -- different or non-MD5
  ETags, local file paths, a backend without listings -- falls back to the
  original download + SHA-256 check, so a real change is never skipped. On Dev
  (2026-11-30, dry run): Horticulture 67.6 s → 14.2 s, 1,302 → 23 requests;
  all 9 departments 189.6 s → 108.7 s, identical verdicts for every table.
- **The OpenMetadata SDK loads in the background during a real upload.**
  After a 0.1 s reachability check (so a sync still refuses to start, with
  nothing written, when OpenMetadata is down), the SDK import (~6 s), client
  and custom-property setup run on a background thread while ingestion talks
  to Wasabi; publishing waits for it only when it gets there. If loading fails,
  storage is kept and every table is reported/recorded as `publish failed`, so
  the next sync (or `republish`) publishes it. Dry runs are unchanged.
- **Publishing writes the run log once.** Each table's publish outcome is
  collected and written to `runs.csv` in one locked update
  (`lookups.record_publish_outcomes`) instead of one locked read-modify-write
  per table, and registry reads during publishing use the per-run cache. Table
  data (curated snapshots) is still read from storage for every table.
  Measured on Dev (Irrigation, 20 tables, Dev Wasabi + local OpenMetadata,
  2026-11-30): full upload 157.4 s → 73.7 s, storage requests 726 → 436.
Stage timing log entries identify change checks, parsing, each S3 write, and
OpenMetadata preparation, bulk upsert, finalization, and total publish time.
**The bulk path is still experimental on `test/updasp-bulk-publish`: a local
OpenMetadata canary found that the live bulk response cannot yet be correlated
back to the submitted tables. Do not merge or run this version against
development until the response mapping and end-to-end canary pass.** See the
checkpoint under [For developers](#for-developers).
It prints a summary:
```
TABLE                          INGEST        PUBLISH        DETAIL
pwd.vishwakarma.vishwakarma_t  ingested      published      source file changed; 213 columns
```
- `unchanged`: same file as last time, so it isn't processed again. It's still published, in case the server was wiped.
- `failed`: the reason is in DETAIL. Other tables carry on, and the command exits with an error.
- Running all departments is fine: unchanged files are skipped.

### Step 5: Check in OpenMetadata

Open http://10.0.96.105:8585 and find the table under the department's service.

**For production:** merge `main` into the `production` branch, check it out, and repeat step 1 and step 4 there. The catalog is already right.

---

## Changing data later

### Columns

The department sends an updated file. Run `add` with the same names as before, then `sync`.

| Change in the file | What happens | Anything extra? |
|---|---|---|
| Same file again | Nothing changes in storage; it's republished as is | No |
| **New column** | Added, with automatic tags and classification | No |
| **Type, length or nullable changed** | Updated in OpenMetadata | No (check the dry run) |
| **Column removed** | `sync` **stops** for that table: `missing N column(s)`. This catches a partial file | If it's a real removal: add `allow_column_removal: true` to the table in `catalog.yaml` for **one** sync, then remove it |
| **Column renamed** | Counts as one removed plus one added | Same as removed. Its description and tags **don't** carry over |
| **Bad file** (unknown type, duplicate or empty column name, pasted `CREATE TABLE`) | Rejected, nothing saved | Fix the file |

### Column descriptions and tags

They come from a metadata file: `add … --metadata <file>`, then `sync`.
- A new value replaces the old one. The old sensitivity tag is removed in OpenMetadata.
- A **blank cell keeps** the old value; it never erases one.
- Column tags in OpenMetadata are set to exactly what the pipeline decided.

### Field tags are made by `add`, and only by `add`

Departments don't send field tags (`FieldTag.*`); we make them. **`add` fills every missing tag** in the file it stores, for every department and every file shape: single tables (`--table`, with or without `--metadata`), field dictionaries, and Labour's and Irrigation's dictionaries. Nobody has to trigger it.
- **`sync` never makes tags.** It publishes what the stored file and the previous snapshot say. So a file stored before tags were generated gets them only when it is **added again**. (One old exception, unchanged: Irrigation's parser still suggests a name-rule tag for a blank `Tags` cell when `sync` reads the file.)
- A tag a column already has is **never replaced**: one in the file, in the catalog's current file, or in the stored snapshots. To change one, put it in the file and `add` it.
- If the catalog's current file is missing from storage, `add` refuses ("restore it before adding this file"), because its tags may exist nowhere else. **Exception: a first upload.** A new department's `catalog.yaml` entry can be merged to `main` before its first upload to Dev, so the entry names a key that doesn't exist there yet. When nothing at all is stored for the dataset on that environment (no `inputs/` file, no `department/` snapshot), `add` treats it as a first upload and goes ahead. The `intake/` archive doesn't count, because `add` writes it first. Found 2026-12-17 with Animal Husbandry: the check (2026-12-10) is newer than Labour's first Dev upload.
- The tags come from the AI model when `ANTHROPIC_API_KEY` or `TAG_GENERATION_CLI` is set, otherwise from the shared privacy and naming rules (`ai_metadata.apply_rules`). If the model fails or gives an unusable answer, the rules still run and a warning says so.
- A column nothing can tag stays blank and is named in a warning (`... left these fields untagged: ...`). Tag it by hand in the file and `add` it again.
- The code is in `src/schema_registry/tagging.py`.

### Dataset details (category, owner, steward, frequency, timeline, api_available, description)

Edit them in `catalog.yaml` → PR → merge → `sync`. No new file or `add` needed.
- Set dataset `display_name` to the application/system name and table `display_name` to the inventory's dataset name. `frontend_display_name` is the dataset's name as the website should show it; it is published as its own custom property (`frontendDisplayName`) on the Database and never changes `display_name` in OpenMetadata. Every dataset in `catalog.yaml` has one (a test checks this). The catalog keys and table names remain stable IDs used by storage and table references.
- **Field-dictionary datasets** can't put `display_name` on a table, because their tables come from the file. Instead:
  - a dataset with **one** table gives that table its own `display_name` automatically;
  - a dataset with **several** tables lists them, by table id, under `table_display_names` (an unlisted one has no display name):
    ```yaml
          mgnrega:
            display_name: "MGNREGA"
            field_dictionary: storage:inputs/rural_development_department/mgnrega/mgnrega_field_dictionary.csv
            table_display_names:
              category_wise_workers: "Category-wise Workers"
              employment_generated: "Employment Generated"
    ```
  - `sync` applies these even when the file is unchanged, and reports a `table_display_names` key that matches no table in the file as `failed`, so a typo shows up.
- **Deleting a value in `catalog.yaml` clears it** in OpenMetadata. The catalog is the truth — but read [Blank fields in `catalog.yaml` are cleared, not kept](#blank-fields-in-catalogyaml-are-cleared-not-kept) first: a blank also wipes a value that only exists in storage.
- **`category` is optional.** Leave it blank until the governance meeting answers: a blank value just means the Database entity carries no CAT tag. When it is set, only `CAT-1`..`CAT-4` are accepted — an unknown value is rejected rather than published as a new tag.
- **`category` must be at least as high as the most sensitive column** (e.g. not CAT-1 when a phone-number column is CAT-3), or publishing is refused. Only if those columns are removed before sharing, add `allow_category_below_columns: true` to the dataset.

### Rules

- **Don't edit data in the OpenMetadata UI.** The next `sync` overwrites it. Change the file or `catalog.yaml` instead.
- **Every change goes through `catalog.yaml` and a PR**, so we know what's on the server and who changed it.
- **Departments' files stay out of git.** They live in storage: the company Wasabi on `main`/`production`, your local MinIO on feature branches (`infrastructure/minio/`). The git-ignored `data_services/storage/` folder is only a restore point.
- Old versions are never lost: Wasabi keeps every snapshot, and OpenMetadata keeps its own version history.

---

## Blank fields in `catalog.yaml` are cleared, not kept

**This is the one thing here that can destroy another team's data and exit `0` doing it.** Read this before deleting a line from `catalog.yaml`, and before running `sync` without `--department`.

### The issue

Two functions write a dataset's fields into `_lookups/datasets.csv`, and they read a blank in exactly opposite ways:

| Called by | Function | A blank field means |
|---|---|---|
| `add`, `batch`, `pipeline` | `upsert_dataset()` | **"not supplied"** — keep whatever is already stored |
| **`sync`** | `set_dataset_fields()` | **"cleared"** — empty the stored value |

`sync` uses the second one deliberately: `catalog.yaml` is reviewed in git, so it *is* the truth, and a field deleted there should disappear from storage too. That reasoning holds **only as long as the catalog is the sole place a value can come from.**

It isn't. Storage can hold values the catalog has never recorded — an `owner` another team set out of band, or one written by a `batch` CSV from before the dataset had a catalog entry. In that case the catalog's blank does not mean *"we decided to clear this"*, it means *"nobody wrote this down yet"* — and `sync` cannot tell the two apart.

### What `sync` does with a blank

`set_dataset_fields()` rebuilds the row from the catalog and replaces the stored one. It never merges:

```python
new_row.update({field: (fields.get(field) or "") for field in DATASET_FIELDS})
_upsert(storage, DATASETS_PATH, "dataset_id", dataset_id, lambda _: new_row)
```

That `lambda _: new_row` is the whole problem: the existing row is discarded, not consulted. Compare `upsert_dataset()`, which keeps it — `"owner": owner or existing.get("owner", "")`.

All seven dataset fields behave this way:

```
category   api_available   owner   steward   frequency   timeline   dataset_description
```

### The implications

Measured against a throwaway local store, so this is observed rather than inferred:

```
1. after their write   owner=[Public Works Department (PWD)]
2. after a bare sync   owner=[]
```

Nothing in that run looks wrong. `sync` exits `0`, the summary says `0 failed`, and the audit row is normal. The only trace is one log line — `Dataset fields set from catalog: pwd.vishwakarma` — identical in form to a legitimate update.

### What breaks as a result

| Issue | Why |
|---|---|
| **Ownership silently vanishes** | The Database's built-in **Owners** field is filled from `owner`. Once cleared, ownership-based access rules, "my assets" filters and ownership reports stop applying to that dataset. |
| **Another team's work is lost** | An out-of-band value existed only in storage. `catalog.yaml` never recorded it, so there is nothing in git to restore from. |
| **The damage stays invisible** | `sync` reports success. You learn about it from a user who lost access, or from a diff of `_lookups/datasets.csv` — never from the run itself. |
| **The obvious repair doesn't hold** | Retyping the value in the OpenMetadata UI is undone by the next `sync`. The catalog is the only durable place for it. |
| **It recurs** | Every later sync clears it again, until the value is written into `catalog.yaml`. |

Wasabi keeps every version for 90 days and the backup bucket keeps the newest copy forever, so the old `_lookups/datasets.csv` can be brought back. That is a rescue, not a workflow.

### How to avoid it

- **Scope every `sync`.** The department filter is applied before anything is written, so other departments are never in scope:
  ```
  sync --department agri_dept   ✅ never reaches pwd
  sync                          ⚠️ every dataset in the catalog
  ```
- **Never set a dataset field out of band.** If a value must change, change it in `catalog.yaml` through a PR. A value living only in storage has a countdown on it.
- **Reconcile before the first bare `sync` in a new environment.** Diff storage against the catalog, and record any value storage holds that the catalog does not — as a deliberate entry, not a blank.
- **A dry run will not warn you.** Dataset fields are written only `if not dry_run` (`sync.py`), so `--dry-run` always looks clean here. It says nothing about a wipe that a real run would perform.
- **If you didn't put a value in the catalog, assume it isn't there.** The catalog's blank is authoritative — that is the design, and it is also the hazard.

---

## Backups

Three protections, so a mistake, a leaked key, or a lost bucket can't destroy the departments' files:

| Protection | What it does |
|---|---|
| **Version history** (main bucket) | An overwritten or deleted file can be brought back for 90 days |
| **Pipeline user** (the key in `.env`) | Can read, write and delete normally, but **never permanently delete**: no erasing old versions, no deleting buckets |
| **Backup bucket** (another region, `eu-central-1`, with Object Lock) | A second copy. **Nobody can delete** a file in it for 90 days, not even the admin. The newest copy of every file is kept forever |

**It's automatic.** With `WASABI_BACKUP_BUCKET` set in `.env`, `add` copies the complete raw submission to the backup after required-column/schema validation, then copies validated inputs after a successful add. `sync` copies its changes after it runs. Nothing in the backup is ever deleted. If the raw backup fails, `add` stops before changing the catalog or inputs; the primary archive remains for retry.

### One-time setup

Only once per Wasabi account, by whoever has the admin key. Takes 1–3 minutes, because Wasabi answers slowly.

```bash
# 1. In .env:  WASABI_BACKUP_BUCKET=pwd-schema-registry-backup   WASABI_BACKUP_REGION=eu-central-1
# 2. See what it will do (changes nothing):
python3 -m src.storage.backup setup --pipeline-user sda-pipeline --dry-run
# 3. Do it, and make a key for the pipeline user:
python3 -m src.storage.backup setup --pipeline-user sda-pipeline --create-key
# 4. Put the printed key in .env (WASABI_ACCESS_KEY_ID / WASABI_SECRET_ACCESS_KEY).
#    It's shown only once. Keep the admin key out of .env.
# 5. First full copy, then check it:
python3 -m src.storage.backup copy --all
python3 -m src.storage.backup verify --all
```
- Running `setup` again is safe: it only does what's missing and prints `already` for the rest.
- If the admin key isn't in `.env`, put it in front: `WASABI_ADMIN_ACCESS_KEY_ID=... WASABI_ADMIN_SECRET_ACCESS_KEY=... python3 -m src.storage.backup setup ...`
- Wasabi's own "bucket replication" isn't used: trial accounts can't turn it on, and this works on every plan.

### Backup commands

| I want to... | Command |
|---|---|
| Check the backup is complete and identical (monthly) | `python3 -m src.storage.backup verify` |
| Catch up after a failed backup | `python3 -m src.storage.backup copy` |
| See what a restore would bring back | `python3 -m src.storage.backup restore --dry-run` |
| Prove the backup can really be read (restore drill, quarterly) | `python3 -m src.storage.backup drill` (random sample, read-only; `--sample N`, `--all`) |
| Bring back missing files | `python3 -m src.storage.backup restore`, then `sync` |
| Also replace files that differ | `python3 -m src.storage.backup restore --overwrite` |

These cover this environment's folder (`local/`, `dev/` or `prod/`). Add `--all` for the whole bucket.

**Weekly automatic check.** `.github/workflows/backup-verify.yml` runs `verify --all` and a 20-file `drill` every Monday and goes red (GitHub emails watchers) if anything is missing, different or unreadable. It needs the `WASABI_*` repository secrets listed at the top of that file (use the pipeline user's key); without them it skips itself.

**Billing alert (one-time, Wasabi console, no code).** Account owner: Wasabi console → *Billing* → set a usage/spend alert (for example at 70 % of the plan's storage) so growth never surprises anyone. Then glance at the bucket sizes once a month.

In the Wasabi console, the backup is its own bucket (`pwd-schema-registry-backup`, Frankfurt), with the same folders as the main one.

---

## Restoring

| What was lost | What to do |
|---|---|
| **OpenMetadata** (server wiped or new) | `python3 -m src.schema_registry.sync --publish-only` (quick: republish what's in Wasabi), or plain `sync` (full: from `catalog.yaml`) |
| **One file** deleted or overwritten by mistake | Wasabi console → the bucket → turn on "Show Versions" → restore the older version |
| **Many files or a whole folder** in Wasabi | `python3 -m src.storage.backup restore`, then `sync` |

All of these are safe to run more than once.

---

## Publish to OpenMetadata

`openmetadata/publish.py` pushes a table's latest curated snapshot as a
Table entity via the `openmetadata-ingestion` SDK (pin it to match the
running server's version). One function, `publish_table(client, storage,
table_id)`, does the Service → Database → Schema → Table create-or-update.

**Mapping**: department → service, dataset → database, `schema_name` →
schema, `table_name` → table. Columns come from the curated CSV's
`data_type` (unrecognized types fail loudly, never guessed), and gets a
`readable_type` label derived from it (Numeric / Text / Date & Time) so the
catalog reads plainly to non-technical users. All numeric SQL types share the
`Numeric` display label; their exact SQL types, precision, and scale remain in
the schema metadata. Each
column's `tag`/`glossary_term` are pushed as TagLabels — `tag` under a
`FieldTag` Classification, `glossary_term` under a `BusinessGlossary` —
created on first use, reused after. The column's MDSF `classification`
level is **not** a tag: it goes to the column's own `classification` custom
property (a free-text Custom Property on OpenMetadata's `tableColumn` type,
registered by `setup_custom_properties.py`, which `sync` runs on every
connect), so it never shows as a second "Financial"/"PII" chip next to the
FieldTag of the same name. In the API it is
`columns[].extension.classification`. Publish rejects a level outside the 7
MDSF levels (or a `CAT-<n>` value) itself, because OpenMetadata does not
check column custom-property values. Tables published before 2026-12-11
keep their old `MDSF.*` column tags until their next publish, which removes
them (other teams' departments, e.g. `pwd`, switch when their owners
republish). The website (`apps/web`) still reads column tags only — see the
hand-off list in
`docs/superpowers/specs/2026-12-11-column-classification-attribute-design.md`. `readable_type` becomes the column's built-in
`dataTypeDisplay` (`Numeric` for every numeric SQL type); `unit` (for example
`₹`/`Rs` → `INR`, `$` → `USD`) stays in `extraMetadata` for machine use and
does not alter the type returned to API consumers. Units are only accepted on
numeric columns.
The dataset's own `category` (CAT-1..CAT-4,
validated against the MDSF vocabulary — an unknown one is rejected rather
than published as a new tag) and `dataset_description` are pushed the same
way, one level up, onto the Database entity. A resolved `owner` (an
OpenMetadata user or team, matched by name or email) also lands in the
Database's built-in **Owners** field, so ownership-based access rules and
"my assets" filters apply; an unresolvable one is a warning, not a failure.
A matching team must be of type **Group**: OpenMetadata rejects
Department/Division/BusinessUnit teams as owners, so those are skipped with a
warning instead of failing the publish. To fix an unmatched department owner,
create a **Group** team whose name (or email) is exactly the `owner` value in
`_lookups/datasets.csv` — for example `Irrigation Department` — under the
`Organization` team, then republish (or run `sync` again). Ownership-based
access rules and "my assets" filters only see the built-in Owners field.

**Re-running is safe** — the service and schema are reused; the database
and table are always create-or-update, so a later-confirmed `category`/
`dataset_description` actually lands, and removed columns are actually
removed in OpenMetadata too.

When a display-type mapping changes, use `backfill_readable` to write updated
curated snapshots and publish them. Review a dry run first; `--recreate`
backs up and recreates only OpenMetadata tables whose stored display label is
stale:
```bash
python3 -m src.schema_registry.backfill_readable --dry-run
python3 -m src.schema_registry.backfill_readable --publish --recreate
```
Run this on the branch for the target environment (`main` for development).

**Standalone republish** (no re-ingest):
```bash
OPENMETADATA_JWT_TOKEN=<token> OPENMETADATA_HOST_PORT=http://localhost:8585/api \
TABLE_ID=pwd.vishwakarma.vishwakarma_t python3 -m src.schema_registry.openmetadata.publish
```

**One-time per OpenMetadata instance**: `api_available`/`owner`/`frequency`/`timeline` ride on OpenMetadata Custom Properties, which must be registered before they'll show up:
```bash
OPENMETADATA_JWT_TOKEN=<token> python3 -m src.schema_registry.openmetadata.setup_custom_properties
```

## Tests

```bash
python3 -m pytest tests/
```
Covers parsers, curation/tagging, lookup dedup, concurrency, and the full pipeline/batch/publish flow end to end.

### Moto vs real MinIO

- `tests/test_s3_storage.py` uses Moto's in-memory S3. It is fast and runs
  everywhere; it covers the storage API, the lock, and the full pipeline.
- `tests/test_s3_minio_integration.py` is **opt-in** and talks to a real
  S3-compatible server. It proves what Moto cannot: `If-None-Match` /
  `If-Match` are enforced, so the cross-machine lock really is exclusive, and
  concurrent read-modify-write updates of one lookup CSV lose no rows. It is
  skipped with an explanatory `-rs` reason unless the settings below are
  supplied.
- The two CLI tests at the end of `tests/test_batch.py` also need a reachable
  MinIO. They skip (again with a reason under `-rs`) when it is not running.

Start the local MinIO stack and create its buckets once:

```bash
docker compose -f infrastructure/minio/docker-compose.yml up -d
python3 infrastructure/minio/init_buckets.py
```

Run the integration tests against it (the same disposable local credentials
the stack uses):

```bash
export SDA_MINIO_INTEGRATION=1
export SDA_MINIO_ENDPOINT=http://127.0.0.1:9000
export SDA_MINIO_BUCKET=sda-local
export SDA_MINIO_REGION=us-east-1
export SDA_MINIO_ACCESS_KEY_ID=minioadmin
export SDA_MINIO_SECRET_ACCESS_KEY=minioadmin

python3 -m pytest tests/test_s3_minio_integration.py -q -rs

# optional bounded stress run: repeat the concurrent-lookup case 50 times
SDA_MINIO_STRESS_ROUNDS=50 python3 -m pytest tests/test_s3_minio_integration.py -q -rs
```

Use `127.0.0.1` rather than `localhost` on Windows: Docker Desktop's IPv6
path can add roughly 20 seconds to each new S3 connection.

Test objects live under a unique `tests/minio-integration/<label>-<uuid>/`
prefix and are deleted in a `finally` block. CI starts a pinned MinIO service
container for the `data_services` job and sets the same `SDA_MINIO_*` values on
the test step; it uses no Wasabi or OpenMetadata credentials.

The S3 storage tests use `moto[s3]==5.2.3`. This pin avoids a CI flake seen
with Moto 5.2.5 in the concurrent-registration test
(`ValueError: I/O operation on closed file`). Check Moto's latest stable release
every Monday, but consider only alternate patches from the current pin (the
first candidate after 5.2.3 is 5.2.7; 5.2.5 is known bad). Before changing the
pin, run the focused S3 tests and then the full suite:

```bash
python3 -m pytest tests/test_s3_storage.py -q
python3 -m pytest -q
```

Record each Monday check and any pin change in the repository's progress log.

---

## When something fails

Every command ends with either `Finished (ok)` or a short box like this:
```
------------------------------------------------------------------------------
ERROR: Can't reach the OpenMetadata server (http://10.0.96.105:8585/api).
What to do: ... For BIPP2 (development) you need the office network or VPN ...
Log file: logs/sync_20261007_164556.log
------------------------------------------------------------------------------
```
- Every run writes a log file in `data_services/logs/` (not in git), with the full technical details if it failed. **To get help, send that file.**
- Fix the cause; don't bypass the check.

| Error says | What to do |
|---|---|
| `not found in storage -- upload it first` | Run `add` for that file on this branch (e.g. added on `main` but not yet on `production`) |
| `isn't in catalog.yaml yet -- add --department-name` | New department: add `--department-name "..."` |
| `unknown key(s)` / `must be CAT-1 ... CAT-4` | Fix that line in `catalog.yaml` |
| `this run is missing N column(s)` | Partial file: ask for the full one. Real removal: `allow_column_removal: true` for one sync |
| `schema rejected ... unrecognized data type(s)` | If it's a real Postgres type, add it to `KNOWN_POSTGRES_TYPES` (`curate.py`) and `_TYPE_MAP` (`openmetadata/publish.py`); otherwise fix the file |
| `schema rejected ... duplicate column name(s)` / `have no name` | Fix the department's file |
| `full CREATE TABLE statement` / `table-level constraint` | Keep only the column lines |
| `Unknown category '...'` | `category:` must be `CAT-1`..`CAT-4`, or left blank — fix that line in `catalog.yaml` |
| `name(s) matching no column` (warning) | Typo in the metadata file; those rows were ignored |
| `Unrecognized Format value` (field dictionary) | Add a rule to `FORMAT_TYPE_RULES` in `field_dictionary_parser.py` |
| `ENVIRONMENT=... isn't allowed on branch '...'` | Each branch runs one environment: feature → local, `main` → development, `production` → production. Leave `ENVIRONMENT` blank in `.env`, or switch branch |
| `LOCAL_ONLY=1 refuses ...` | A `LOCAL_WASABI_...` / `LOCAL_OPENMETADATA_...` address points off this machine. Fix the address (local = MinIO on `localhost:9000` + local OpenMetadata), or delete `LOCAL_ONLY=1` from `.env` if you really mean to send local data to a remote server |
| `Couldn't lock ... held by` | Someone else is running sync. Wait; a dead run's lock frees itself after 15 minutes |
| `Can't reach the OpenMetadata server` | BIPP2 needs the office network or VPN; local needs `docker compose up -d` |
| `401` from OpenMetadata | Token expired: put a new one in `.env` |
| Wasabi `AccessDenied` / `InvalidAccessKeyId` | Check the Wasabi keys in `.env` |
| `Backup to '...' failed` | Your data is saved; run `python3 -m src.storage.backup copy` later |
| `No backup bucket set` (warning) | Set `WASABI_BACKUP_BUCKET` in `.env` (see [Backups](#backups)) |
| `already exists without Object Lock` | Use a new name for `WASABI_BACKUP_BUCKET` and run `setup` again |

---

## Reference

### Other commands

| I want to... | Command |
|---|---|
| See uploaded files | `python3 -m src.schema_registry.inputs list` |
| Upload a file without touching the catalog | `python3 -m src.schema_registry.inputs upload <file> inputs/<dept>/<dataset>/<file>` |
| Upload several files with one CLI startup | `python3 -m src.schema_registry.inputs upload-batch <manifest.csv> [--workers N]` |
| Try one table without the catalog | `DEPARTMENT=pwd DATASET=vishwakarma TABLE_NAME=vishwakarma_T SOURCE_FILE=samples/x.txt SOURCE_FORMAT=postgres_ddl python3 -m src.schema_registry.pipeline` (add `DEPARTMENT_NAME="..."` the first time) |
| Republish one table | `TABLE_ID=pwd.vishwakarma.vishwakarma_t python3 -m src.schema_registry.openmetadata.publish` |
| Batch many tables from a manifest CSV | `MANIFEST_FILE=manifest.csv python3 -m src.schema_registry.batch` (add `OPENMETADATA_JWT_TOKEN` to publish each) |
| Republish everything that never reached OpenMetadata | `python3 -m src.schema_registry.republish` (reads `_lookups/runs.csv`; exit 1 if any still fail) |
| Backfill readable types into existing curated snapshots | `python3 -m src.schema_registry.backfill_readable [--dry-run] [--department <id>] [--exclude <table_id>] [--publish]` |
| Readable type not showing in OpenMetadata | Add `--recreate` (with `--publish`): backs the entity up under `_lookups/om_recreate_backups/`, hard-deletes and republishes only tables whose stored `dataTypeDisplay` is stale |
| Remove a (renamed/orphaned) table from OpenMetadata + the registry | `TABLE_ID=<id> python3 -m src.schema_registry.openmetadata.delete_table` (re-ingesting the id later brings it back) |
| See who ran what, and whether it published | `storage/_lookups/runs.csv` (one row per run, including failed ones) |
| Run all tests | `python3 -m pytest tests/` |
| Start OpenMetadata on your laptop | `cd ../infrastructure/openmetadata && docker compose up -d`, then http://localhost:8585 |

`SOURCE_FILE` and metadata files can be a path on your laptop or `storage:<key>` for a file in storage.
The batch-upload manifest has `local_path,storage_key` columns; relative local
paths are resolved from the manifest's directory, and all rows are validated
before the first upload. Uploads run concurrently (8 workers by default);
use `--workers` or `UPLOAD_MAX_WORKERS` to tune concurrency for the network
and file sizes.

### Environment variables for the direct commands

The `pipeline` / `batch` / `publish` / `republish` commands read their
arguments from the environment (the `add` + `sync` flow above doesn't need
these):

| Key | Required? | Notes |
|---|---|---|
| `OPENMETADATA_JWT_TOKEN` | only when publishing | Settings → Bots → ingestion-bot → generate a token (never an admin session token: those expire in ~1hr and carry full admin rights) |
| `DEPARTMENT` | yes | must already be registered |
| `DATASET` | yes | auto-creates on first use |
| `TABLE_NAME` | yes | |
| `SOURCE_FILE` | yes | |
| `SOURCE_FORMAT` | yes | `postgres_ddl` or `csv` |
| `WASABI_BUCKET` | no | filled automatically: `LOCAL_WASABI_BUCKET` (local MinIO on feature branches), the company bucket on `main`/`production` (which needs it in `.env`) |
| `CATEGORY`/`API_AVAILABLE`/`OWNER`/`FREQUENCY`/`TIMELINE`/`DATASET_DESCRIPTION` | no | dataset-level fields — type a real value only once you have it; blank/omitted carries forward whatever was last set, so these rarely need touching after the first time |
### Where files are stored

Same layout in each Wasabi folder (`local/`, `dev/`, `prod/`) and in the backup bucket (without `_locks/`):

```
inputs/<dept>/<dataset>/<file>                      files uploaded with `add`
_lookups/departments.csv, datasets.csv, tables.csv   lists of departments, datasets, tables; runs.csv = one row per run (with publish_status)
department/<dept>/<dataset>/<table>/
    raw/source/<time>__<file>                        the exact file used, + .sha256
    raw/schemas/<time>.csv                           columns as read from the file
    curated/schemas/<time>.csv                       + descriptions, tags, classification, readable type, unit
    diffs/<time>.csv                                 what this run added/removed/changed vs the previous snapshot
department/<dept>/<dataset>/_source/                 a multi-table field dictionary
_locks/                                              stops two people writing at once
```

Every run adds new files with the time in the name, so the full history stays. OpenMetadata always gets the newest.

### How it looks in OpenMetadata

| Ours | In OpenMetadata |
|---|---|
| Department (`pwd`) | Database service. Its name is the id (`pwd`); the full department name from the catalog is shown as its display name |
| Dataset (`vishwakarma`) | Database: `display_name` as its display name; description, category tag, and owner / steward / frequency / timeline / API / `frontendDisplayName` as custom properties |
| `schema:` (default `public`) | Schema |
| Table | Table: columns with a plain-language type (`dataTypeDisplay`, e.g. `Numeric`), descriptions, plus an `extraMetadata` custom property: JSON with the column details not shown elsewhere (nullable, default, scale, unit, ...) and the curated file it came from, kept for later use |
| Column tags | `FieldTag` (Financial, Geospatial, ...), `DataSensitivity` (CAT-1 to CAT-4), `BusinessGlossary` terms |

- Columns whose names look like personal data (Aadhaar, PAN, mobile, email, ...) get CAT-3 automatically, unless the metadata file says otherwise.
- `sync` also does the one-time OpenMetadata setup (custom properties) on its own.

### Known limits

- Renaming or removing a table leaves the old one in OpenMetadata: `TABLE_ID=<id> python3 -m src.schema_registry.openmetadata.delete_table` removes it there and marks the registry row deleted (re-ingesting the id brings it back).
- A renamed column needs `allow_column_removal`, and its description doesn't carry over.
- OpenMetadata 2.0.2 ignores a changed `dataTypeDisplay` on an existing column whose type is unchanged; `backfill_readable --publish --recreate` hard-deletes and republishes the table (with a backup in storage) to make a later readable type visible.
- It also ignores a changed `displayName` (Hindi name) on an existing column, so `publish.py` PATCHes it, only when it differs from the stored one. Dev's bot policy (`DisplayName-Deny`) may refuse that edit: the publish then warns and sets everything else.
- Columns marked `active: false` are still published.
- Personal-data detection misses many names (e.g. `bride_name`, `groom_dob`, `account_no`). Check sensitive tables by hand.
- Numeric precision/scale (e.g. `numeric(10,2)`) is kept in the curated file for Postgres column lists only, and isn't sent to OpenMetadata.
- Each locked write to Wasabi takes about 3 seconds, so a big sync takes a few minutes.
- `vishwakarma_T` is a temporary table name (PWD's file had none). Change it in `catalog.yaml` once PWD confirms it.
- `source_format="csv"` won't guess semantically-inverted columns (e.g. `Required` vs `Nullable`) — add a mapping in `parsers/csv_schema_parser.py` if needed.
- `publish_table()` ignores the curated `active` flag — a column marked inactive still gets published like any other.
- OpenMetadata's PUT merges tags/extension instead of replacing them by default — so does a Table's PUT, one level down, for each column's tags. Both are patched explicitly after the upsert (JSON-Patch `replace` on the Database's `tags`/`extension`/`owners`; one Table patch uses `add` for its extension, column tags, column `classification` extension, and answered descriptions), which is what makes a cleared `category`, custom property or column `tag`/`classification` actually clear instead of staying stuck.
- The run log (`_lookups/runs.csv`) is a flat CSV, not a queryable store — one row per run is enough for "what happened and is it in OpenMetadata?", but cross-run analytics would want a real table (and `_lookups/*.csv`'s file locking only covers single-machine runs).

---

## For developers

| Code | What it does |
|---|---|
| `src/schema_registry/add.py` | `add`: upload + catalog entry |
| `src/schema_registry/sync.py` | `sync` |
| `src/schema_registry/catalog.py` | Reads and checks `catalog.yaml` |
| `src/schema_registry/pipeline.py` | One table: read → check → store (`run()`) |
| `src/schema_registry/inputs.py` | Upload/list files, read `storage:` files, archive originals |
| `src/schema_registry/parsers/` | Readers for Postgres column lists, CSV, field dictionaries |
| `src/schema_registry/curate.py` | Checks types and names, adds automatic tags and classification |
| `src/schema_registry/openmetadata/publish.py` | Single-table and bounded bulk publishing to OpenMetadata |
| `src/schema_registry/registry/` | Department/dataset/table lists, and folder layout |
| `src/storage/` | Wasabi storage, plus locking |
| `src/storage/backup.py` | Backup bucket: setup, copy, verify, restore |
| `src/utils/config.py` | Reads `.env`, picks the environment from the git branch |
| `src/utils/cli.py` | The error box and log file for every command |

**Which parser reads which file** is decided in one place: `parse_source()` in `pipeline.py`. Most departments use the shared parser for their `format:` (`postgres_ddl` or `csv`); `agri_dept` has its own (`parsers/agriculture_parser.py`), which picks its table's block out of a one-file-many-tables submission and falls back to the shared parser for anything else.

**A department sends a file in a new layout?**
1. Write `parsers/<dept>_parser.py` with `parse_table(text, table_name)` returning the usual column fields (`name`, `data_type`, `length`, `scale`, `nullable`, `default`).
2. Add a branch for that department in `parse_source()` (see its docstring).
3. Add a test with a real example file.

If one file holds several tables, list each table in `catalog.yaml` with the **same** `source:`, and let the parser pick out each table by name.

### Bulk-publish test checkpoint — 2026-11-25

The temporary branch is `test/updasp-bulk-publish`. Nothing has been
committed, pushed, or written to shared development.

**Implemented:** a synchronous SDK bulk-upsert path with 25-table / 4-MiB
request bounds; `sync` uses it when multiple tables are eligible. It retains
per-table outcomes and preserves the extension, tag, and description patches.
Stage timings were added for change checks, parsing, S3 writes, and
OpenMetadata preparation/upsert/finalization. Field dictionaries now pass an
optional `Classification` column through the existing curation checks.

**UPDASP metadata-only check:** the workbook metadata sheet parsed as one
26-column table; all 26 classifications and mandatory values were accepted,
with no format fallbacks. The `Sample Value` column and separate data sheet
were excluded.

**Validation:** the full test suite reported 711 passed and 2 skipped before
the final response-string adjustment; the publisher/sync focused suites then
reported 76 passed. A local-only 16-worker canary generated 16 baseline and
16 batched schema copies from the UPDASP metadata. The OpenMetadata request
completed, but its per-row result request shape did not match the current
correlator. No table readback or metadata patch was verified, so this is not a
successful publish benchmark and there is no speedup conclusion. The local
test service and isolated S3 prefix were verified cleaned afterward.

**Observed timings are diagnostic only:** preparation took 41.254 seconds for
25 tables and 4.068 seconds for 7; the bulk calls took 2.571 seconds
(172,636-byte request) and 0.498 seconds (48,356-byte request). One initial
185,176-byte local MinIO write took 21.084 seconds; treat that as a possible
cold-start anomaly, not steady-state S3 performance. The run stopped before
the baseline-vs-bulk comparison could finish.

**Correlator fixed and verified live — 2026-11-26:** item 1 below is done.
A 3-table throwaway department (`bulk_canary_tmp`, deleted afterward) was
published against a real local OpenMetadata 2.0.2 via a direct
`client.bulk_create_or_update_tables()` call to capture the actual
`BulkOperationResult` shape:
- A **successful** row's `Response.request` is the persisted table's own
  fully qualified name as a **plain string** (e.g.
  `"bulk_canary_tmp.probe.public.t0"`) — not JSON, and not an echo of the
  submitted request. The old correlator's `json.loads(request)` raised
  `JSONDecodeError` on this and returned `None`, so every successful row
  silently failed to correlate — this was the whole bug.
- A **failed** row's `Response.request` is the submitted `CreateTableRequest`
  as a **plain dict** with bare `name` (unqualified) and `databaseSchema`
  (fqn) strings — confirmed by forcing one row to reference a schema that
  was never created (`"Entity not found: databaseSchema ..."`, status 400).
- `_bulk_response_fqn()` in `publish.py` now branches on `isinstance(request,
  str)`: a string is used as the fqn directly; a dict is rebuilt into
  `databaseSchema.name` as before. `tests/test_openmetadata_publish.py` and
  `tests/test_sync.py`'s bulk mocks were updated to return these two real
  shapes instead of the JSON-string guess.
- End-to-end re-verification with the fix: `publish_tables()` against the
  same local OpenMetadata correlated and published all 3 tables, each
  readback (`_get_by_name` on the bulk-upserted fqn) and the combined
  extension/tag/description patch succeeded, and a direct API read confirmed
  the table and its columns. The temporary service and its storage/lookups
  footprint were deleted afterward. Full suite: 711 passed, 2 skipped (same
  as before); focused publisher/sync suite: 76 passed; opt-in MinIO
  integration tests: 2 passed.

**Mixed-batch isolation and a real timing comparison — 2026-11-26:** items 2
and 3 below are done, using the department's actual first UPDASP delivery
(`Datasets/UPDASP/UPDASP/Crop Area Estimate/Crop Area Estimate.xlsx` — one
26-column table, metadata sheet only, `Sample Value` and the one-row data
sheet excluded, same as the 2026-11-25 metadata-only check).
- **Mixed-batch isolation (item 2):** a throwaway department
  (`updasp_bulk_bench_tmp`, deleted afterward) published a 5-table batch
  through the real `_publish_bulk_batch()` with one request deliberately
  pointed at a schema that doesn't exist. Result: the 4 unaffected rows
  published, read back, and patched correctly; the corrupted row failed with
  the server's real `"Entity not found: databaseSchema ..."` message,
  correctly correlated and isolated — confirmed live, not simulated.
- **Timing comparison (item 3):** 16 tables published serially via
  `publish_table()` vs. 16 (same real schema, different table names)
  published via `publish_tables()`. First attempt reproduced the old
  checkpoint's wildly inconsistent numbers (`openmetadata_prepare` alone
  took ~22s for 16 tables); profiling traced it to `src/storage/s3.py`'s
  `exists()` against the local MinIO endpoint, not OpenMetadata at all. Root
  cause: **this machine's `data_services/.env` has
  `LOCAL_WASABI_ENDPOINT_URL=http://localhost:9000`**, exactly the
  `localhost`-vs-`127.0.0.1` Docker Desktop IPv6 tax the MinIO integration
  tests section above already warns about (~2s added per new S3 connection
  here, not the ~20s quoted there, but the same mechanism). Overriding
  `LOCAL_WASABI_ENDPOINT_URL=http://127.0.0.1:9000` for the run (not written
  back to `.env`) brought `openmetadata_prepare` for 16 tables down to 3.3s.
  Clean result: **serial 9.39s vs. bulk 5.39s — 1.74x faster**, all 16
  published and verified via a live API read (columns, description, MDSF
  tag). Consider fixing `.env`/`.env.example`'s default to `127.0.0.1` for
  local MinIO separately from this branch's actual change set.
- Both runs' throwaway OpenMetadata service and storage/lookups footprint
  were deleted afterward, same discipline as the correlator fix above.
- **The real dataset was then ingested for real** (kept, not cleaned up):
  department `updasp`, dataset `crop_area_estimate`, with the department's
  own `Department Details.txt`/`details.txt` metadata (CAT-3, "Project
  Coordination Unit, UPDASP" owner, "Citizen Centric", "Department
  Provided"). The owner didn't resolve to any OpenMetadata user/team on the
  first publish (warning only, not a failure); created the matching **Group**
  team under `Organization` (same pattern as `Irrigation Department`) and
  republished — Owners now resolves. Verified live via
  `apps/api` + `apps/web` (both started locally against this same local
  OpenMetadata/storage) at `/departments/updasp`: correct display name,
  description, CAT-3, dataset type, and 1 table.
- None of this touched `catalog.yaml` or company Wasabi/dev OpenMetadata —
  department `updasp` exists only in local storage and local OpenMetadata
  pending the user's review and item 4 below.

**Checklist — all done, merged to `main` 2026-11-26 (PR #68):**
1. ~~Inspect the live response's request fields without exposing metadata, fix
   per-table correlation, and add a fixture that matches the actual response.~~
   Done, see above.
2. ~~Verify success/failure isolation, table readback, and the combined
   extension/tag/description patch against local OpenMetadata.~~ Done, see
   above.
3. ~~Rerun the local 16-worker canary and complete a fair baseline comparison
   with all stage timings.~~ Done, see above (1.74x).
4. ~~Only after those pass, arrange an authorized development write from
   `main` with a refreshed dev token. The branch guard must not be
   bypassed.~~ Done: `updasp`/`crop_area_estimate` is onboarded in
   `catalog.yaml`, uploaded to dev Wasabi, and published to dev
   OpenMetadata — 26/26 columns, owner, CAT-3, and custom properties all
   confirmed via a direct API read against `10.0.96.105`. The dev token used
   was a temporary admin-login session token (the `ingestion-bot` token in
   `.env` had expired 2026-11-05); **refreshing `DEV_OPENMETADATA_JWT_TOKEN`
   from Settings → Bots → ingestion-bot is still an open follow-up.**

### Labour Department delivery — 2026-12

Three single-sheet "Field Level Schema" workbooks, one per dataset, no data rows. The schemas were
extracted from public sources. The current files are the **revised** set in `Datasets/Labour-new/Labour/`
(2026-12-09), which removed four repeated parent-key rows from the first set:
`Notice_of_Occupation_Field_Level_Schema.xlsx` → `notice_of_occupation` (44 fields),
`Form_1_Factory_Rooms_Field_Level_Schema.xlsx` → `rooms_in_factory` (28),
`Field_Level_Schema_UP_Shops_Act.xlsx` → `shops_and_commercial_establishment_registration` (36).
Header row 1 with ten columns: field name, Hindi label, English label, description, format/type,
length, allowed values, mandatory, availability, sample value.

Converted by `src/schema_registry/parsers/labour_xlsx.py`; the output CSVs are ordinary Field
Dictionary files, so `catalog.yaml` points at `storage:inputs/labour_department/<dataset>/<dataset>.csv`
and nothing downstream needed a Labour branch.

- **One table per workbook, named after the dataset (department team, 2026-12-09).** Each workbook
  is its own dataset with a single table of the same id, e.g.
  `labour_department.notice_of_occupation.public.notice_of_occupation`. Field names are the
  department's own, in sheet order; nothing is renamed or dropped. History: the first local publish
  (2026-12-07) already used one table per dataset but had to rename the repeated `application_id` /
  `form_submission_id` rows; on 2026-12-08 we split each sheet into one table per entity (7 tables)
  instead. The department then removed the repeats and asked for one table per workbook, which
  replaces both.
- **The workbook's own `Availability (Public/Internal)` column is not used as a classification.**
  It answers a different question than our catalogue asks, so mapping it would publish a judgement
  the department never made. It stays in the CSV for traceability. This is a deliberate exception
  to "a department's own answer wins".
- **Classification is ours: `auto_classify()` plus `REVIEWED_CLASSIFICATION`.** The name rules on
  their own left 50 of the fields blank ("not classified yet") and tagged business names and
  pincodes as PII, so a human reviewed 73 fields (keyed dataset → field). The four removed rows
  were all unreviewed `application_id` / `form_submission_id` keys, so no reviewed level changed. Four name-rule false positives are
  overridden (`room_name`, `principal_product_name`, `factory_registration_no` → Internal;
  `effluent_approving_authority_name` → Public). Business names/addresses stay PII by the shared
  rule — a cross-department policy call, not a Labour one. Anything not in the dict still falls through to
  `auto_classify()`; a level that isn't in `curate.CLASSIFICATION_LEVELS` raises at conversion
  time rather than creating an unknown tag after the upload.
- **Nothing is dropped from the source.** `Sample Value/Example`, `Allowed Code sets/Values`,
  `Field Label (English)`, `Availability` and `Length` all stay in the CSV; the shared parser
  ignores the headers it does not know, so sample values live in storage and never reach
  OpenMetadata.
- **The layout is pinned, not guessed.** `DATASETS` gives each workbook's first field and field
  count, and a field name that appears twice is refused (one table cannot hold it). A workbook that
  no longer matches is always refused instead of being silently mis-parsed. (`--strict` is separate: it also refuses a
  description/identifier lint error.)

```bash
python -m src.schema_registry.parsers.labour_xlsx \
  --input-dir ../Datasets/Labour-new/Labour --out-dir ../Datasets/Labour-new/Labour/prepared
python -m src.schema_registry.add ../Datasets/Labour-new/Labour/prepared/<dataset>.csv \
  --department labour_department --dataset <dataset> --field-dictionary --yes
python -m src.schema_registry.sync --department labour_department --yes
```

`add --field-dictionary` validates a `labour_department` file through the shared parser before
uploading, so a broken conversion fails before anything is written.

**Still open:** the 2026-12 delivery is on the **local** stack only — 3 tables / 3 databases / 108
columns (2026-12-09), 108/108 classified, CAT-3, owner `Labour Department`. It is not committed, not
pushed and not on dev. The `Labour Department` Group team that the owner resolves to does not exist in
dev OpenMetadata yet. Dev never had the earlier 7-table layout, so a Dev run needs no cleanup.

### Animal Husbandry Department delivery — 2026-12

Two portals, each sent as a field template plus a dataset-details workbook, no data rows:
`Pashudhan_Field_Template.xlsx` / `Pashudhan_Database.xlsx` (10 datasets) and
`Goashray_Field_Template.xlsx` / `Goashray_Database.xlsx` (16 datasets), in
`Datasets/Animal Husbandry/`. Each dataset is one table: 26 datasets, 26 tables, 434 columns.
The department's `Raw Files/` folder holds reports with real records (cow lists, death
registers, WhatsApp photos); **none of it is ingested**. `Raw Files/Processed/` holds older
copies of the templates with the same fields. They are read only for Pashudhan's
`Contains Personal Data` answers, which the cleaned top-level copy dropped.

Converted by `src/schema_registry/parsers/animal_husbandry_xlsx.py` into ordinary Field
Dictionary CSVs (one per dataset), so nothing downstream needed an Animal Husbandry branch.
`catalog.yaml` points at `storage:inputs/animal_husbandry_department/<dataset>/<table>_field_dictionary.csv`.

- **Column ids come from the department's labels.** `field_id()` lowercases and joins with
  `_`, splits camelCase (`AppointmentType` → `appointment_type`), and keeps meaning in symbols
  (`Layer >90,000 - Units` → `layer_above_90000_units`, `%` → `pct`, `&` → `and`). It fixes one
  misspelling (`Lattitude`). Two labels that become the same id are refused.
- **Hindi screen labels become the column's `displayName`.** Pashudhan writes them inside the
  description (`Serial No (screen label: क्रमांक)`); the converter moves them to `name_hindi`
  (213 columns).
- **Descriptions:** the department's own text always wins. A description that is only the label,
  or Goashray's placeholder `<label> as recorded in the <X> dataset`, is replaced with a draft
  from `--descriptions <csv>`. The drafts were written from metadata only (label, Hindi label,
  format, allowed values, the department's remarks; never sample values) and need a human
  review. `--require-descriptions` refuses a column still without one.
- **Personal data → PII.** A `Contains Personal Data` = Yes (Goashray's template; Pashudhan's
  older copy via `--personal-data`) is written as `Classification: PII` (48 columns) and always
  wins.
- **Every other column has a reviewed level (2026-12-17), not a name-rule guess.**
  `REVIEWED_CLASSIFICATION` in the converter gives each of the 266 other column ids a level. The
  name rules got this delivery wrong: they read `goashray_name`, `item_name`, `vaccination_name`
  as PII (from the `_name` rule) and cattle treatment as human Health, and they left 227
  columns blank. The groups:
  - **PII:** the department's answers, plus `farm_name` (a poultry farm's name usually carries
    its owner's name; the same shared rule as business names).
  - **Financial:** money amounts, rates, honorarium, the shelter's bank name.
  - **Confidential:** free-text `remarks` about a beneficiary.
  - **Public:** place names, public shelter locations, fixed list values.
  - **Internal:** everything else (counts, targets, dates, statuses, ids, animal records).

  Result: Internal 246, Public 118, PII 50, Financial 19, Confidential 1; none blank. A column
  not in the list falls back to the name rules with a warning. The department has not been
  asked to confirm these levels.
- **Formats:** `DateTime (DD-MM-YYYY HH:MM)` / `Timestamp` now parse as
  `timestamp without time zone` in the shared Field Dictionary parser (they used to become a
  plain `date`). No stored file in any department had a Format cell starting that way, so
  nothing else changes. An unknown `Data Format` is refused at conversion.
- **Dataset details** come from the `*_Database.xlsx` sheets: all 26 are `CAT-3`,
  `Citizen Centric`, `Department Provided`, API available; Pashudhan is Monthly, Goashray Daily.
  The workbook's owner text (`Department of Animal Husbandry`) is replaced by the Group team
  name `Animal Husbandry Department`. The department description is the one in
  `Datasets/About Section for Departments in MDR.pdf`.
- **Field tags:** no tag model was configured, so the shared rules tagged 205 columns. The other
  229 were tagged by hand in the prepared CSVs from `curate.KNOWN_TAGS`: 183 the rules left
  blank, and 46 rule tags that were clearly wrong (for example monthly counts named `*_month`
  that the rules read as dates). Then the files were added again.
- **Department quirks kept as sent:** Goashray's `Varchar(n)` sizes look measured from sample
  data (`District Varchar(7)`); `gaushala_care_taker` has both `vikaskhand` and `vikashkhand`;
  `Khashra` spelling. Two lint warnings on the department's own `total_govansh` text are false
  positives, so Goashray converts without `--strict-descriptions`.

```bash
python -m src.schema_registry.parsers.animal_husbandry_xlsx \
  --template "../Datasets/Animal Husbandry/Pashudhan_Field_Template.xlsx" \
  --details "../Datasets/Animal Husbandry/Pashudhan_Database.xlsx" \
  --personal-data "../Datasets/Animal Husbandry/Raw Files/Processed/Pashudhan_Field_Template.xlsx" \
  --descriptions "../Datasets/Animal Husbandry/prepared/drafted_descriptions.csv" \
  --out-dir "../Datasets/Animal Husbandry/prepared/Pashudhan" \
  --require-descriptions --strict-descriptions
python -m src.schema_registry.add "../Datasets/Animal Husbandry/prepared/Pashudhan/<table>_field_dictionary.csv" \
  --department animal_husbandry_department --dataset <dataset> --field-dictionary --yes
python -m src.schema_registry.sync --department animal_husbandry_department --yes
```

The prepared CSVs, `datasets.json` (dataset details per portal), `drafted_descriptions.csv` and
`tag_review.csv` (every tag decision) live in `Datasets/Animal Husbandry/prepared/`, git-ignored
with the delivery. Re-running the converter rewrites the prepared CSVs *without* the hand tags.
Keep the stored copies as the source of truth, or re-apply `tag_review.csv`.

**Still open:** **local** stack only (2026-12-17): 26 databases / 26 tables / 434 columns, every
column field-tagged and given a reviewed level, 213 Hindi names, 0 blank descriptions, CAT-3, owner
`Animal Husbandry Department` (Group team created on local OpenMetadata). Not pushed and not on
dev; the Group team does not exist on dev OpenMetadata yet. This branch carries the database display-name fix
from `feature/display-names` (013fda6, cherry-picked): without it every republish clears the
dataset display names, as the levels republish did here. With it, 26/26 names are back and
survive a second publish. That fix is not on `main` yet; it is shared publish code, so it
affects every department's republish.
