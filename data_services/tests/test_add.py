import json

import pytest

from src.schema_registry.add import add
from src.schema_registry.catalog import load_catalog
from src.schema_registry.registry import lookups
from src.schema_registry.sync import sync
from src.storage.local import LocalObjectStorage

_CATALOG = """# What should be in OpenMetadata. (header comment must survive)

departments:

  pwd:
    name: Public Works Department
    datasets:
      vishwakarma:
        category: CAT-3
        tables:
          # Provisional name.
          vishwakarma_T:
            source: storage:inputs/pwd/old_place.txt
            format: postgres_ddl
"""


@pytest.fixture
def setup(tmp_path):
    storage = LocalObjectStorage(tmp_path / "storage")
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(_CATALOG)
    ddl = tmp_path / "works.txt"
    ddl.write_text("work_id integer NOT NULL, total_cost numeric")
    return storage, catalog, ddl, tmp_path


def test_new_table_is_uploaded_and_added_to_the_catalog(setup):
    storage, catalog, ddl, _ = setup

    changes = add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")

    assert storage.read_bytes("inputs/pwd/vishwakarma/works.txt") == ddl.read_bytes()
    raw_source = next(
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.txt")
    )
    assert storage.read_bytes(raw_source) == ddl.read_bytes()
    assert storage.exists(f"{raw_source}.sha256")
    assert "added table pwd/vishwakarma/works" in changes
    (dept,) = load_catalog(catalog)
    works = next(t for t in dept.datasets[0].tables if t.name == "works")
    assert (works.source, works.format) == ("storage:inputs/pwd/vishwakarma/works.txt", "postgres_ddl")


def test_invalid_schema_is_archived_but_not_backed_up(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    before = catalog.read_text()
    source = tmp_path / "bad_works.txt"
    source.write_text("work_id unknown_type")
    metadata = tmp_path / "bad_works_metadata.csv"
    metadata.write_text("name,business_description\nwork_id,Work identifier\n")
    backup_calls = []

    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: backup_calls.append(True) or True)

    with pytest.raises(ValueError, match="schema rejected"):
        add(
            storage, catalog, str(source), "pwd", "vishwakarma",
            table="works", metadata_file=str(metadata),
        )

    archived = storage.list("intake/add/pwd/vishwakarma/")
    raw_source = next(key for key in archived if key.replace("\\", "/").endswith("/source.txt"))
    raw_metadata = next(key for key in archived if key.replace("\\", "/").endswith("/metadata.csv"))
    manifest_path = next(key for key in archived if key.replace("\\", "/").endswith("/manifest.json"))
    manifest = json.loads(storage.read_bytes(manifest_path))
    assert storage.read_bytes(raw_source) == source.read_bytes()
    assert storage.read_bytes(raw_metadata) == metadata.read_bytes()
    assert manifest["source"]["filename"] == source.name
    assert manifest["metadata"]["filename"] == metadata.name
    assert storage.exists(f"{raw_source}.sha256")
    assert storage.exists(f"{raw_metadata}.sha256")
    assert backup_calls == []
    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_missing_required_csv_headers_are_archived_but_not_backed_up(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    before = catalog.read_text()
    source = tmp_path / "incomplete.csv"
    source.write_text("column_name,extra_future_field\nid,keep me\n")
    backup_calls = []
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: backup_calls.append(True) or True)

    with pytest.raises(ValueError, match="missing required field"):
        add(storage, catalog, str(source), "pwd", "vishwakarma", table="works")

    archived_sources = [
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.csv")
    ]
    assert len(archived_sources) == 1
    assert storage.read_bytes(archived_sources[0]) == source.read_bytes()
    assert backup_calls == []
    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_missing_field_dictionary_headers_are_archived_but_not_backed_up(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    before = catalog.read_text()
    source = tmp_path / "incomplete_dictionary.csv"
    source.write_text("name,data_type\nid,integer\n")
    backup_calls = []
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: backup_calls.append(True) or True)

    with pytest.raises(ValueError, match="missing required column"):
        add(storage, catalog, str(source), "pwd", "vishwakarma")

    archived_sources = [
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.csv")
    ]
    assert len(archived_sources) == 1
    assert storage.read_bytes(archived_sources[0]) == source.read_bytes()
    assert backup_calls == []
    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_missing_mandatory_header_is_archived_but_not_backed_up(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    before = catalog.read_text()
    source = tmp_path / "missing_mandatory.csv"
    source.write_text(
        "Dataset Name,Dataset Field,Format,Data Description,future_column\n"
        "Tenders,amount,Numeric,Total amount,keep me\n"
    )
    backup_calls = []
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: backup_calls.append(True) or True)

    with pytest.raises(ValueError, match=r"Mandatory \(Y/N\)"):
        add(storage, catalog, str(source), "pwd", "tenders")

    archived_sources = [
        key for key in storage.list("intake/add/pwd/tenders/")
        if key.replace("\\", "/").endswith("/source.csv")
    ]
    assert len(archived_sources) == 1
    assert storage.read_bytes(archived_sources[0]) == source.read_bytes()
    assert backup_calls == []
    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_backup_failure_keeps_raw_archive_and_stops_add(setup, monkeypatch):
    storage, catalog, ddl, _ = setup
    before = catalog.read_text()
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: False)

    with pytest.raises(RuntimeError, match="secondary backup failed"):
        add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")

    archived_sources = [
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.txt")
    ]
    assert len(archived_sources) == 1
    assert storage.read_bytes(archived_sources[0]) == ddl.read_bytes()
    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_comments_and_existing_entries_are_kept(setup):
    storage, catalog, ddl, _ = setup
    add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")
    text = catalog.read_text()
    assert "# What should be in OpenMetadata. (header comment must survive)" in text
    assert "# Provisional name." in text
    assert "category: CAT-3" in text
    assert "storage:inputs/pwd/old_place.txt" in text


