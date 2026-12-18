import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone


from src.schema_registry.registry import paths
from src.storage.base import ObjectStorage
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEPARTMENTS_PATH = "_lookups/departments.csv"
DATASETS_PATH = "_lookups/datasets.csv"
TABLES_PATH = "_lookups/tables.csv"
RUNS_PATH = "_lookups/runs.csv"

# One row per pipeline run (see pipeline.run): the audit trail for "what was
# submitted, what changed, who ran it, and whether it reached OpenMetadata".
RUN_FIELDS = [
    "run_id",
    "table_id",
    "ts",
    "mode",
    "source_hash",
    "operator",
    "added",
    "removed",
    "changed",
    "publish_status",
    "error",
]

# Filenames count as timestamped snapshots only if they match what
# pipeline._timestamp() writes -- anything else in the folder (a stray
# README, an editor backup, a manually dropped CSV) must never be picked
# as "the latest snapshot" to diff against or publish.
_SNAPSHOT_NAME = re.compile(r"^\d{8}T\d+Z\.csv$")


def slugify(value: str) -> str:
    """Canonicalize a department/dataset/table name so "Amplify Data" and
    "amplify_data" resolve to the same id and folder instead of silently
    becoming two unrelated registry entries.

    Raises ValueError when the result would be empty: a name made entirely
    of non-ASCII characters (a Hindi name typed in Devanagari, say) slugifies
    to "", which used to silently build ids like "pwd..t1" and folders named
    after nothing. Such a name needs an explicit ASCII id instead.
    """

    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    if not slug:
        raise ValueError(
            f"Cannot build an id from {value!r}: it contains no ASCII letters or digits. "
            f"Names like this must be given an explicit ASCII id by the caller "
            f"(e.g. pass 'dept_1' for a department whose name is written only in Devanagari)."
        )
    return slug


class _Batch:
    """Registry writes queued by `batched()` plus a per-run read cache.

    `pending[path]` keeps (key, key_value, build_row, on_applied) in call
    order; `cache[path]` is the lookup file as it was when first read in the
    batch. Guarded by `mutex` because sync's table pool calls in from many
    threads at once."""

    def __init__(self) -> None:
        self.mutex = threading.Lock()
        self.pending: dict[str, list[tuple]] = {}
        self.cache: dict[str, list[dict]] = {}


_BATCH_ATTR = "_lookups_batch"
# Flushed in the order a single run() wrote them: dataset, table, run log.
_FLUSH_ORDER = (DEPARTMENTS_PATH, DATASETS_PATH, TABLES_PATH, RUNS_PATH)


def _active_batch(storage: ObjectStorage) -> "_Batch | None":
    return getattr(storage, _BATCH_ATTR, None)


@contextmanager
def batched(storage: ObjectStorage) -> Iterator[None]:
    """Collect every registry upsert made inside the block and write each
    lookup file ONCE at the end, under one lock per file.

    Without this, each ingested table did its own lock + read + write + unlock
    on datasets.csv, tables.csv and runs.csv. That is ~20 storage requests per
    table, and because every worker needs the same three locks, a busy pool
    spent most of its time waiting (S3 lock polling sleeps a whole second).

    Inside the block:
      * upserts are queued; each `build_row(existing)` still runs while the
        file's lock is held, against a fresh read, in call order -- so
        carry-forward merges (upsert_dataset) and cross-machine safety are
        unchanged, only grouped;
      * lookup reads come from a cache filled on first read, i.e. they see
        the registry as it was when the batch started, not this batch's own
        queued rows. Only use it around code that never needs to read back
        what it just queued (sync's ingest phase: publish runs after it).

    Flushes even when the block raises, so a failed run still leaves its
    run-log rows. A crash before the flush loses this batch's registry rows,
    but every snapshot is already stored and the next sync sees the tables
    as new and re-ingests them, so nothing is silently lost. Nested calls
    join the outer batch."""

    if _active_batch(storage) is not None:
        yield
        return
    batch = _Batch()
    setattr(storage, _BATCH_ATTR, batch)
    try:
        yield
    finally:
        setattr(storage, _BATCH_ATTR, None)
        _flush(storage, batch)


