import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from metadata.generated.schema.entity.data.table import Table

import src.schema_registry.sync as sync_module
from src.schema_registry.catalog import parse_catalog
from src.schema_registry.openmetadata.publish import _unwrap
from src.schema_registry.registry import lookups
from src.schema_registry.sync import sync
from src.storage.local import LocalObjectStorage
from src.utils import config

_CATALOG = """
departments:
  pwd:
    name: Public Works Department
    description: Department overview.
    datasets:
      vishwakarma:
        category: CAT-3
        owner: PWD IT Cell
        steward: PWD Data Cell
        tables:
          works:
            source: storage:inputs/pwd/works.txt
          tenders:
            source: storage:inputs/pwd/tenders.txt
"""


def _fake_client():
    client = MagicMock()
    persisted = {}

    def _get_by_name(entity, fqn, fields=None):
        if entity is Table and fqn in persisted:
            return persisted[fqn]
        raise Exception("Entity not found")

    def _create_or_update(request):
        entity = MagicMock()
        name = _unwrap(getattr(request, "name", None))
        parent = _unwrap(getattr(request, "service", None) or getattr(request, "database", None)
                         or getattr(request, "databaseSchema", None) or getattr(request, "classification", None))
        entity.fullyQualifiedName = f"{parent}.{name}" if parent else str(name)
        entity.name = name
        entity.columns = getattr(request, "columns", None)
        return entity

    def _bulk_upsert(bulk_request):
        successes = []
        for request in bulk_request.tables:
            name = _unwrap(request.name)
            schema = _unwrap(request.databaseSchema)
            fqn = f"{schema}.{name}"
            entity = MagicMock()
            entity.fullyQualifiedName = fqn
            entity.id = fqn
            entity.name = name
            entity.columns = request.columns
            persisted[fqn] = entity
            # A successful row's `request` is the persisted entity's own fqn
            # as a plain string -- matches a live OpenMetadata 2.0.2 instance,
            # not an echo of the submitted request (see publish.py's
            # _bulk_response_fqn and the bulk-publish checkpoint in README.md).
            successes.append(SimpleNamespace(request=fqn, status=200, message=None))
        return SimpleNamespace(successRequest=successes, failedRequest=[])

    client.get_by_name.side_effect = _get_by_name
    client.create_or_update.side_effect = _create_or_update
    client.bulk_create_or_update_tables.side_effect = _bulk_upsert
    return client


def _published_tables(client):
    from_bulk = [
        _unwrap(request.name)
        for call in client.bulk_create_or_update_tables.call_args_list
        for request in call.args[0].tables
    ]
    from_single = [
        _unwrap(c.args[0].name) for c in client.create_or_update.call_args_list
        if getattr(c.args[0], "columns", None) is not None
    ]
    return sorted(from_bulk + from_single)


def _published_column_names(client):
    requests = [
        request
        for call in client.bulk_create_or_update_tables.call_args_list
        for request in call.args[0].tables
    ]
    requests.extend(
        call.args[0] for call in client.create_or_update.call_args_list
        if getattr(call.args[0], "columns", None) is not None
    )
    return {
        _unwrap(request.name): [_unwrap(column.name) for column in request.columns]
        for request in requests
    }


@pytest.fixture
def storage(tmp_path):
    s = LocalObjectStorage(tmp_path / "storage")
    s.write_bytes("inputs/pwd/works.txt", b"work_id integer NOT NULL, total_cost numeric")
    s.write_bytes("inputs/pwd/tenders.txt", b"tender_id integer NOT NULL, firm_pannumber character varying(10)")
    return s


def _by_table(outcomes):
    return {o.table_id: o for o in outcomes}


def test_first_sync_fills_storage_and_openmetadata_from_nothing(storage):
    client, setup = _fake_client(), MagicMock()

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=client, setup=setup))

    setup.assert_called_once()
    assert lookups.department_exists(storage, "pwd")
    assert lookups.department_description(storage, "pwd") == "Department overview."
    assert {t: (o.ingest, o.publish) for t, o in outcomes.items()} == {
        "pwd.vishwakarma.works": ("ingested", "published"),
        "pwd.vishwakarma.tenders": ("ingested", "published"),
    }
    assert _published_tables(client) == ["tenders", "works"]
    row = lookups.get_dataset(storage, "pwd.vishwakarma")
    assert (row["category"], row["owner"]) == ("CAT-3", "PWD IT Cell")
    assert row["steward"] == "PWD Data Cell"