def test_same_file_again_only_uploads(setup):
    storage, catalog, ddl, _ = setup
    add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")
    before = catalog.read_text()

    changes = add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")

    assert all(c.startswith("uploaded") for c in changes)
    assert catalog.read_text() == before


def test_existing_table_is_pointed_at_the_new_upload(setup):
    storage, catalog, ddl, tmp_path = setup
    newer = tmp_path / "pwd_vishwakarma_v2.txt"
    newer.write_text("sno integer NOT NULL")

    changes = add(storage, catalog, str(newer), "pwd", "vishwakarma", table="vishwakarma_T")

    assert "set source of pwd/vishwakarma/vishwakarma_T to storage:inputs/pwd/vishwakarma/pwd_vishwakarma_v2.txt" in changes


def test_new_department_needs_its_full_name_without_replacing_inputs(setup):
    storage, catalog, ddl, tmp_path = setup
    csv_file = tmp_path / "apps.csv"
    csv_file.write_text("name,data_type\napplication_no,text\n")

    with pytest.raises(ValueError, match="--department-name"):
        add(storage, catalog, str(csv_file), "samaj_kalyan", "cmsvy", table="applications")
    assert storage.list("inputs/") == []

    changes = add(storage, catalog, str(csv_file), "samaj_kalyan", "cmsvy", table="applications",
                  department_name="Department of Social Welfare")
    assert "added department samaj_kalyan (Department of Social Welfare)" in changes
    sk = next(d for d in load_catalog(catalog) if d.id == "samaj_kalyan")
    assert sk.datasets[0].tables[0].format == "csv"  # guessed from .csv


def test_field_dictionary_and_metadata_files(setup, monkeypatch):
    storage, catalog, ddl, tmp_path = setup
    meta = tmp_path / "works_meta.csv"
    meta.write_text("name,business_description\ntotal_cost,Sanctioned cost\n")
    add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works", metadata_file=str(meta))
    dictionary = tmp_path / "dict.csv"
    dictionary.write_text(
        "Dataset Name,Dataset Field,Format,Data Description,Mandatory (Y/N),future_column\n"
        "Tenders,unused_field,Text,Description,Y,retained for later\n"
    )
    backup_calls = []

    def backup_after_validation(archived_storage):
        assert archived_storage is storage
        assert storage.list("inputs/pwd/tenders/") == []
        assert any(
            key.replace("\\", "/").endswith("/manifest.json")
            for key in storage.list("intake/add/pwd/tenders/")
        )
        backup_calls.append(True)
        return True

    monkeypatch.setattr("src.storage.backup.backup_after_run", backup_after_validation)
    add(storage, catalog, str(dictionary), "pwd", "tenders", department_name=None)

    pwd = load_catalog(catalog)[0]
    works = next(t for t in pwd.datasets[0].tables if t.name == "works")
    assert works.metadata == "storage:inputs/pwd/vishwakarma/works_meta.csv"
    assert storage.exists("inputs/pwd/vishwakarma/works_meta.csv")
    assert next(d for d in pwd.datasets if d.name == "tenders").field_dictionary == "storage:inputs/pwd/tenders/dict.csv"
    raw_dictionary = next(
        key for key in storage.list("intake/add/pwd/tenders/")
        if key.replace("\\", "/").endswith("/source.csv")
    )
    assert storage.read_bytes(raw_dictionary) == dictionary.read_bytes()
    assert backup_calls == [True]