def _flush(storage: ObjectStorage, batch: _Batch) -> None:
    first_error: Exception | None = None
    for path in sorted(batch.pending, key=lambda p: _FLUSH_ORDER.index(p) if p in _FLUSH_ORDER else len(_FLUSH_ORDER)):
        jobs = batch.pending[path]
        try:
            with storage.lock(path):
                rows = storage.read_csv(path) if storage.exists(path) else []
                applied: list[tuple[Callable | None, dict | None]] = []
                for key, key_value, build_row, on_applied in jobs:
                    existing = next((r for r in rows if r[key] == key_value), None)
                    new_row = build_row(existing)
                    if new_row is None:  # "leave this row as it is" -- see _upsert
                        continue
                    rows = [r for r in rows if r[key] != key_value]
                    rows.append(new_row)
                    applied.append((on_applied, existing))
                storage.write_csv(path, rows)
            for on_applied, existing in applied:
                if on_applied is not None:
                    on_applied(existing)
            logger.info(f"Registry batch: {len(jobs)} row(s) written to {path} in one update")
        except Exception as exc:  # noqa: BLE001 -- try the other files, then re-raise
            logger.error(f"Registry batch: could not update {path} ({len(jobs)} row(s)): {exc}")
            first_error = first_error or exc
    if first_error is not None:
        raise first_error


def _read_rows(storage: ObjectStorage, path: str) -> list[dict]:
    """A lookup file's rows ([] if it doesn't exist yet), served from the
    active batch's cache when there is one. Callers must not mutate them."""

    batch = _active_batch(storage)
    if batch is not None:
        with batch.mutex:
            if path in batch.cache:
                return batch.cache[path]
    rows = storage.read_csv(path) if storage.exists(path) else []
    if batch is not None:
        with batch.mutex:
            rows = batch.cache.setdefault(path, rows)
    return rows


def _upsert(
    storage: ObjectStorage,
    path: str,
    key: str,
    key_value: str,
    build_row: Callable[[dict | None], dict | None],
    on_applied: Callable[[dict | None], None] | None = None,
) -> dict | None:
    """Insert the row for `key_value` into the lookup CSV at `path`, or
    replace the existing one -- e.g. re-registering a dataset once its
    Owner/Retention/Lineage are confirmed updates that row instead of being
    silently ignored.

    `build_row(existing)` makes the new row from the current one (None if
    there isn't one), called while the lock is held -- so a row that
    carries fields forward from the old one (upsert_dataset) can't be built
    from a stale read and overwrite a concurrent run's changes. Returns the
    existing row, or None if this inserted a new one.

    Locked per-path (storage.lock -- across machines on Wasabi) so
    concurrent callers writing to the same lookup file can't race on the
    read-modify-write and lose or corrupt rows.

    `build_row` may return None for "leave this row as it is" (nothing is
    inserted or replaced, `on_applied` is not called). Raising instead would,
    inside `batched()`, abandon every other row queued for the same file.

    Inside `batched()` the write is queued instead and this returns None;
    `on_applied(existing)` runs once the row is actually written, either
    way, so callers put their logging there."""

    batch = _active_batch(storage)
    if batch is not None:
        with batch.mutex:
            batch.pending.setdefault(path, []).append((key, key_value, build_row, on_applied))
        return None

    with storage.lock(path):
        rows = storage.read_csv(path) if storage.exists(path) else []
        existing = next((r for r in rows if r[key] == key_value), None)
        new_row = build_row(existing)
        if new_row is None:
            return existing
        rows = [r for r in rows if r[key] != key_value]
        rows.append(new_row)
        storage.write_csv(path, rows)
    if on_applied is not None:
        on_applied(existing)
    return existing


def register_department(
    storage: ObjectStorage,
    department_id: str,
    department_name: str,
    description: str = "",
) -> None:
    """Explicitly add a department to the controlled registry.

    This is a deliberate one-time action, not something pipeline.run()
    does automatically -- auto-creating departments from whatever text
    gets passed is exactly what let "Public Works Department"/"PWD Dept"/
    "pwd" fragment into unrelated entries (slugify only normalizes
    formatting, not synonyms/abbreviations of the same department).
    """

    _upsert(
        storage,
        DEPARTMENTS_PATH,
        "department_id",
        department_id,
        lambda existing: {
            "department_id": department_id,
            "department_name": department_name,
            "deleted": existing.get("deleted", "") if existing else "",
            **(
                {"department_description": description or existing.get("department_description", "")}
                if description or (existing and "department_description" in existing)
                else {}
            ),
        },
        on_applied=lambda existing: logger.info(
            f"Department {'re-registered' if existing else 'registered'}: {department_id} ({department_name})"
        ),
    )