def test_second_sync_changes_nothing_in_storage_but_still_publishes(storage):
    """Unchanged files aren't re-ingested -- but everything is published
    again, so a wiped OpenMetadata is refilled by the same command."""

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())
    files_before = storage.list("department/")
    client = _fake_client()

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=client))

    assert {o.ingest for o in outcomes.values()} == {"unchanged"}
    assert storage.list("department/") == files_before
    assert _published_tables(client) == ["tenders", "works"]


def test_adding_dataset_keeps_existing_openmetadata_tables_and_columns(storage):
    client = _fake_client()
    initial = parse_catalog(_CATALOG)
    sync(storage, initial, client=client)
    old_columns = _published_column_names(client)

    storage.write_bytes("inputs/pwd/sitemst.txt", b"site_id integer NOT NULL")
    expanded_catalog = parse_catalog(
        _CATALOG.replace(
            "          tenders:\n            source: storage:inputs/pwd/tenders.txt\n",
            "          tenders:\n            source: storage:inputs/pwd/tenders.txt\n"
            "      sitemst:\n"
            "        tables:\n"
            "          SiteMSt:\n"
            "            source: storage:inputs/pwd/sitemst.txt\n"
            "            schema: dbo\n",
        )
    )

    outcomes = _by_table(sync(storage, expanded_catalog, client=client))
    new_columns = _published_column_names(client)

    assert outcomes["pwd.vishwakarma.works"].ingest == "unchanged"
    assert outcomes["pwd.vishwakarma.tenders"].ingest == "unchanged"
    assert outcomes["pwd.sitemst.sitemst"].ingest == "ingested"
    assert new_columns["works"] == old_columns["works"]
    assert new_columns["tenders"] == old_columns["tenders"]
    assert set(_published_tables(client)) == {"SiteMSt", "tenders", "works"}
    client.delete.assert_not_called()


def test_reclassify_reingests_unchanged_files(storage):
    """--reclassify forces the ingest step even when the source SHA hasn't
    changed, so pipeline.run's reclassify=True can re-derive stored
    classifications under the current curate.py rules."""

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    outcomes = _by_table(sync(
        storage, parse_catalog(_CATALOG), client=_fake_client(),
        only_department="pwd", reclassify=True,
    ))

    assert {o.ingest for o in outcomes.values()} == {"ingested"}
    assert all("reclassify requested" in o.detail for o in outcomes.values())
    assert all(o.publish == "published" for o in outcomes.values())


def test_reclassify_requires_a_department(storage):
    """Re-deriving classifications for every department would rewrite other
    teams' snapshots, so the scope must be explicit."""

    with pytest.raises(ValueError, match="reclassify needs --department"):
        sync(storage, parse_catalog(_CATALOG), client=_fake_client(), reclassify=True)


def test_sync_refuses_company_wasabi_off_its_own_branch(storage, monkeypatch):
    """sync() writes to whatever Wasabi folder this process is pointed at, so
    the branch that owns it must be checked out. Caught here as well as in
    load_env(), because sync() can be called directly -- with settings left
    in the shell by an earlier main session -- and would otherwise push to
    the company Wasabi from a feature branch."""

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("WASABI_PREFIX", raising=False)
    monkeypatch.setattr(config, "_current_branch", lambda: "department/agriculture_department")

    with pytest.raises(PermissionError, match="development only runs on 'main'"):
        sync(storage, parse_catalog(_CATALOG), client=_fake_client())


def test_sync_allows_the_account_belonging_to_its_own_branch(storage, monkeypatch):
    """local/ is this branch's own account -- syncing to it is the whole point,
    and no other branch's data is reachable from it."""

    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.delenv("WASABI_PREFIX", raising=False)
    monkeypatch.setattr(config, "_current_branch", lambda: "department/agriculture_department")

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    assert lookups.department_exists(storage, "pwd")


