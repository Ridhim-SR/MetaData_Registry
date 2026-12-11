"""Make storage and OpenMetadata match catalog.yaml -- one command that can
fill an empty server, and changes nothing when run again.

    python3 -m src.schema_registry.sync                 # do it
    python3 -m src.schema_registry.sync --dry-run       # only show what would happen
    python3 -m src.schema_registry.sync --publish-only  # quick restore: republish every
                                                        # table already in storage
    python3 -m src.schema_registry.sync --department pwd   # only one department
    python3 -m src.schema_registry.sync --reclassify --department pwd
                                                        # re-ingest even unchanged files so
                                                        # curate.py's auto classification/tag
                                                        # rules are re-applied (--department
                                                        # is required; see pipeline.run)

Steps, in order:
  1. OpenMetadata setup (custom properties) -- safe to repeat
  2. register every department in the catalog
  3. ingest each table whose file changed since its last run (same
     pipeline.run() as a single-table run); unchanged files are skipped
     by comparing SHA-256 with the archived copy
  4. set each dataset's fields (category, owner, ...) exactly as written
  5. publish every catalog table to OpenMetadata -- always, even unchanged
     ones, so a wiped server is refilled -- and record that outcome on the
     table's run-log row, so runs.csv matches what actually happened

One table failing never stops the others; the command exits non-zero if
anything failed, and prints a summary table either way.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.schema_registry import inputs
from src.schema_registry.catalog import DatasetEntry, DepartmentEntry, load_catalog
from src.schema_registry.change_index import ChangeIndex
from src.schema_registry.parsers.field_dictionary_ingest import run_field_dictionary
from src.schema_registry.pipeline import run
from src.schema_registry.registry import lookups, paths
from src.storage.base import ObjectStorage
from src.utils.config import check_sync_branch
from src.utils.logger import get_logger

if TYPE_CHECKING:
    # Type hints only: importing the OpenMetadata SDK costs ~6 s, which a
    # storage-only or dry run should never pay. It is imported where a client
    # is actually used.
    from metadata.ingestion.ometa.ometa_api import OpenMetadata

logger = get_logger(__name__)


@dataclass
class Outcome:
    table_id: str
    ingest: str = "-"   # ingested | unchanged | would ingest | failed
    publish: str = "-"  # published | skipped | failed
    detail: str = ""


def _latest_archived_sha(storage: ObjectStorage, prefix: str, metadata: bool) -> str | None:
    files = sorted(
        p for p in storage.list(prefix)
        if p.endswith(".sha256") and ("__metadata__" in p) == metadata
    )
    return storage.read_bytes(files[-1]).decode().split()[0] if files else None


def _taggable_blank_count(storage: ObjectStorage, dept_id: str, ds_slug: str, table_slug: str) -> int:
    """How many blank tags in the table's latest curated snapshot the shared
    rules could fill now -- 0 when the table has no snapshot yet.

    A table stored before tags were generated (or by a file shape that
    skipped tagging) would otherwise never get them: its input does not
    change, so sync would skip it forever. Rules only, never the model, so
    the check is cheap and gives the same answer every time; and run() ends
    with the same rules, so after one re-process the count is 0 and the next
    sync is a no-op again."""

    from src.schema_registry.tagging import rule_tags

    try:
        path = lookups.latest_curated_snapshot_path(storage, dept_id, ds_slug, table_slug)
    except FileNotFoundError:
        return 0
    blank = [
        {"name": row["name"]}
        for row in storage.read_csv(path)
        if row.get("name") and not (row.get("tag") or "").strip()
    ]
    return len(rule_tags(blank)) if blank else 0


def _tagging_reason(count: int) -> str | None:
    return f"{count} untagged column(s) can be tagged" if count else None


def _dataset_taggable_blank_count(storage: ObjectStorage, dept_id: str, ds_slug: str) -> int:
    """_taggable_blank_count summed over a field-dictionary dataset's
    registered tables. Soft-deleted tables are skipped: re-ingesting one
    would re-register it, which only an explicit re-submission may do."""

    dataset_id = f"{dept_id}.{ds_slug}"
    rows = storage.read_csv(lookups.TABLES_PATH) if storage.exists(lookups.TABLES_PATH) else []
    return sum(
        _taggable_blank_count(storage, dept_id, ds_slug, row["table_id"].split(".", 2)[2])
        for row in rows
        if row.get("dataset_id") == dataset_id and not (row.get("deleted") or "").strip()
    )


def _table_needs_ingest(
    storage: ObjectStorage, dept_id: str, ds_slug: str, table, table_id: str,
    index: ChangeIndex | None = None,
) -> str | None:
    """Why this table must be (re-)ingested, or None if nothing changed.

    With an `index`, an unchanged table is recognised from folder listings
    alone (see change_index.py) -- no file is downloaded. Whenever the index
    can't prove "unchanged", the exact download + SHA-256 check below runs
    exactly as before."""

    table_slug = lookups.slugify(table.name)
    if index is not None and index.has(table.source) and (not table.metadata or index.has(table.metadata)):
        # Both files exist (the listing says so), so a dry run still catches
        # a missing file: has() False falls through to read_input below.
        registered = lookups.get_table(storage, table_id)
        if registered is None:
            return "new table"
        if (registered["table_name"], registered["schema_name"]) != (table.name, table.schema):
            return "table name or schema changed"
        prefix = paths.raw_source_prefix(dept_id, ds_slug, table_slug)
        if index.same_as_latest_archive(table.source, prefix, metadata=False) and (
            not table.metadata or index.same_as_latest_archive(table.metadata, prefix, metadata=True)
        ):
            return _tagging_reason(_taggable_blank_count(storage, dept_id, ds_slug, table_slug))

    source_bytes, _ = inputs.read_input(storage, table.source)  # first, so a dry run also catches a missing file
    registered = lookups.get_table(storage, table_id)
    if registered is None:
        return "new table"
    if (registered["table_name"], registered["schema_name"]) != (table.name, table.schema):
        return "table name or schema changed"
    prefix = paths.raw_source_prefix(dept_id, ds_slug, table_slug)
    if inputs.sha256(source_bytes) != _latest_archived_sha(storage, prefix, metadata=False):
        return "source file changed"
    if table.metadata:
        metadata_bytes, _ = inputs.read_input(storage, table.metadata)
        if inputs.sha256(metadata_bytes) != _latest_archived_sha(storage, prefix, metadata=True):
            return "metadata file changed"
    return _tagging_reason(_taggable_blank_count(storage, dept_id, ds_slug, table_slug))


def _ensure_department(storage: ObjectStorage, dept: DepartmentEntry, dry_run: bool) -> None:
    existing = next(
        (r for r in (storage.read_csv(lookups.DEPARTMENTS_PATH) if storage.exists(lookups.DEPARTMENTS_PATH) else [])
         if r["department_id"] == dept.id),
        None,
    )
    if (
        existing
        and existing["department_name"] == dept.name
        and (not dept.description or existing.get("department_description", "") == dept.description)
    ):
        return
    if dry_run:
        logger.info(f"[dry run] would register department {dept.id} ({dept.name})")
        return
    lookups.register_department(storage, dept.id, dept.name, dept.description)


def _ingest_dataset(
    storage: ObjectStorage,
    dept: DepartmentEntry,
    ds: DatasetEntry,
    dry_run: bool,
    reclassify: bool = False,
    executor: Executor | None = None,
    index: ChangeIndex | None = None,
) -> list[Outcome]:
    ds_slug = lookups.slugify(ds.name)
    outcomes: list[Outcome] = []

    if ds.field_dictionary:
        label = f"{dept.id}.{ds_slug}.* (field dictionary)"
        check_started = None
        try:
            check_started = time.perf_counter()
            source_prefix = paths.dataset_source_prefix(dept.id, ds_slug)
            if index is not None and index.same_as_latest_archive(ds.field_dictionary, source_prefix, metadata=False):
                changed = False  # proven identical from listings -- nothing downloaded
            else:
                data, _ = inputs.read_input(storage, ds.field_dictionary)
                previous = _latest_archived_sha(storage, source_prefix, metadata=False)
                changed = inputs.sha256(data) != previous
            logger.info(
                f"Stage timing: stage=change_check dataset_id={dept.id}.{ds_slug} "
                f"elapsed_ms={(time.perf_counter() - check_started) * 1000:.1f}"
            )
            check_started = None
            tagging_reason = None if changed else _tagging_reason(_dataset_taggable_blank_count(storage, dept.id, ds_slug))
            if not changed and not reclassify and not tagging_reason:
                outcomes.append(Outcome(label, "unchanged"))
            elif dry_run:
                reason = "field dictionary changed or new" if changed else tagging_reason or "reclassify requested"
                outcomes.append(Outcome(label, "would ingest", detail=reason))
            else:
                results = run_field_dictionary(
                    department=dept.id, dataset=ds.name, source_file=ds.field_dictionary,
                    storage=storage, reclassify=reclassify, executor=executor,
                )
                if results:
                    for table_name, result in results.items():
                        table_id = f"{dept.id}.{ds_slug}.{lookups.slugify(table_name)}"
                        status = result.get("status")
                        if status == "ok":
                            column_count = result.get("column_count")
                            detail = f"field dictionary; {column_count} columns" if column_count is not None else "field dictionary"
                            outcomes.append(Outcome(table_id, "ingested", detail=detail))
                        else:
                            detail = result.get("error") or "field dictionary returned no success status"
                            outcomes.append(Outcome(table_id, "failed", detail=detail))
                else:
                    outcomes.append(Outcome(label, "ingested", detail="0 table(s)"))
        except Exception as exc:  # noqa: BLE001 -- report and carry on with other tables
            if check_started is not None:
                logger.info(
                    f"Stage timing: stage=change_check dataset_id={dept.id}.{ds_slug} "
                    f"elapsed_ms={(time.perf_counter() - check_started) * 1000:.1f}"
                )
            outcomes.append(Outcome(label, "failed", detail=str(exc)))
        if not dry_run:
            outcomes.extend(_set_field_dictionary_display_names(storage, dept, ds, ds_slug, outcomes))

    def ingest_table(table) -> Outcome:
        table_id = f"{dept.id}.{ds_slug}.{lookups.slugify(table.name)}"
        try:
            check_started = time.perf_counter()
            try:
                reason = _table_needs_ingest(storage, dept.id, ds_slug, table, table_id, index=index)
            finally:
                logger.info(
                    f"Stage timing: stage=change_check table_id={table_id} "
                    f"elapsed_ms={(time.perf_counter() - check_started) * 1000:.1f}"
                )
            if reclassify:
                reason = f"{reason}; reclassify requested" if reason else "reclassify requested"
            if reason is None:
                return Outcome(table_id, "unchanged")
            if dry_run:
                return Outcome(table_id, "would ingest", detail=reason)
            result = run(
                department=dept.id, dataset=ds.name, table_name=table.name, source_file=table.source,
                storage=storage, source_format=table.format, schema_name=table.schema,
                business_metadata_file=table.metadata, allow_column_removal=table.allow_column_removal,
                reclassify=reclassify,
            )
            return Outcome(table_id, "ingested", detail=f"{reason}; {result['column_count']} columns")
        except Exception as exc:  # noqa: BLE001
            return Outcome(table_id, "failed", detail=str(exc))

    if executor is None:
        table_outcomes = [ingest_table(table) for table in ds.tables]
    else:
        # A table has its own pipeline lock and run-log row. Keeping one
        # shared executor across datasets overlaps S3 parsing and writes
        # without allowing two workers to mutate the same table snapshot.
        table_outcomes = list(executor.map(ingest_table, ds.tables))
    outcomes.extend(table_outcomes)

    if not dry_run:
        lookups.set_dataset_fields(storage, f"{dept.id}.{ds_slug}", dept.id, ds.name, ds.fields)
        successful_tables = {outcome.table_id for outcome in table_outcomes if outcome.ingest in {"ingested", "unchanged"}}
        for table in ds.tables:
            table_id = f"{dept.id}.{ds_slug}.{lookups.slugify(table.name)}"
            if table_id in successful_tables:
                lookups.set_table_display_name(storage, table_id, table.display_name)
    return outcomes


def _set_field_dictionary_display_names(
    storage: ObjectStorage, dept: DepartmentEntry, ds: DatasetEntry, ds_slug: str, outcomes: list[Outcome]
) -> list[Outcome]:
    """Give a field-dictionary dataset's tables their display names.

    Its tables come from the file, so catalog.yaml can't list them with a
    `display_name`. Instead: a name in `table_display_names` wins; otherwise a
    dataset with exactly ONE table lends that table its own display_name (the
    table is the dataset); otherwise the table has none. Like every catalog
    field, a name removed from catalog.yaml is cleared, not kept.

    Runs on unchanged files too, so a renamed table shows up without
    re-ingesting. Only rows whose name actually changes are written. Returns a
    `failed` outcome per `table_display_names` key that matches no table, so a
    typo is visible instead of silently labelling nothing."""

    dataset_id = f"{dept.id}.{ds_slug}"
    try:
        registered = {
            row["table_id"]: row
            for row in (storage.read_csv(lookups.TABLES_PATH) if storage.exists(lookups.TABLES_PATH) else [])
            if row.get("dataset_id") == dataset_id and not row.get("deleted")
        }
        ingested_now = [o.table_id for o in outcomes if o.ingest == "ingested" and o.table_id.startswith(f"{dataset_id}.")
                        and not o.table_id.endswith("(field dictionary)")]
        # This run's ingest is the current truth about which tables the file holds;
        # an unchanged file means the registry already has it.
        table_ids = ingested_now or list(registered)
        if not table_ids:
            return []
        by_slug = {table_id[len(dataset_id) + 1:]: table_id for table_id in table_ids}
        inherited = ds.fields.get("display_name", "") if len(table_ids) == 1 else ""

        problems = [
            Outcome(f"{dataset_id}.{slug}", "failed",
                    detail=f"table_display_names: '{slug}' is not a table in this field dictionary "
                           f"(tables: {', '.join(sorted(by_slug))})")
            for slug in ds.table_display_names if slug not in by_slug
        ]
        for slug, table_id in by_slug.items():
            wanted = ds.table_display_names.get(slug) or inherited
            current = registered.get(table_id, {}).get("display_name") if table_id in registered else None
            if current != wanted:
                lookups.set_table_display_name(storage, table_id, wanted, missing_ok=True)
        return problems
    except Exception as exc:  # noqa: BLE001 -- a display name must never fail the dataset
        return [Outcome(f"{dataset_id}.* (display names)", "failed", detail=str(exc))]


def _tables_to_publish(
    storage: ObjectStorage, departments: list[DepartmentEntry], publish_only: bool, only_department: str | None = None
) -> list[tuple[str, bool]]:
    """(table_id, allow_category_below_columns) for every table to publish."""

    registered = storage.read_csv(lookups.TABLES_PATH) if storage.exists(lookups.TABLES_PATH) else []
    if only_department:
        registered = [r for r in registered if r["dataset_id"].split(".")[0] == only_department]
    flags = {f"{d.id}.{lookups.slugify(ds.name)}": ds.allow_category_below_columns for d in departments for ds in d.datasets}
    if publish_only:  # restore: everything storage knows about
        return [(r["table_id"], flags.get(r["dataset_id"], False)) for r in registered]

    wanted: list[tuple[str, bool]] = []
    for dept in departments:
        for ds in dept.datasets:
            ds_id = f"{dept.id}.{lookups.slugify(ds.name)}"
            if ds.field_dictionary:  # its tables are whatever the file contained
                wanted += [(r["table_id"], ds.allow_category_below_columns) for r in registered if r["dataset_id"] == ds_id]
            wanted += [(f"{ds_id}.{lookups.slugify(t.name)}", ds.allow_category_below_columns) for t in ds.tables]
    return list(dict.fromkeys(wanted))


def _record_publish(storage: ObjectStorage, table_id: str, status: str, error: str = "") -> None:
    """Record sync's own publish outcome on the run log row.

    sync() ingests through run() *without* an OpenMetadata client (so the row
    is written as `unpublished`) and publishes afterwards, itself -- without
    this, every run synced this way stayed `unpublished` in `_lookups/runs.csv`
    forever and `republish` kept offering snapshots that were in fact live.
    A broken log row must never fail the sync, so problems are logged only."""

    run = lookups.latest_snapshot_run(storage, table_id)
    if run is None or not run.get("run_id"):
        return
    if run.get("publish_status") == status and (run.get("error") or "") == error:
        return  # already says this -- don't rewrite runs.csv for nothing
    try:
        lookups.update_run(storage, run["run_id"], publish_status=status, error=error)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Could not record publish_status={status} for {table_id} in "
                     f"{lookups.RUNS_PATH}: {exc}")


def _ingest_all(
    storage: ObjectStorage,
    dataset_jobs: list[tuple[DepartmentEntry, DatasetEntry]],
    dry_run: bool,
    reclassify: bool,
    parallel_dictionaries: bool,
    max_workers: int,
    field_dictionary_workers: int,
    outcomes: dict[str, Outcome],
    index: ChangeIndex | None = None,
) -> None:
    """Ingest every dataset through one bounded table pool, recording each
    table's Outcome in `outcomes`."""

    if not parallel_dictionaries:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for dept, ds in dataset_jobs:
                for outcome in _ingest_dataset(
                    storage, dept, ds, dry_run, reclassify=reclassify, executor=executor, index=index
                ):
                    outcomes[outcome.table_id] = outcome
        return

    # Field dictionaries write distinct datasets, with shared registry
    # files protected by lookups' locks. Their per-table runs share
    # the table pool (no nested pool: a dictionary worker submits and
    # waits, table workers never submit back), so a big dictionary
    # file and ordinary tables overlap without oversubscribing Wasabi.
    with ThreadPoolExecutor(max_workers=field_dictionary_workers) as dictionary_executor, \
            ThreadPoolExecutor(max_workers=max_workers) as table_executor:
        scheduled: list[list[Outcome] | Future[list[Outcome]]] = []
        for dept, ds in dataset_jobs:
            if ds.field_dictionary:
                scheduled.append(dictionary_executor.submit(
                    _ingest_dataset, storage, dept, ds, dry_run,
                    reclassify=reclassify, executor=table_executor, index=index,
                ))
            else:
                scheduled.append(_ingest_dataset(
                    storage, dept, ds, dry_run,
                    reclassify=reclassify, executor=table_executor, index=index,
                ))
        for result in scheduled:
            job_outcomes = result.result() if isinstance(result, Future) else result
            for outcome in job_outcomes:
                outcomes[outcome.table_id] = outcome