def department_name(storage: ObjectStorage, department_id: str) -> str:
    """The department's full name from the lists ('' if not registered)."""

    return next((r["department_name"] for r in _read_rows(storage, DEPARTMENTS_PATH)
                 if r["department_id"] == department_id), "")


def department_description(storage: ObjectStorage, department_id: str) -> str:
    return next(
        (r.get("department_description", "") for r in _read_rows(storage, DEPARTMENTS_PATH)
         if r["department_id"] == department_id),
        "",
    )


def department_exists(storage: ObjectStorage, department_id: str) -> bool:
    return any(r["department_id"] == department_id for r in _read_rows(storage, DEPARTMENTS_PATH))


def _find(storage: ObjectStorage, path: str, key: str, value: str) -> dict | None:
    return next((r for r in _read_rows(storage, path) if r[key] == value), None)


def get_dataset(storage: ObjectStorage, dataset_id: str) -> dict | None:
    return _find(storage, DATASETS_PATH, "dataset_id", dataset_id)


def get_table(storage: ObjectStorage, table_id: str) -> dict | None:
    return _find(storage, TABLES_PATH, "table_id", table_id)


def upsert_dataset(
    storage: ObjectStorage,
    dataset_id: str,
    department_id: str,
    dataset_name: str,
    category: str = "",
    api_available: str = "",
    owner: str = "",
    steward: str = "",
    frequency: str = "",
    timeline: str = "",
    dataset_description: str = "",
    dataset_type: str = "",
    schema_source: str = "",
    display_name: str = "",
) -> None:
    """Dataset-level fields (per the governance meeting): `category` (MDSF
    CAT-1/2/3/4 -- the dataset's overall classification, separate from
    curate.py's per-column `classification`), `api_available` (Y/N),
    `owner`, `frequency` (how often the data is refreshed/submitted), and
    `timeline` (the period/date range the dataset covers). These live here,
    once per dataset, rather than being repeated on every row of the
    curated schema CSV.

    A blank ("") argument means "not provided on this call" and carries
    forward whatever this dataset already has for that field, rather than
    wiping it -- same philosophy as business_metadata_file's carry-forward
    for column metadata. This matters because run() calls this once per
    table: without carry-forward, ingesting a dataset's 2nd/3rd/... table
    without re-typing its already-confirmed owner/category/etc. every time
    would silently blank them back out. To deliberately clear a field,
    edit `_lookups/datasets.csv` directly."""

    def _merged(existing: dict | None) -> dict:
        existing = existing or {}
        return {
            "dataset_id": dataset_id,
            "department_id": department_id,
            "dataset_name": dataset_name,
            "display_name": display_name or existing.get("display_name", ""),
            "category": category or existing.get("category", ""),
            "api_available": api_available or existing.get("api_available", ""),
            "owner": owner or existing.get("owner", ""),
            "steward": steward or existing.get("steward", ""),
            "frequency": frequency or existing.get("frequency", ""),
            "timeline": timeline or existing.get("timeline", ""),
            "dataset_description": dataset_description or existing.get("dataset_description", ""),
            # Set from catalog.yaml by sync (set_dataset_fields); carried
            # forward here so a pipeline run never blanks it.
            "dataset_type": dataset_type or existing.get("dataset_type", ""),
            "schema_source": schema_source or existing.get("schema_source", ""),
            "deleted": existing.get("deleted", "") if existing else "",
        }

    # The carry-forward merge runs inside _upsert's lock -- reading the
    # existing row before taking the lock let two runs for tables in the
    # same dataset each overwrite the other's owner/category.
    _upsert(
        storage, DATASETS_PATH, "dataset_id", dataset_id, _merged,
        on_applied=lambda existing: logger.info(f"Dataset {'updated' if existing else 'created'}: {dataset_id}"),
    )


DATASET_FIELDS = (
    "display_name", "frontend_display_name", "category", "dataset_type", "schema_source", "api_available", "owner", "steward", "frequency",
    "timeline", "dataset_description",
)