def test_only_the_changed_file_is_reingested(storage):
    sync(storage, parse_catalog(_CATALOG))
    storage.write_bytes("inputs/pwd/works.txt", b"work_id integer NOT NULL, total_cost numeric, district text")

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG)))

    assert outcomes["pwd.vishwakarma.works"].ingest == "ingested"
    assert "source file changed" in outcomes["pwd.vishwakarma.works"].detail
    assert outcomes["pwd.vishwakarma.tenders"].ingest == "unchanged"


def test_changed_metadata_file_triggers_reingest(storage):
    catalog = _CATALOG.replace(
        "source: storage:inputs/pwd/works.txt", "source: storage:inputs/pwd/works.txt\n            metadata: storage:inputs/pwd/works_meta.csv"
    )
    storage.write_bytes("inputs/pwd/works_meta.csv", b"name,business_description\ntotal_cost,Sanctioned cost\n")
    sync(storage, parse_catalog(catalog))
    storage.write_bytes("inputs/pwd/works_meta.csv", b"name,business_description\ntotal_cost,Sanctioned cost in INR\n")

    outcomes = _by_table(sync(storage, parse_catalog(catalog)))

    assert outcomes["pwd.vishwakarma.works"].detail.startswith("metadata file changed")
    curated = storage.read_csv(lookups.latest_curated_snapshot_path(storage, "pwd", "vishwakarma", "works"))
    assert next(r for r in curated if r["name"] == "total_cost")["business_description"] == "Sanctioned cost in INR"


def test_one_bad_table_does_not_stop_the_others(storage):
    storage.write_bytes("inputs/pwd/tenders.txt", b"tender_id integer, tender_id integer")  # duplicate column
    client = _fake_client()

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=client))

    assert outcomes["pwd.vishwakarma.tenders"].ingest == "failed"
    assert "duplicate" in outcomes["pwd.vishwakarma.tenders"].detail
    assert outcomes["pwd.vishwakarma.tenders"].publish == "skipped"
    assert (outcomes["pwd.vishwakarma.works"].ingest, outcomes["pwd.vishwakarma.works"].publish) == ("ingested", "published")


def test_missing_input_file_is_reported_per_table(storage):
    catalog = _CATALOG.replace("inputs/pwd/tenders.txt", "inputs/pwd/not_uploaded.txt")
    outcomes = _by_table(sync(storage, parse_catalog(catalog)))
    assert outcomes["pwd.vishwakarma.tenders"].ingest == "failed"
    assert "upload it first" in outcomes["pwd.vishwakarma.tenders"].detail


def test_removing_a_field_from_the_catalog_clears_it(storage):
    sync(storage, parse_catalog(_CATALOG))
    sync(storage, parse_catalog(_CATALOG.replace("        owner: PWD IT Cell\n", "")))
    assert lookups.get_dataset(storage, "pwd.vishwakarma")["owner"] == ""


def test_dry_run_writes_nothing(storage):
    client, setup = _fake_client(), MagicMock()

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=client, setup=setup, dry_run=True))

    assert {o.ingest for o in outcomes.values()} == {"would ingest"}
    assert storage.list("department/") == [] and not storage.exists(lookups.DEPARTMENTS_PATH)
    setup.assert_not_called()
    assert client.create_or_update.call_count == 0


def test_dry_run_reports_a_file_not_uploaded_yet(storage):
    (storage.root / "inputs/pwd/works.txt").unlink()

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), dry_run=True))

    assert outcomes["pwd.vishwakarma.works"].ingest == "failed"
    assert "upload it first" in outcomes["pwd.vishwakarma.works"].detail


def test_publish_only_restores_every_stored_table_without_ingesting(storage):
    sync(storage, parse_catalog(_CATALOG))
    files_before = storage.list("department/")
    client = _fake_client()

    outcomes = sync(storage, [], client=client, publish_only=True)  # works even without a catalog entry

    assert storage.list("department/") == files_before
    assert sorted(o.table_id for o in outcomes if o.publish == "published") == [
        "pwd.vishwakarma.tenders", "pwd.vishwakarma.works",
    ]