def sync(
    storage: ObjectStorage,
    departments: list[DepartmentEntry],
    client: OpenMetadata | None = None,
    setup=None,
    dry_run: bool = False,
    publish_only: bool = False,
    only_department: str | None = None,
    reclassify: bool = False,
    max_workers: int | None = None,
    field_dictionary_workers: int | None = None,
    publish_workers: int | None = None,
    client_future: Future | None = None,
) -> list[Outcome]:
    """Run the steps in the module docstring. `setup` is the OpenMetadata
    setup callable (custom properties); `client` None = storage only.
    `only_department` limits every step to that one department.
    `reclassify` force-re-ingests even unchanged files so pipeline.run's
    reclassify=True re-derives classification/tag under the current
    AUTO_* rules (use after fixing curate.py; see pipeline.run).

    Concurrency is generic, so it applies to every department in
    catalog.yaml (and any department added later):
      * `max_workers` -- tables ingested at once (SYNC_MAX_WORKERS, 8)
      * `field_dictionary_workers` -- dictionary datasets parsed at once
        (SYNC_FIELD_DICTIONARY_WORKERS, 4); each dictionary's own tables
        share the table pool above
      * `publish_workers` -- bounded OpenMetadata preparation/readback workers
        (SYNC_PUBLISH_WORKERS, 4). Table upserts use synchronous size-bounded
        batches; publish.py serializes shared parent creation."""

    # Refused before the first storage read: a sync pointed at the company
    # Wasabi (dev/ or prod/) may only run on the branch that owns it -- main
    # for development, the production branch for production. A CLI run has
    # already been checked by load_env(); this catches a direct sync() call
    # built from settings left over in the shell.
    check_sync_branch()

    if only_department:
        if not publish_only and not any(d.id == only_department for d in departments):
            raise ValueError(f"Department '{only_department}' isn't in catalog.yaml")
        departments = [d for d in departments if d.id == only_department]

    if reclassify and not only_department:
        raise ValueError("reclassify needs --department: re-deriving classifications for every department would rewrite other teams' snapshots")

    if publish_workers is None:
        try:
            publish_workers = int(os.environ.get("SYNC_PUBLISH_WORKERS", "4"))
        except ValueError as exc:
            raise ValueError("SYNC_PUBLISH_WORKERS must be a positive integer") from exc
    if publish_workers < 1:
        raise ValueError("publish_workers must be a positive integer")

    dataset_jobs: list[tuple[DepartmentEntry, DatasetEntry]] = []
    parallel_dictionaries = False
    if not publish_only:
        if max_workers is None:
            try:
                max_workers = int(os.environ.get("SYNC_MAX_WORKERS", "8"))
            except ValueError as exc:
                raise ValueError("SYNC_MAX_WORKERS must be a positive integer") from exc
        if max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if field_dictionary_workers is None:
            try:
                field_dictionary_workers = int(os.environ.get("SYNC_FIELD_DICTIONARY_WORKERS", "4"))
            except ValueError as exc:
                raise ValueError("SYNC_FIELD_DICTIONARY_WORKERS must be a positive integer") from exc
        if field_dictionary_workers < 1:
            raise ValueError("field_dictionary_workers must be a positive integer")

        dataset_jobs = [(dept, ds) for dept in departments for ds in dept.datasets]
        dictionary_jobs = [(dept, ds) for dept, ds in dataset_jobs if ds.field_dictionary]
        # A separate dictionary pool only pays off when there are at least
        # two dictionary datasets; one dictionary already parallelizes its
        # own tables through the shared table pool. Both were previously
        # local-only while being benchmarked; the registry's per-path locks
        # (and per-table pipeline locks) are what make this safe on dev/prod.
        parallel_dictionaries = field_dictionary_workers > 1 and len(dictionary_jobs) > 1

    if client is not None and not dry_run:
        # Only a run that really publishes loads the SDK (see the import note
        # at the top of this module).
        from src.schema_registry.openmetadata.publish import publish_table, publish_tables

    if client is not None and setup is not None and not dry_run:
        setup()
    # With `client_future`, the SDK import, client and setup are being made on
    # another thread (see _main); they're only waited for at the publish step.

    outcomes: dict[str, Outcome] = {}
    if not publish_only:
        # Department registration is deliberately serialized. Table ingestion
        # is independent and protected by per-table locks, so it can safely
        # share a bounded pool across all datasets. Publication remains below
        # this block and ordered to avoid concurrent OpenMetadata mutations.
        for dept in departments:
            _ensure_department(storage, dept, dry_run)
        # Registry rows (datasets/tables/runs.csv) from every table below are
        # written once per file when this block ends, instead of a locked
        # read-modify-write per table -- see lookups.batched(). Publishing
        # starts after the block, so it reads the fully updated registry.
        with lookups.batched(storage):
            # One listing per department folder answers "unchanged?" for every
            # table without downloading anything (see change_index.py).
            _ingest_all(storage, dataset_jobs, dry_run, reclassify, parallel_dictionaries,
                        max_workers, field_dictionary_workers, outcomes, index=ChangeIndex(storage))

    openmetadata_error = ""
    if client_future is not None:
        # Normally already finished: ingestion against Wasabi takes longer
        # than loading the SDK. Storage is written either way, so a failure
        # here marks every table's publish as failed (the next sync, or
        # `republish`, publishes them) instead of losing the ingest.
        started = time.perf_counter()
        try:
            client = client_future.result()
        except Exception as exc:  # noqa: BLE001
            openmetadata_error = f"OpenMetadata unavailable: {type(exc).__name__}: {exc}"
            logger.error(openmetadata_error)
        logger.info(
            f"Stage timing: stage=openmetadata_wait elapsed_ms={(time.perf_counter() - started) * 1000:.1f}"
        )
        if client is not None and not dry_run:
            from src.schema_registry.openmetadata.publish import publish_table, publish_tables

    # Each table's publish outcome goes into `recorded` and is written to
    # runs.csv in ONE locked update afterwards, and the registry files the
    # publisher reads per table (tables/datasets/departments.csv) come from a
    # per-run cache: lookups.batched(). Before, each table did its own locked
    # read-modify-write of runs.csv one after another -- ~70 s of a 20-table
    # publish on Dev Wasabi. The table data itself (curated snapshots) is
    # still read from storage for every table.
    recorded: dict[str, tuple[str, str]] = {}
    with lookups.batched(storage):
        targets = _tables_to_publish(storage, departments, publish_only, only_department)
        publish_jobs = [
            (table_id, allow_category, outcomes.setdefault(table_id, Outcome(table_id)))
            for table_id, allow_category in targets
        ]

        if openmetadata_error:
            for table_id, _, outcome in publish_jobs:
                if outcome.ingest == "failed":
                    outcome.publish = "skipped"
                    continue
                outcome.publish = "failed"
                outcome.detail = f"{outcome.detail}; publish: {openmetadata_error}".lstrip("; ")
                if not dry_run:
                    recorded[table_id] = ("failed", openmetadata_error)

        def publish_one(job: tuple[str, bool, Outcome]) -> Outcome:
            table_id, allow_category, outcome = job
            if outcome.ingest == "failed":
                outcome.publish = "skipped"
            elif client is None or dry_run:
                outcome.publish = "skipped" if client is None else "would publish"
            else:
                try:
                    publish_table(client, storage, table_id, allow_category_below_columns=allow_category)
                    outcome.publish = "published"
                    recorded[table_id] = ("published", "")
                except Exception as exc:  # noqa: BLE001
                    outcome.publish = "failed"
                    outcome.detail = f"{outcome.detail}; publish: {exc}".lstrip("; ")
                    recorded[table_id] = ("failed", f"{type(exc).__name__}: {exc}")
            return outcome

        eligible_jobs = [job for job in publish_jobs if job[2].ingest != "failed"]
        if openmetadata_error:
            pass  # every table already marked failed above
        elif client is not None and not dry_run and len(eligible_jobs) > 1:
            try:
                batch_results = publish_tables(
                    client,
                    storage,
                    [(table_id, allow_category) for table_id, allow_category, _ in eligible_jobs],
                    max_workers=publish_workers,
                )
            except Exception as exc:  # noqa: BLE001 -- retain sync's per-table failure reporting
                batch_results = {
                    table_id: {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
                    for table_id, _, _ in eligible_jobs
                }
            for table_id, _, outcome in publish_jobs:
                if outcome.ingest == "failed":
                    outcome.publish = "skipped"
                    continue
                result = batch_results.get(
                    table_id,
                    {"status": "failed", "error": "bulk publisher returned no result for this table"},
                )
                if result.get("status") == "published":
                    outcome.publish = "published"
                    recorded[table_id] = ("published", "")
                else:
                    error = result.get("error") or "bulk publisher returned an unsuccessful status"
                    outcome.publish = "failed"
                    outcome.detail = f"{outcome.detail}; publish: {error}".lstrip("; ")
                    recorded[table_id] = ("failed", error)
        else:
            for job in publish_jobs:
                publish_one(job)

    try:
        changed = lookups.record_publish_outcomes(storage, recorded)
        if recorded:
            logger.info(f"Run log: publish outcome recorded for {changed} of {len(recorded)} table(s) in one update")
    except Exception as exc:  # noqa: BLE001 -- a broken log row must never fail the sync
        logger.error(f"Could not record publish outcomes in {lookups.RUNS_PATH}: {exc}")

    if not publish_only and not only_department:
        listed = {table_id for table_id, _ in targets}
        extra = sorted(r["table_id"] for r in (storage.read_csv(lookups.TABLES_PATH) if storage.exists(lookups.TABLES_PATH) else [])
                       if r["table_id"] not in listed)
        if extra:
            logger.warning(f"In storage but not in catalog.yaml (not published by sync): {', '.join(extra)}")
    return list(outcomes.values())


def print_summary(outcomes: list[Outcome]) -> None:
    width = max([len(o.table_id) for o in outcomes] + [5])
    print(f"\n{'TABLE':<{width}}  {'INGEST':<13} {'PUBLISH':<14} DETAIL")
    for o in outcomes:
        print(f"{o.table_id:<{width}}  {o.ingest:<13} {o.publish:<14} {o.detail}")
    failed = sum("failed" in (o.ingest, o.publish) for o in outcomes)
    print(f"\n{len(outcomes)} table(s), {failed} failed")


def _check_openmetadata_reachable(host_port: str) -> None:
    """The same quick check get_client() starts with, without importing the
    SDK, so a real sync still refuses to start (nothing written) when
    OpenMetadata is down."""

    import requests

    try:
        requests.get(f"{(host_port or '').rstrip('/')}/v1/system/version", timeout=8)
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.MissingSchema,
            requests.exceptions.InvalidURL) as exc:
        raise requests.exceptions.ConnectionError(f"OpenMetadata at {host_port} isn't reachable") from exc