def set_dataset_fields(storage: ObjectStorage, dataset_id: str, department_id: str, dataset_name: str, fields: dict) -> bool:
    """Set a dataset's fields to exactly `fields` -- a blank value clears
    it. Unlike upsert_dataset() (which keeps old values for blanks), this
    is for sync: catalog.yaml is reviewed in git and is the truth, so a
    field removed there must be removed here too. Returns True if anything
    changed."""

    # Inside `batched()` the write is only queued, so this returns True.

    def _row(existing: dict | None) -> dict:
        # Built under the file's lock, so `deleted` comes from the row being
        # replaced, not from an earlier (possibly cached) read.
        row = {
            "dataset_id": dataset_id,
            "department_id": department_id,
            "dataset_name": dataset_name,
            "deleted": existing.get("deleted", "") if existing else "",
        }
        row.update({field: (fields.get(field) or "") for field in DATASET_FIELDS})
        return row

    outcome: dict[str, bool] = {"changed": True}

    def _applied(existing: dict | None) -> None:
        new_row = _row(existing)
        outcome["changed"] = existing is None or any((existing.get(k) or "") != v for k, v in new_row.items())
        if outcome["changed"]:
            logger.info(f"Dataset fields set from catalog: {dataset_id}")

    _upsert(storage, DATASETS_PATH, "dataset_id", dataset_id, _row, on_applied=_applied)
    return outcome["changed"]


def _latest_snapshot_path(storage: ObjectStorage, prefix: str, kind: str) -> str:
    """Newest timestamped snapshot under `prefix`.

    Filenames are fixed-width UTC timestamps, so lexical order ==
    chronological order. Only files named like pipeline._timestamp()'s output
    count: a stray non-snapshot file dropped in the folder (a README, a
    ~backup, a CSV with a different name) must never be mistaken for the
    latest snapshot."""

    # Local storage on Windows returns backslash-separated paths, S3 returns
    # forward slashes -- normalize so callers get one shape of path either way
    # (the raw text is also what ends up in OpenMetadata's extraMetadata).
    files = [f.replace("\\", "/") for f in storage.list(prefix)
             if _SNAPSHOT_NAME.match(f.replace("\\", "/").rsplit("/", 1)[-1])]
    if not files:
        raise FileNotFoundError(f"No {kind} schema under {prefix} -- run the pipeline for this table first.")
    return files[-1]


def latest_curated_snapshot_path(
    storage: ObjectStorage, department_id: str, dataset_slug: str, table_slug: str
) -> str:
    """Path of the most recently written curated schema snapshot for one
    table -- shared by openmetadata/publish.py (publish the latest) and
    pipeline.py (diff a new run against the latest)."""

    return _latest_snapshot_path(
        storage, paths.curated_schemas_prefix(department_id, dataset_slug, table_slug), "curated"
    )


def latest_raw_snapshot_path(
    storage: ObjectStorage, department_id: str, dataset_slug: str, table_slug: str
) -> str:
    """Path of the most recently written raw (parser output) schema snapshot
    for one table. Used by the readable-type backfill, which re-curates from
    the parser's own output instead of re-reading a submission file that may
    no longer be reachable."""

    return _latest_snapshot_path(
        storage, paths.raw_schemas_prefix(department_id, dataset_slug, table_slug), "raw"
    )


def upsert_table(
    storage: ObjectStorage,
    table_id: str,
    dataset_id: str,
    table_name: str,
    schema_name: str,
) -> None:
    _upsert(
        storage,
        TABLES_PATH,
        "table_id",
        table_id,
        # `deleted` reset to "": re-ingesting a table that was previously
        # soft-deleted is an explicit "this table is back" action, so the
        # mark must not survive a fresh run().
        lambda existing: {
            "table_id": table_id,
            "dataset_id": dataset_id,
            "table_name": table_name,
            "schema_name": schema_name,
            "display_name": (existing or {}).get("display_name", ""),
            "deleted": "",
        },
        on_applied=lambda existing: logger.info(
            f"Table {'re-registered' if existing else 'registered'}: {table_id}"
        ),
    )


def set_table_display_name(
    storage: ObjectStorage, table_id: str, display_name: str, missing_ok: bool = False
) -> None:
    """`missing_ok`: a table that isn't registered is skipped (logged) instead
    of raising -- for sync, where the write is batched and a raise would drop
    every other queued tables.csv row with it."""

    def _row(existing: dict | None) -> dict | None:
        if existing is None:
            if missing_ok:
                logger.warning(f"Display name not set: table '{table_id}' is not in {TABLES_PATH}")
                return None
            raise ValueError(f"Unknown table_id '{table_id}' -- not found in {TABLES_PATH}")
        return {**existing, "display_name": display_name}

    _upsert(storage, TABLES_PATH, "table_id", table_id, _row)