def test_add_fills_only_missing_tags_and_preserves_original_metadata(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    source = tmp_path / "works.txt"
    source.write_text("work_id integer, free_text text")
    metadata = tmp_path / "works_metadata.csv"
    original_metadata = (
        "name,business_description,tag\n"
        "work_id,Work identifier,Identifier\n"
        "free_text,Department note,\n"
    ).encode()
    metadata.write_bytes(original_metadata)
    calls = []

    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: True)

    def draft_tags(columns):
        calls.append([column["name"] for column in columns])
        return [{"name": "free_text", "tag": "Remarks"}]

    monkeypatch.setattr("src.schema_registry.ai_metadata.draft_tags", draft_tags)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "vishwakarma", table="works", metadata_file=str(metadata))
    add(storage, catalog, str(source), "pwd", "vishwakarma", table="works", metadata_file=str(metadata))

    stored = storage.read_csv("inputs/pwd/vishwakarma/works_metadata.csv")
    assert calls == [["free_text"]]
    assert {row["name"]: row["tag"] for row in stored} == {
        "work_id": "Identifier",
        "free_text": "Remarks",
    }
    archived_metadata = [
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/metadata.csv")
    ]
    assert len(archived_metadata) == 2
    assert all(storage.read_bytes(key) == original_metadata for key in archived_metadata)


def test_add_keeps_existing_metadata_object_when_enriching(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    old_key = "inputs/pwd/vishwakarma/existing_metadata.csv"
    original_metadata = (
        "name,business_description\n"
        "work_id,Work identifier\n"
        "free_text,Department note\n"
    ).encode()
    storage.write_bytes(old_key, original_metadata)
    catalog.write_text(
        catalog.read_text().replace(
            "format: postgres_ddl\n",
            f"format: postgres_ddl\n            metadata: storage:{old_key}\n",
        )
    )
    source = tmp_path / "works.txt"
    source.write_text("work_id integer, free_text text")
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: True)
    monkeypatch.setattr(
        "src.schema_registry.ai_metadata.draft_tags",
        lambda columns: [{"name": "free_text", "tag": "Remarks"}],
    )
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "vishwakarma", table="vishwakarma_T")

    assert storage.read_bytes(old_key) == original_metadata
    (dept,) = load_catalog(catalog)
    table = next(table for table in dept.datasets[0].tables if table.name == "vishwakarma_T")
    assert table.metadata != f"storage:{old_key}"
    new_key = table.metadata.removeprefix("storage:")
    tags = {row["name"]: row["tag"] for row in storage.read_csv(new_key)}
    assert tags == {"work_id": "Identifier", "free_text": "Remarks"}


def test_add_generates_tags_in_a_field_dictionary_without_changing_archive(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    source = tmp_path / "dictionary.csv"
    source.write_text(
        "Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N),Tag\n"
        "Works,application_no,Application number,Numeric,Y,\n"
    )
    original = source.read_bytes()
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "vishwakarma")

    uploaded = storage.read_csv("inputs/pwd/vishwakarma/dictionary.csv")
    assert uploaded[0]["Tag"] == "PII"
    archived_source = next(
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.csv")
    )
    assert storage.read_bytes(archived_source) == original


def test_repeated_field_dictionary_add_reuses_its_existing_tag(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    source = tmp_path / "dictionary.csv"
    source.write_text(
        "Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N),Tag\n"
        "Works,memo,Department note,Text,Y,\n"
    )
    calls = []
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: True)

    def draft_tags(columns):
        calls.append([column["name"] for column in columns])
        return [{"name": "memo", "tag": "Remarks"}]

    monkeypatch.setattr("src.schema_registry.ai_metadata.draft_tags", draft_tags)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "vishwakarma")
    add(storage, catalog, str(source), "pwd", "vishwakarma")

    assert calls == [["memo"]]
    assert storage.read_csv("inputs/pwd/vishwakarma/dictionary.csv")[0]["Tag"] == "Remarks"