def test_table_dropped_from_catalog_is_not_published(storage):
    sync(storage, parse_catalog(_CATALOG))
    catalog = _CATALOG.replace("          tenders:\n            source: storage:inputs/pwd/tenders.txt\n", "")
    client = _fake_client()

    sync(storage, parse_catalog(catalog), client=client)

    assert _published_tables(client) == ["works"]


def test_category_below_columns_still_publishes(storage):
    catalog = _CATALOG.replace("CAT-3", "CAT-1")  # tenders has firm_pannumber (auto CAT-3)
    outcomes = _by_table(sync(storage, parse_catalog(catalog), client=_fake_client()))
    assert outcomes["pwd.vishwakarma.tenders"].publish == "published"


def test_field_dictionary_dataset(storage):
    storage.write_bytes(
        "inputs/welfare/dict.csv",
        b"Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n"
        b"cmsvy_bride,bride_name,Name,Text,Y\ncmsvy_bank,account_no,Account,Numeric (12 Digits),Y\n",
    )
    catalog = parse_catalog(
        "departments:\n  welfare:\n    name: Social Welfare\n    datasets:\n      cmsvy:\n"
        "        field_dictionary: storage:inputs/welfare/dict.csv\n"
    )
    client = _fake_client()

    first = sync(storage, catalog, client=client)
    second = sync(storage, catalog, client=_fake_client())

    assert {o.table_id for o in first} == {"welfare.cmsvy.cmsvy_bride", "welfare.cmsvy.cmsvy_bank"}
    assert all(o.ingest == "ingested" for o in first)
    assert second[0].ingest == "unchanged"
    assert _published_tables(client) == ["cmsvy_bank", "cmsvy_bride"]


def test_sync_records_the_publish_outcome_on_the_run_row(storage):
    """sync() ingests through run() *without* a client -- so the run row is
    written as `unpublished` -- and publishes afterwards, itself. That publish
    has to land on the row, or runs.csv forever claims the snapshot never
    reached OpenMetadata and republish keeps offering a table that is live."""

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    runs = {r["table_id"]: r for r in storage.read_csv(lookups.RUNS_PATH)}
    assert runs["pwd.vishwakarma.works"]["publish_status"] == "published"
    assert runs["pwd.vishwakarma.works"]["error"] == ""
    assert runs["pwd.vishwakarma.tenders"]["publish_status"] == "published"


def test_sync_records_a_failed_publish_on_the_run_row(storage):
    """A publish that blows up is recorded as `failed` (with the error), the
    vocabulary pipeline.run() uses -- so republish picks the snapshot up."""

    client = _fake_client()
    client.create_or_update.side_effect = RuntimeError("server said no")

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=client))

    assert outcomes["pwd.vishwakarma.works"].publish == "failed"
    runs = {r["table_id"]: r for r in storage.read_csv(lookups.RUNS_PATH)}
    assert runs["pwd.vishwakarma.works"]["publish_status"] == "failed"
    assert "server said no" in runs["pwd.vishwakarma.works"]["error"]
    # the snapshot itself survived, so `republish` can still fix it
    assert lookups.latest_snapshot_run(storage, "pwd.vishwakarma.works")["publish_status"] == "failed"


_FIELD_DICTIONARY_CATALOG = """
departments:
  irrigation:
    name: Irrigation Department
    datasets:
      water:
        field_dictionary: storage:inputs/irrigation/water.csv
      canals:
        field_dictionary: storage:inputs/irrigation/canals.csv
"""


def _seed_field_dictionary_files(storage):
    for name in ("water", "canals"):
        storage.write_bytes(
            f"inputs/irrigation/{name}.csv",
            b"Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n"
            + f"{name},field,Description,Text,Y\n".encode(),
        )