def soft_delete_table(storage: ObjectStorage, table_id: str) -> dict:
    """Mark a table as deleted in the registry without dropping its row --
    the snapshot history and the run log stay readable, but publish_table()
    refuses to push a soft-deleted table to OpenMetadata anymore.

    This is the registry half of "renaming a table leaves the old one
    orphaned in OpenMetadata": soft-delete here, then delete the OpenMetadata
    entity (see openmetadata.publish.delete_table)."""

    with storage.lock(TABLES_PATH):
        rows = storage.read_csv(TABLES_PATH) if storage.exists(TABLES_PATH) else []
        row = next((r for r in rows if r["table_id"] == table_id), None)
        if row is None:
            raise ValueError(f"Unknown table_id '{table_id}' -- not found in {TABLES_PATH}")
        if row.get("deleted"):
            logger.info(f"Table already soft-deleted: {table_id}")
            return row
        row["deleted"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        storage.write_csv(TABLES_PATH, rows)
    logger.info(f"Table soft-deleted from the registry: {table_id} ({row['deleted']})")
    return row


def _mark_deleted(storage: ObjectStorage, path: str, key: str, value: str) -> dict:
    with storage.lock(path):
        rows = storage.read_csv(path) if storage.exists(path) else []
        row = next((r for r in rows if r[key] == value), None)
        if row is None:
            raise ValueError(f"Unknown {key} '{value}' -- not found in {path}")
        if not row.get("deleted"):
            row["deleted"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            storage.write_csv(path, rows)
    return row


def soft_delete_dataset(storage: ObjectStorage, dataset_id: str) -> dict:
    """Mark a dataset deleted while retaining its metadata and history."""
    row = _mark_deleted(storage, DATASETS_PATH, "dataset_id", dataset_id)
    for table in storage.read_csv(TABLES_PATH) if storage.exists(TABLES_PATH) else []:
        if table.get("dataset_id") == dataset_id:
            soft_delete_table(storage, table["table_id"])
    return row


def soft_delete_department(storage: ObjectStorage, department_id: str) -> dict:
    """Mark a department and all child datasets/tables deleted."""
    row = _mark_deleted(storage, DEPARTMENTS_PATH, "department_id", department_id)
    datasets = storage.read_csv(DATASETS_PATH) if storage.exists(DATASETS_PATH) else []
    for dataset in datasets:
        if dataset.get("department_id") == department_id:
            soft_delete_dataset(storage, dataset["dataset_id"])
    return row


def restore_table(storage: ObjectStorage, table_id: str) -> dict:
    """Clear a table's soft-delete marker while preserving its history."""

    with storage.lock(TABLES_PATH):
        rows = storage.read_csv(TABLES_PATH) if storage.exists(TABLES_PATH) else []
        row = next((r for r in rows if r["table_id"] == table_id), None)
        if row is None:
            raise ValueError(f"Unknown table_id '{table_id}' -- not found in {TABLES_PATH}")
        if not row.get("deleted"):
            return row
        row["deleted"] = ""
        storage.write_csv(TABLES_PATH, rows)
    logger.info(f"Table restored in the registry: {table_id}")
    return row


def _restore_marker(storage: ObjectStorage, path: str, key: str, value: str) -> dict:
    with storage.lock(path):
        rows = storage.read_csv(path) if storage.exists(path) else []
        row = next((r for r in rows if r[key] == value), None)
        if row is None:
            raise ValueError(f"Unknown {key} '{value}' -- not found in {path}")
        if row.get("deleted"):
            row["deleted"] = ""
            storage.write_csv(path, rows)
    return row


def restore_dataset(storage: ObjectStorage, dataset_id: str) -> dict:
    """Restore a dataset and its child tables."""
    row = _restore_marker(storage, DATASETS_PATH, "dataset_id", dataset_id)
    for table in storage.read_csv(TABLES_PATH) if storage.exists(TABLES_PATH) else []:
        if table.get("dataset_id") == dataset_id:
            restore_table(storage, table["table_id"])
    return row


def restore_department(storage: ObjectStorage, department_id: str) -> dict:
    """Restore a department and all child datasets/tables."""
    row = _restore_marker(storage, DEPARTMENTS_PATH, "department_id", department_id)
    datasets = storage.read_csv(DATASETS_PATH) if storage.exists(DATASETS_PATH) else []
    for dataset in datasets:
        if dataset.get("department_id") == department_id:
            restore_dataset(storage, dataset["dataset_id"])
    return row


def append_run(storage: ObjectStorage, row: dict) -> None:
    """Append one row to the run log (`_lookups/runs.csv`), filling any
    missing field with "" so a partial row (a run that failed early) still
    writes a complete, well-formed line."""

    _upsert(
        storage,
        RUNS_PATH,
        "run_id",
        str(row.get("run_id", "")),
        lambda _: {field: str(row.get(field, "")) for field in RUN_FIELDS},
    )


def update_run(storage: ObjectStorage, run_id: str, **fields) -> None:
    """Update fields of an existing run row (e.g. record that its publish
    finally succeeded). Unknown field names are rejected rather than silently
    dropped -- a typo'd column here would quietly lose audit data."""

    unknown = set(fields) - set(RUN_FIELDS)
    if unknown:
        raise ValueError(f"Unknown run field(s) {sorted(unknown)}; allowed: {RUN_FIELDS}")

    with storage.lock(RUNS_PATH):
        rows = storage.read_csv(RUNS_PATH) if storage.exists(RUNS_PATH) else []
        row = next((r for r in rows if r["run_id"] == run_id), None)
        if row is None:
            raise ValueError(f"Unknown run_id '{run_id}' -- not found in {RUNS_PATH}")
        row.update({k: str(v) for k, v in fields.items()})
        storage.write_csv(RUNS_PATH, rows)


def record_publish_outcomes(storage: ObjectStorage, outcomes: dict[str, tuple[str, str]]) -> int:
    """Set `publish_status`/`error` on each table's newest snapshot run row
    (the row latest_snapshot_run() would return) in ONE locked update of
    runs.csv. `outcomes` is {table_id: (status, error)}. Tables with no such
    row, or whose row already says exactly this, are left alone. Returns how
    many rows changed.

    Replaces one latest_snapshot_run() + update_run() per table: ~8 storage
    requests each, one table after another, which was ~70 s of a 20-table
    publish on Dev Wasabi."""

    if not outcomes:
        return 0
    with storage.lock(RUNS_PATH):
        rows = storage.read_csv(RUNS_PATH) if storage.exists(RUNS_PATH) else []
        newest: dict[str, dict] = {}
        for row in rows:  # append-ordered: last snapshot row per table wins
            if row.get("table_id") in outcomes and row.get("publish_status") != "not_attempted":
                newest[row["table_id"]] = row
        changed = 0
        for table_id, (status, error) in outcomes.items():
            row = newest.get(table_id)
            if row is None or not row.get("run_id"):
                continue
            if row.get("publish_status") == status and (row.get("error") or "") == (error or ""):
                continue
            row["publish_status"], row["error"] = status, error or ""
            changed += 1
        if changed:
            storage.write_csv(RUNS_PATH, rows)
    return changed


def latest_snapshot_run(storage: ObjectStorage, table_id: str) -> dict | None:
    """Newest run row for `table_id` that actually wrote a snapshot
    (`publish_status` != not_attempted), or None.

    That row is the one a publish outcome belongs to: publish_table() pushes
    the latest curated snapshot, which is the one that run wrote. Appended
    order is chronological, so the last matching row wins."""

    if not storage.exists(RUNS_PATH):
        return None
    found = None
    for row in storage.read_csv(RUNS_PATH):
        if row.get("table_id") == table_id and row.get("publish_status") != "not_attempted":
            found = row
    return found


def unpublished_runs(storage: ObjectStorage) -> dict[str, dict]:
    """{table_id: newest run row that wrote a snapshot but is not in
    OpenMetadata yet} -- what the republish command iterates over.

    Only rows whose run actually wrote a snapshot count (`publish_status`
    != "not_attempted"), and the newest such row wins per table, so a later
    failed run doesn't hide the snapshot an earlier run left unpublished."""

    if not storage.exists(RUNS_PATH):
        return {}
    with_snapshot: dict[str, dict] = {}
    for row in storage.read_csv(RUNS_PATH):  # append-ordered: last wins
        if row.get("publish_status") != "not_attempted":
            with_snapshot[row["table_id"]] = row
    return {table_id: row for table_id, row in with_snapshot.items() if row.get("publish_status") != "published"}