@pytest.mark.parametrize("bad_department", ["PWD", "pwd dept"])
def test_bad_department_id_is_refused(setup, bad_department):
    storage, catalog, ddl, _ = setup
    with pytest.raises(ValueError, match="lowercase"):
        add(storage, catalog, str(ddl), bad_department, "vishwakarma", table="works", department_name="X")


def test_added_table_goes_through_sync(setup):
    storage, catalog, ddl, _ = setup
    add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")
    storage.write_bytes("inputs/pwd/old_place.txt", b"sno integer NOT NULL")

    outcomes = {o.table_id: o.ingest for o in sync(storage, load_catalog(catalog))}

    assert outcomes == {"pwd.vishwakarma.works": "ingested", "pwd.vishwakarma.vishwakarma_t": "ingested"}


def test_adding_dataset_and_sync_preserves_existing_pwd_data(setup):
    storage, catalog, _, tmp_path = setup
    storage.write_bytes(
        "inputs/pwd/old_place.txt",
        b"existing_id integer NOT NULL, existing_label character varying(50)",
    )
    sync(storage, load_catalog(catalog))

    old_table_id = "pwd.vishwakarma.vishwakarma_t"
    old_dataset = lookups.get_dataset(storage, "pwd.vishwakarma")
    old_table = lookups.get_table(storage, old_table_id)
    old_snapshot_paths = storage.list("department/pwd/vishwakarma/")
    old_snapshots = {path: storage.read_bytes(path) for path in old_snapshot_paths}

    ddl = tmp_path / "SiteMSt.txt"
    ddl.write_text("site_id integer NOT NULL")
    metadata = tmp_path / "SiteMSt_metadata.csv"
    metadata.write_text("name,business_description\nsite_id,Site identifier\n")
    add(
        storage, catalog, str(ddl), "pwd", "sitemst", table="SiteMSt",
        schema="dbo", metadata_file=str(metadata),
    )

    outcomes = {o.table_id: o for o in sync(storage, load_catalog(catalog))}

    assert outcomes[old_table_id].ingest == "unchanged"
    assert outcomes["pwd.sitemst.sitemst"].ingest == "ingested"
    assert lookups.get_dataset(storage, "pwd.vishwakarma") == old_dataset
    assert lookups.get_table(storage, old_table_id) == old_table
    assert {path: storage.read_bytes(path) for path in old_snapshot_paths} == old_snapshots
    assert storage.list("department/pwd/vishwakarma/") == old_snapshot_paths
    curated = storage.read_csv(
        lookups.latest_curated_snapshot_path(storage, "pwd", "sitemst", "sitemst")
    )
    assert curated[0]["business_description"] == "Site identifier"


def test_source_and_metadata_cannot_overwrite_the_same_storage_key(setup):
    storage, catalog, ddl, tmp_path = setup
    metadata = tmp_path / ddl.name
    metadata.write_text("name,business_description\nwork_id,Identifier\n")
    before = catalog.read_text()

    with pytest.raises(ValueError, match="different file names"):
        add(
            storage, catalog, str(ddl), "pwd", "vishwakarma",
            table="works", metadata_file=str(metadata),
        )

    assert storage.list("inputs/") == []
    assert catalog.read_text() == before


def test_sync_department_filter(setup):
    storage, catalog, ddl, tmp_path = setup
    other = tmp_path / "apps.csv"
    other.write_text("name,data_type\napplication_no,text\n")
    add(storage, catalog, str(other), "samaj_kalyan", "cmsvy", table="applications", department_name="Social Welfare")
    storage.write_bytes("inputs/pwd/old_place.txt", b"sno integer NOT NULL")

    outcomes = sync(storage, load_catalog(catalog), only_department="samaj_kalyan")

    assert [o.table_id for o in outcomes] == ["samaj_kalyan.cmsvy.applications"]
    with pytest.raises(ValueError, match="isn't in catalog.yaml"):
        sync(storage, load_catalog(catalog), only_department="health")


def test_long_source_paths_stay_on_one_line(setup):
    storage, catalog, _, tmp_path = setup
    long_file = tmp_path / ("a_very_long_department_file_name_" * 3 + ".txt")
    long_file.write_text("sno integer NOT NULL")
    add(storage, catalog, str(long_file), "pwd", "vishwakarma", table="works")
    assert f"source: storage:inputs/pwd/vishwakarma/{long_file.name}\n" in catalog.read_text()