def test_field_dictionary_datasets_run_concurrently_only_in_local_only_mode(storage, monkeypatch):
    _seed_field_dictionary_files(storage)
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("LOCAL_ONLY", "1")
    barrier = threading.Barrier(2)
    worker_threads = set()
    thread_lock = threading.Lock()

    def run_dictionary(**kwargs):
        with thread_lock:
            worker_threads.add(threading.get_ident())
        barrier.wait(timeout=5)
        return {}

    monkeypatch.setattr(sync_module, "run_field_dictionary", run_dictionary)

    outcomes = sync(
        storage, parse_catalog(_FIELD_DICTIONARY_CATALOG),
        field_dictionary_workers=2,
    )

    assert len(worker_threads) == 2
    assert len(outcomes) == 2
    assert {outcome.ingest for outcome in outcomes} == {"ingested"}


def test_field_dictionary_ingestion_can_be_forced_serial(storage, monkeypatch):
    _seed_field_dictionary_files(storage)
    monkeypatch.delenv("SYNC_FIELD_DICTIONARY_WORKERS", raising=False)
    worker_threads = []
    main_thread = threading.get_ident()

    def run_dictionary(**kwargs):
        worker_threads.append(threading.get_ident())
        return {}

    monkeypatch.setattr(sync_module, "run_field_dictionary", run_dictionary)

    sync(storage, parse_catalog(_FIELD_DICTIONARY_CATALOG), field_dictionary_workers=1)

    assert worker_threads == [main_thread, main_thread]


def test_sync_reports_per_table_field_dictionary_failures(storage, monkeypatch):
    _seed_field_dictionary_files(storage)

    def run_dictionary(**kwargs):
        return {
            "water": {"status": "ok", "column_count": 1},
            "canals": {"status": "failed", "error": "invalid column definition"},
        }

    monkeypatch.setattr(sync_module, "run_field_dictionary", run_dictionary)

    outcomes = _by_table(sync(storage, parse_catalog(_FIELD_DICTIONARY_CATALOG)))

    assert outcomes["irrigation.water.water"].ingest == "ingested"
    assert outcomes["irrigation.water.water"].detail == "field dictionary; 1 columns"
    assert outcomes["irrigation.canals.canals"].ingest == "failed"
    assert outcomes["irrigation.canals.canals"].detail == "invalid column definition"


def test_parallel_field_dictionary_ingestion_is_allowed_outside_local_only(storage, monkeypatch):
    """The registry's per-path locks make concurrent dictionaries safe on the
    shared server too -- this used to be gated to ENVIRONMENT=local."""

    _seed_field_dictionary_files(storage)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("LOCAL_ONLY", "0")
    monkeypatch.setattr(config, "_current_branch", lambda: "main")
    barrier = threading.Barrier(2)
    worker_threads = set()
    thread_lock = threading.Lock()

    def run_dictionary(**kwargs):
        with thread_lock:
            worker_threads.add(threading.get_ident())
        barrier.wait(timeout=5)
        return {}

    monkeypatch.setattr(sync_module, "run_field_dictionary", run_dictionary)

    outcomes = sync(
        storage, parse_catalog(_FIELD_DICTIONARY_CATALOG),
        field_dictionary_workers=2,
    )

    assert len(worker_threads) == 2
    assert len(outcomes) == 2
    assert {outcome.ingest for outcome in outcomes} == {"ingested"}


def test_sync_batches_multiple_table_publishes(storage, monkeypatch):
    """Multiple eligible tables are sent through one bounded bulk publisher."""

    import src.schema_registry.openmetadata.publish as publish_module

    calls = []

    def fake_publish_tables(client, storage_, tables, max_workers=4, **kwargs):
        jobs = list(tables)
        calls.append((jobs, max_workers))
        return {
            table_id: {"status": "published", "table_id": table_id}
            for table_id, _ in jobs
        }

    monkeypatch.setattr(publish_module, "publish_tables", fake_publish_tables)

    outcomes = _by_table(sync(
        storage, parse_catalog(_CATALOG), client=_fake_client(), publish_workers=2,
    ))

    assert len(calls) == 1
    assert {table_id for table_id, _ in calls[0][0]} == {
        "pwd.vishwakarma.works",
        "pwd.vishwakarma.tenders",
    }
    assert calls[0][1] == 2
    assert {o.publish for o in outcomes.values()} == {"published"}
    runs = {r["table_id"]: r for r in storage.read_csv(lookups.RUNS_PATH)}
    assert {r["publish_status"] for r in runs.values()} == {"published"}