def _load_openmetadata_client(host_port: str, token: str) -> "OpenMetadata":
    """Background-thread job: import the SDK, build the client, run setup."""

    started = time.perf_counter()
    from src.schema_registry.openmetadata.publish import get_client
    from src.schema_registry.openmetadata.setup_custom_properties import setup as setup_custom_properties

    client = get_client(host_port=host_port, jwt_token=token)
    setup_custom_properties(host_port=host_port, jwt_token=token)
    logger.info(
        f"Stage timing: stage=openmetadata_load elapsed_ms={(time.perf_counter() - started) * 1000:.1f}"
    )
    return client


def _main(argv: list[str]) -> int:
    from src.storage import storage_from_env
    from src.storage.backup import backup_after_run
    from src.utils.cli import confirm_changes
    from src.utils.config import load_env

    parser = argparse.ArgumentParser(prog="python3 -m src.schema_registry.sync", description=__doc__.split("\n\n")[0])
    parser.add_argument("--catalog", default=os.path.join(os.path.dirname(__file__), "..", "..", "catalog.yaml"))
    parser.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    parser.add_argument("--publish-only", action="store_true", help="republish every table already in storage")
    parser.add_argument("--department", help="only this department (e.g. pwd)")
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="maximum parallel table ingestions (default: SYNC_MAX_WORKERS or 8)",
    )
    parser.add_argument(
        "--field-dictionary-workers",
        type=int,
        default=None,
        help="maximum concurrent field-dictionary datasets (default: SYNC_FIELD_DICTIONARY_WORKERS or 4)",
    )
    parser.add_argument(
        "--publish-workers",
        type=int,
        default=None,
        help="maximum concurrent OpenMetadata publishes (default: SYNC_PUBLISH_WORKERS or 4; "
             "use 1 for strictly serial publishing)",
    )
    parser.add_argument(
        "--reclassify", action="store_true",
        help="force re-ingest of unchanged files so stored auto classification/tag values are "
             "re-derived from the current curate.py rules (requires --department)",
    )
    args = parser.parse_args(argv)
    if args.reclassify and not args.department:
        parser.error("--reclassify requires --department (it would rewrite every department's snapshots)")

    load_env()
    storage = storage_from_env()
    departments = load_catalog(args.catalog)
    if not args.dry_run:
        which = f"department '{args.department}'" if args.department else "every department"
        confirm_changes(f"sync {which} in catalog.yaml -- "
                        + ("republish what's stored" if args.publish_only else "store in Wasabi and publish"))

    client = setup = client_future = None
    host, token = os.environ.get("OPENMETADATA_HOST_PORT"), os.environ.get("OPENMETADATA_JWT_TOKEN")
    if token and args.dry_run:
        from src.schema_registry.openmetadata.publish import get_client

        client = get_client(host_port=host, jwt_token=token)
    elif token:
        # A real upload: fail fast if OpenMetadata is down (0.1 s, before any
        # storage write, same as before), then load the SDK (~6 s), build the
        # client and run setup on a background thread while ingestion talks
        # to Wasabi. sync() waits for it only when it reaches publishing.
        _check_openmetadata_reachable(host)
        loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="openmetadata-load")
        client_future = loader.submit(_load_openmetadata_client, host, token)
        loader.shutdown(wait=False)
    else:
        logger.warning("No OpenMetadata token for this ENVIRONMENT -- storage only, nothing published.")

    outcomes = sync(
        storage, departments, client=client, setup=setup, client_future=client_future,
        dry_run=args.dry_run, publish_only=args.publish_only, only_department=args.department,
        reclassify=args.reclassify, max_workers=args.workers,
        field_dictionary_workers=args.field_dictionary_workers,
        publish_workers=args.publish_workers,
    )
    print_summary(outcomes)
    failed = any("failed" in (o.ingest, o.publish) for o in outcomes)
    backed_up = args.dry_run or backup_after_run(storage)
    return 1 if failed or not backed_up else 0


if __name__ == "__main__":
    from src.utils.cli import run_cli

    sys.exit(run_cli("sync", _main, sys.argv[1:]))