def test_header_comments_kept_when_catalog_has_no_departments_yet():
    from src.schema_registry.add import update_catalog_text
    from src.schema_registry.catalog import parse_catalog

    new, _ = update_catalog_text("# keep me\n", "pwd", "ds", "storage:inputs/x.txt", department_name="PWD", table="t")
    assert new.startswith("# keep me")
    assert parse_catalog(new)[0].id == "pwd"


def test_empty_or_broken_file_is_refused_before_input_upload(setup):
    storage, catalog, ddl, tmp_path = setup
    add(storage, catalog, str(ddl), "pwd", "vishwakarma", table="works")
    good = storage.read_bytes("inputs/pwd/vishwakarma/works.txt")
    before = catalog.read_text()

    bad = tmp_path / "works.txt"  # same name: would overwrite the good upload
    for content in ("", "work_id weirdtype"):
        bad.write_text(content)
        with pytest.raises(ValueError, match="schema rejected"):
            add(storage, catalog, str(bad), "pwd", "vishwakarma", table="works")
        assert storage.read_bytes("inputs/pwd/vishwakarma/works.txt") == good
        assert catalog.read_text() == before


def test_missing_metadata_file_archives_source_but_refuses_input_upload(setup):
    storage, catalog, ddl, tmp_path = setup
    before = catalog.read_text()
    missing_metadata = tmp_path / "missing_metadata.csv"

    with pytest.raises(FileNotFoundError, match="No such metadata file"):
        add(
            storage, catalog, str(ddl), "pwd", "vishwakarma",
            table="works", metadata_file=str(missing_metadata),
        )

    assert storage.list("inputs/") == []
    archived_sources = [
        key for key in storage.list("intake/add/pwd/vishwakarma/")
        if key.replace("\\", "/").endswith("/source.txt")
    ]
    assert len(archived_sources) == 1
    assert storage.read_bytes(archived_sources[0]) == ddl.read_bytes()
    assert catalog.read_text() == before


def test_add_generates_tags_in_a_labour_field_dictionary(setup, monkeypatch):
    """Labour's field dictionaries have their own validation branch in add(),
    which used to return before the tag-filling step, so every Labour column
    was stored untagged."""
    storage, catalog, _, tmp_path = setup
    source = tmp_path / "rooms.csv"
    source.write_text(
        "Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n"
        "Rooms,total_cost,Cost of the room,Numeric,Y\n"
        "Rooms,room_name,Name of the room,Text,Y\n"
    )
    original = source.read_bytes()
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "labour_department", "rooms", department_name="Labour Department")

    uploaded = {row["Dataset Field"]: row for row in storage.read_csv("inputs/labour_department/rooms/rooms.csv")}
    assert uploaded["total_cost"]["tag"] == "Financial"
    assert uploaded["room_name"]["tag"] == ""
    archived_source = next(
        key for key in storage.list("intake/add/labour_department/rooms/")
        if key.replace("\\", "/").endswith("/source.csv")
    )
    assert storage.read_bytes(archived_source) == original


def test_add_generates_tags_in_an_irrigation_field_dictionary(setup, monkeypatch):
    """Irrigation's dictionaries have their own validation branch in add() and
    their own layout (a `Tags` column, camelCase names, optional Table Name).
    add() fills the blank `Tags` cells and keeps the ones given."""
    storage, catalog, _, tmp_path = setup
    source = tmp_path / "canals.csv"
    source.write_text(
        "Name,Description,Data Format,Mandatory,Dataset Name,Tags\n"
        "applicantMobile,Mobile number,Text,Yes,Canals,\n"
        "totalCost,Cost of the work,Number,Yes,Canals,Quantity\n"
        "zzzMisc,Something,Text,No,Canals,\n"
    )
    original = source.read_bytes()
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "irrigation_dept", "canals", department_name="Irrigation Department")

    uploaded = {row["Name"]: row for row in storage.read_csv("inputs/irrigation_dept/canals/canals.csv")}
    assert uploaded["applicantMobile"]["Tags"] == "PII"
    assert uploaded["totalCost"]["Tags"] == "Quantity"
    assert uploaded["zzzMisc"]["Tags"] == ""
    assert uploaded["totalCost"]["Description"] == "Cost of the work"
    archived_source = next(
        key for key in storage.list("intake/add/irrigation_dept/canals/")
        if key.replace("\\", "/").endswith("/source.csv")
    )
    assert storage.read_bytes(archived_source) == original