def test_publish_outcome_is_recorded_for_unchanged_tables_too(storage):
    """An unchanged table is still republished (that is how a wiped server is
    refilled), so its row -- written by an earlier storage-only run -- must be
    corrected as well."""

    sync(storage, parse_catalog(_CATALOG))  # storage-only: every row unpublished
    assert {r["publish_status"] for r in storage.read_csv(lookups.RUNS_PATH)} == {"unpublished"}

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    assert {r["publish_status"] for r in storage.read_csv(lookups.RUNS_PATH)} == {"published"}


def test_client_loaded_in_background_publishes_after_ingest(storage):
    """A real CLI sync loads the OpenMetadata SDK on a background thread;
    sync() ingests first and only waits for the client at the publish step."""

    from concurrent.futures import Future

    client = _fake_client()
    future: Future = Future()
    original = sync_module._ingest_all

    def ingest_then_resolve(*args, **kwargs):
        assert not future.done()  # ingestion starts before the client exists
        original(*args, **kwargs)
        future.set_result(client)  # the "SDK" finishes loading only now

    sync_module._ingest_all = ingest_then_resolve
    try:
        outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client_future=future))
    finally:
        sync_module._ingest_all = original

    assert {t: (o.ingest, o.publish) for t, o in outcomes.items()} == {
        "pwd.vishwakarma.works": ("ingested", "published"),
        "pwd.vishwakarma.tenders": ("ingested", "published"),
    }
    assert _published_tables(client) == ["tenders", "works"]
    assert {r["publish_status"] for r in storage.read_csv(lookups.RUNS_PATH)} == {"published"}


def test_background_client_failure_keeps_storage_and_marks_publish_failed(storage):
    from concurrent.futures import Future

    future: Future = Future()
    future.set_exception(RuntimeError("SDK could not connect"))

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client_future=future))

    assert {o.ingest for o in outcomes.values()} == {"ingested"}
    assert {o.publish for o in outcomes.values()} == {"failed"}
    assert all("OpenMetadata unavailable" in o.detail for o in outcomes.values())
    assert lookups.get_table(storage, "pwd.vishwakarma.works") is not None  # storage kept
    assert {r["publish_status"] for r in storage.read_csv(lookups.RUNS_PATH)} == {"failed"}


def test_check_openmetadata_reachable_fails_fast(monkeypatch):
    import requests

    def _down(*args, **kwargs):
        raise requests.exceptions.ConnectionError("refused")

    monkeypatch.setattr(requests, "get", _down)
    with pytest.raises(requests.exceptions.ConnectionError, match="isn't reachable"):
        sync_module._check_openmetadata_reachable("http://localhost:1/api")


# --- display names for field-dictionary tables (2026-12-09) ---------------------
# A field-dictionary dataset's tables come from the file, not from catalog.yaml,
# so they can't carry a per-table `display_name`. A single-table dataset inherits
# the dataset's display_name; a multi-table one lists its tables under
# `table_display_names`.

def _table_display_names(storage):
    return {row["table_id"]: row.get("display_name", "") for row in storage.read_csv(lookups.TABLES_PATH)}


def _dictionary(storage, path, *tables):
    rows = b"".join(f"{table},{table}_id,Identifier,Text,Y\n".encode() for table in tables)
    storage.write_bytes(path, b"Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n" + rows)


def test_single_table_field_dictionary_inherits_the_dataset_display_name(storage):
    _dictionary(storage, "inputs/labour/rooms.csv", "rooms_in_factory")
    catalog = parse_catalog(
        "departments:\n  labour:\n    name: Labour\n    datasets:\n      rooms_in_factory:\n"
        "        display_name: Rooms in Factory\n"
        "        field_dictionary: storage:inputs/labour/rooms.csv\n"
    )

    sync(storage, catalog, client=_fake_client())

    assert _table_display_names(storage)["labour.rooms_in_factory.rooms_in_factory"] == "Rooms in Factory"


def test_multi_table_field_dictionary_takes_listed_names_and_does_not_inherit(storage):
    _dictionary(storage, "inputs/welfare/dict.csv", "cmsvy_bride", "cmsvy_bank")
    catalog = parse_catalog(
        "departments:\n  welfare:\n    name: Social Welfare\n    datasets:\n      cmsvy:\n"
        "        display_name: Mass Marriage Scheme\n"
        "        field_dictionary: storage:inputs/welfare/dict.csv\n"
        "        table_display_names:\n"
        "          cmsvy_bride: Bride Details\n"
    )

    sync(storage, catalog, client=_fake_client())

    names = _table_display_names(storage)
    assert names["welfare.cmsvy.cmsvy_bride"] == "Bride Details"
    # Several tables: the dataset's name would be wrong for each, so an unlisted one stays blank.
    assert names["welfare.cmsvy.cmsvy_bank"] == ""


def test_field_dictionary_display_names_apply_even_when_the_file_is_unchanged(storage):
    _dictionary(storage, "inputs/labour/rooms.csv", "rooms_in_factory")
    base = (
        "departments:\n  labour:\n    name: Labour\n    datasets:\n      rooms_in_factory:\n"
        "        field_dictionary: storage:inputs/labour/rooms.csv\n"
    )
    sync(storage, parse_catalog(base), client=_fake_client())
    assert _table_display_names(storage)["labour.rooms_in_factory.rooms_in_factory"] == ""

    named = base.replace("      rooms_in_factory:\n", "      rooms_in_factory:\n        display_name: Rooms in Factory\n")
    outcomes = sync(storage, parse_catalog(named), client=_fake_client())

    assert outcomes[0].ingest == "unchanged"
    assert _table_display_names(storage)["labour.rooms_in_factory.rooms_in_factory"] == "Rooms in Factory"
    # ...and removing it from the catalog clears it again, like every other catalog field.
    sync(storage, parse_catalog(base), client=_fake_client())
    assert _table_display_names(storage)["labour.rooms_in_factory.rooms_in_factory"] == ""


def test_a_table_display_name_for_a_table_the_file_does_not_have_is_reported(storage):
    _dictionary(storage, "inputs/welfare/dict.csv", "cmsvy_bride", "cmsvy_bank")
    catalog = parse_catalog(
        "departments:\n  welfare:\n    name: Social Welfare\n    datasets:\n      cmsvy:\n"
        "        field_dictionary: storage:inputs/welfare/dict.csv\n"
        "        table_display_names:\n"
        "          cmsvy_brid: Bride Details\n"
    )

    outcomes = _by_table(sync(storage, catalog, client=_fake_client()))

    typo = outcomes["welfare.cmsvy.cmsvy_brid"]
    assert typo.ingest == "failed"
    assert "table_display_names" in typo.detail
    assert outcomes["welfare.cmsvy.cmsvy_bride"].ingest == "ingested", "the real tables still go through"


# --- tables stored before tagging existed are re-processed once ------------


def _blank_stored_tag(storage, table_id, column):
    """Make the latest curated snapshot look like one written before tags
    were generated: `column`'s tag blank."""
    dept, ds, table = table_id.split(".")
    path = lookups.latest_curated_snapshot_path(storage, dept, ds, table)
    rows = storage.read_csv(path)
    for row in rows:
        if row["name"] == column:
            row["tag"] = ""
    storage.write_csv(path, rows)


def _stored_tag(storage, table_id, column):
    dept, ds, table = table_id.split(".")
    rows = storage.read_csv(lookups.latest_curated_snapshot_path(storage, dept, ds, table))
    return next(row["tag"] for row in rows if row["name"] == column)


def test_sync_reprocesses_an_unchanged_table_with_rule_fillable_blank_tags(storage):
    sync(storage, parse_catalog(_CATALOG), client=_fake_client())
    _blank_stored_tag(storage, "pwd.vishwakarma.works", "total_cost")

    outcomes = _by_table(sync(storage, parse_catalog(_CATALOG), client=_fake_client()))

    assert outcomes["pwd.vishwakarma.works"].ingest == "ingested"
    assert "can be tagged" in outcomes["pwd.vishwakarma.works"].detail
    assert outcomes["pwd.vishwakarma.tenders"].ingest == "unchanged"
    assert _stored_tag(storage, "pwd.vishwakarma.works", "total_cost") == "Financial"