def test_field_dictionary_add_fills_tags_a_stored_snapshot_left_blank(setup, monkeypatch):
    """Re-adding a table stored before tags were generated: its snapshot has
    every tag blank. Those blanks must not overwrite the generated tags (they
    used to, so the uploaded file came back with an empty tag column)."""
    from src.schema_registry.registry import paths

    storage, catalog, _, tmp_path = setup
    storage.write_csv(
        paths.curated_schemas_prefix("pwd", "vishwakarma", "works") + "20261201T000000000000Z.csv",
        [{"name": "total_cost", "tag": ""}, {"name": "memo", "tag": ""}],
    )
    source = tmp_path / "dictionary.csv"
    source.write_text(
        "Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)\n"
        "Works,total_cost,Cost of the work,Numeric,Y\n"
        "Works,memo,Department note,Text,Y\n"
    )
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "vishwakarma")

    uploaded = {row["Dataset Field"]: row["tag"] for row in storage.read_csv("inputs/pwd/vishwakarma/dictionary.csv")}
    assert uploaded == {"total_cost": "Financial", "memo": ""}


# A department's catalog entry can reach main (PR merged) before its first
# upload to an environment: the entry then names a storage key that does not
# exist there yet. That is a first upload, not a lost file.
_MERGED_FIRST = _CATALOG + """
      tenders:
        category: CAT-3
        field_dictionary: storage:inputs/pwd/tenders/dict.csv
      works_ds:
        category: CAT-3
        tables:
          works:
            source: storage:inputs/pwd/works_ds/works.txt
            format: postgres_ddl
            metadata: storage:inputs/pwd/works_ds/works_meta.csv
"""
_TENDERS = (
    "Dataset Name,Dataset Field,Format,Data Description,Mandatory (Y/N),tag\n"
    "Tenders,tender_id,Text,Tender number,Y,Identifier\n"
    "Tenders,bid_amount,Numeric,Amount bid in rupees,Y,Financial\n"
)


def test_first_upload_of_an_already_merged_field_dictionary_goes_ahead(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    catalog.write_text(_MERGED_FIRST)
    before = catalog.read_text()
    source = tmp_path / "dict.csv"
    source.write_text(_TENDERS)
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "tenders")

    uploaded = {row["Dataset Field"]: row["tag"] for row in storage.read_csv("inputs/pwd/tenders/dict.csv")}
    assert uploaded == {"tender_id": "Identifier", "bid_amount": "Financial"}
    assert catalog.read_text() == before


def test_a_lost_field_dictionary_is_still_refused(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    catalog.write_text(_MERGED_FIRST)
    # Published before: a snapshot exists, so the missing input really is lost
    # and its tags may exist nowhere else.
    storage.write_bytes("department/pwd/tenders/tenders/curated/schemas/20261201T000000Z.csv", b"name,tag\n")
    source = tmp_path / "dict.csv"
    source.write_text(_TENDERS)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    with pytest.raises(FileNotFoundError, match="missing from storage"):
        add(storage, catalog, str(source), "pwd", "tenders")
    assert not storage.exists("inputs/pwd/tenders/dict.csv")


def test_a_lost_field_dictionary_is_refused_when_other_inputs_remain(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    catalog.write_text(_MERGED_FIRST)
    storage.write_bytes("inputs/pwd/tenders/older_dict.csv", _TENDERS.encode())
    source = tmp_path / "dict.csv"
    source.write_text(_TENDERS)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    with pytest.raises(FileNotFoundError, match="missing from storage"):
        add(storage, catalog, str(source), "pwd", "tenders")


def test_first_upload_of_an_already_merged_table_writes_its_metadata_where_the_catalog_says(setup, monkeypatch):
    storage, catalog, _, tmp_path = setup
    catalog.write_text(_MERGED_FIRST)
    source = tmp_path / "works.txt"
    source.write_text("work_id integer NOT NULL, total_cost numeric")
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: False)
    monkeypatch.setattr("src.storage.backup.backup_after_run", lambda _: True)

    add(storage, catalog, str(source), "pwd", "works_ds", table="works")

    assert storage.exists("inputs/pwd/works_ds/works.txt")
    tags = {row["name"]: row["tag"] for row in storage.read_csv("inputs/pwd/works_ds/works_meta.csv")}
    assert tags["total_cost"] == "Financial"