def test_sync_after_filling_is_a_no_op(storage):
    sync(storage, parse_catalog(_CATALOG), client=_fake_client())
    _blank_stored_tag(storage, "pwd.vishwakarma.works", "total_cost")
    sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    outcomes = sync(storage, parse_catalog(_CATALOG), client=_fake_client())

    assert {o.ingest for o in outcomes} == {"unchanged"}


def test_untaggable_blank_does_not_trigger_reprocessing(storage):
    storage.write_bytes("inputs/pwd/misc.txt", b"zzz_misc text")
    catalog = _CATALOG + "          misc:\n            source: storage:inputs/pwd/misc.txt\n"
    sync(storage, parse_catalog(catalog), client=_fake_client())
    assert _stored_tag(storage, "pwd.vishwakarma.misc", "zzz_misc") == ""

    outcomes = _by_table(sync(storage, parse_catalog(catalog), client=_fake_client()))

    assert outcomes["pwd.vishwakarma.misc"].ingest == "unchanged"


def _welfare_dictionary(storage):
    storage.write_bytes(
        "inputs/welfare/dict.csv",
        b"Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n"
        b"cmsvy_bride,bride_name,Name,Text,Y\ncmsvy_bank,account_no,Account,Numeric (12 Digits),Y\n",
    )
    return parse_catalog(
        "departments:\n  welfare:\n    name: Social Welfare\n    datasets:\n      cmsvy:\n"
        "        field_dictionary: storage:inputs/welfare/dict.csv\n"
    )


def test_field_dictionary_dataset_with_fillable_blank_is_reprocessed(storage):
    catalog = _welfare_dictionary(storage)
    sync(storage, catalog, client=_fake_client())
    _blank_stored_tag(storage, "welfare.cmsvy.cmsvy_bank", "account_no")

    outcomes = _by_table(sync(storage, catalog, client=_fake_client()))

    assert outcomes["welfare.cmsvy.cmsvy_bank"].ingest == "ingested"
    assert _stored_tag(storage, "welfare.cmsvy.cmsvy_bank", "account_no") == "PII"
    again = _by_table(sync(storage, catalog, client=_fake_client()))
    assert again["welfare.cmsvy.* (field dictionary)"].ingest == "unchanged"


def test_soft_deleted_table_does_not_trigger_reprocessing(storage):
    catalog = _welfare_dictionary(storage)
    sync(storage, catalog, client=_fake_client())
    _blank_stored_tag(storage, "welfare.cmsvy.cmsvy_bank", "account_no")
    lookups.soft_delete_table(storage, "welfare.cmsvy.cmsvy_bank")

    outcomes = _by_table(sync(storage, catalog, client=_fake_client()))

    assert outcomes["welfare.cmsvy.* (field dictionary)"].ingest == "unchanged"
    assert lookups.get_table(storage, "welfare.cmsvy.cmsvy_bank")["deleted"]


def test_dry_run_reports_the_tagging_reason(storage):
    sync(storage, parse_catalog(_CATALOG), client=_fake_client())
    _blank_stored_tag(storage, "pwd.vishwakarma.works", "total_cost")
    catalog = _welfare_dictionary(storage)
    sync(storage, catalog, client=_fake_client())
    _blank_stored_tag(storage, "welfare.cmsvy.cmsvy_bank", "account_no")

    tables = _by_table(sync(storage, parse_catalog(_CATALOG), dry_run=True))
    dictionary = sync(storage, catalog, dry_run=True)

    assert tables["pwd.vishwakarma.works"].ingest == "would ingest"
    assert "1 untagged column(s) can be tagged" in tables["pwd.vishwakarma.works"].detail
    assert dictionary[0].ingest == "would ingest"
    assert "1 untagged column(s) can be tagged" in dictionary[0].detail
    assert _stored_tag(storage, "pwd.vishwakarma.works", "total_cost") == ""
