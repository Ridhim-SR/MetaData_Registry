import pytest

from src.schema_registry.registry import lookups
from src.storage.local import LocalObjectStorage


def test_register_department_creates_row(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "pwd", "PWD")
    rows = storage.read_csv(lookups.DEPARTMENTS_PATH)
    assert rows == [{"department_id": "pwd", "department_name": "PWD", "deleted": ""}]


def test_register_department_is_deduped(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "pwd", "PWD")
    lookups.register_department(storage, "pwd", "PWD")
    rows = storage.read_csv(lookups.DEPARTMENTS_PATH)
    assert len(rows) == 1


def test_register_department_stores_and_preserves_description(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "pwd", "PWD", "Department overview.")
    lookups.register_department(storage, "pwd", "PWD")

    assert lookups.department_description(storage, "pwd") == "Department overview."
    assert storage.read_csv(lookups.DEPARTMENTS_PATH) == [
        {
            "department_id": "pwd",
            "department_name": "PWD",
            "deleted": "",
            "department_description": "Department overview.",
        }
    ]


def test_department_exists(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    assert lookups.department_exists(storage, "pwd") is False
    lookups.register_department(storage, "pwd", "PWD")
    assert lookups.department_exists(storage, "pwd") is True


def test_upsert_dataset_links_to_department(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma")
    rows = storage.read_csv(lookups.DATASETS_PATH)
    expected = {
        "dataset_id": "pwd.vishwakarma",
        "department_id": "pwd",
        "dataset_name": "vishwakarma",
        "display_name": "",
        "category": "",
        "api_available": "",
        "owner": "",
        "steward": "",
        "frequency": "",
        "timeline": "",
        "dataset_description": "",
        "dataset_type": "",
    }
    assert len(rows) == 1
    assert {key: rows[0][key] for key in expected} == expected


def test_upsert_dataset_carries_dataset_type_forward(tmp_path):
    # dataset_type comes from catalog.yaml via sync's set_dataset_fields; a
    # later pipeline run (upsert_dataset without it) must not blank it.
    storage = LocalObjectStorage(tmp_path)
    lookups.set_dataset_fields(storage, "pwd.vishwakarma", "pwd", "vishwakarma", {"dataset_type": "Administrative"})
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", owner="PWD")
    row = storage.read_csv(lookups.DATASETS_PATH)[0]
    assert row["dataset_type"] == "Administrative"
    assert row["owner"] == "PWD"


def test_upsert_dataset_carries_display_name_forward(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.set_dataset_fields(
        storage, "pwd.site_master", "pwd", "site_master",
        {"display_name": "Chanakya - Site Master"},
    )
    lookups.upsert_dataset(storage, "pwd.site_master", "pwd", "site_master")
    row = storage.read_csv(lookups.DATASETS_PATH)[0]
    assert row["display_name"] == "Chanakya - Site Master"


def test_upsert_dataset_governance_fields(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(
        storage, "pwd.vishwakarma", "pwd", "vishwakarma",
        category="CAT-2",
        api_available="N",
        frequency="Annual",
        timeline="2024-25",
        dataset_description="PWD's master works dataset.",
    )
    rows = storage.read_csv(lookups.DATASETS_PATH)
    assert rows[0]["category"] == "CAT-2"
    assert rows[0]["api_available"] == "N"
    assert rows[0]["frequency"] == "Annual"
    assert rows[0]["timeline"] == "2024-25"
    assert rows[0]["dataset_description"] == "PWD's master works dataset."
    assert rows[0]["owner"] == ""


def test_upsert_dataset_carries_forward_unmentioned_fields(tmp_path):
    """run() calls upsert_dataset() once per table -- a 2nd/3rd table in the
    same dataset must not have to re-type the 1st table's already-confirmed
    owner/category/etc., or they'd silently get wiped back to blank."""

    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", category="CAT-2", owner="Someone")

    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma")

    row = lookups.get_dataset(storage, "pwd.vishwakarma")
    assert row["category"] == "CAT-2"
    assert row["owner"] == "Someone"


def test_upsert_dataset_new_value_overrides_carried_forward_one(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", category="CAT-2")

    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", category="CAT-3")

    assert lookups.get_dataset(storage, "pwd.vishwakarma")["category"] == "CAT-3"


def test_upsert_table_links_to_dataset(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_table(storage, "pwd.vishwakarma.roads", "pwd.vishwakarma", "roads", "public")
    rows = storage.read_csv(lookups.TABLES_PATH)
    assert rows == [
        {
            "table_id": "pwd.vishwakarma.roads",
            "dataset_id": "pwd.vishwakarma",
            "table_name": "roads",
            "schema_name": "public",
            "display_name": "",
            "deleted": "",
        }
    ]


def test_two_datasets_same_department_both_kept(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "pwd", "PWD")
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma")
    lookups.upsert_dataset(storage, "pwd.srishti", "pwd", "srishti")

    departments = storage.read_csv(lookups.DEPARTMENTS_PATH)
    datasets = storage.read_csv(lookups.DATASETS_PATH)
    assert len(departments) == 1
    assert len(datasets) == 2
    assert {d["dataset_id"] for d in datasets} == {"pwd.vishwakarma", "pwd.srishti"}


def test_upsert_updates_existing_row_fields(tmp_path):
    """True upsert: re-registering an existing key with different field
    values replaces the row -- needed so a dataset's Owner/Retention/etc.
    can be filled in later once confirmed, without deleting/recreating it."""

    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_table(storage, "pwd.vishwakarma.t1", "pwd.vishwakarma", "t1", "public")
    lookups.upsert_table(storage, "pwd.vishwakarma.t1", "pwd.vishwakarma", "t1", "reporting")

    rows = storage.read_csv(lookups.TABLES_PATH)
    assert len(rows) == 1
    assert rows[0]["schema_name"] == "reporting"


def test_set_table_display_name_updates_existing_table_without_changing_other_fields(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_table(storage, "pwd.chanakya.sitemst", "pwd.chanakya", "SiteMSt", "dbo")
    lookups.set_table_display_name(storage, "pwd.chanakya.sitemst", "Site Master")
    row = storage.read_csv(lookups.TABLES_PATH)[0]
    assert row["schema_name"] == "dbo"
    assert row["display_name"] == "Site Master"


def test_upsert_dataset_update_does_not_disturb_other_datasets(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma")
    lookups.upsert_dataset(storage, "pwd.srishti", "pwd", "srishti")

    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", owner="Someone")

    rows = storage.read_csv(lookups.DATASETS_PATH)
    assert len(rows) == 2
    vishwakarma = next(r for r in rows if r["dataset_id"] == "pwd.vishwakarma")
    srishti = next(r for r in rows if r["dataset_id"] == "pwd.srishti")
    assert vishwakarma["owner"] == "Someone"
    assert srishti["owner"] == ""


def test_lookup_file_written_before_a_field_existed_accepts_new_rows(tmp_path):
    """datasets.csv files created before category/owner/... existed used to
    make every later upsert raise "dict contains fields not in fieldnames"."""

    storage = LocalObjectStorage(tmp_path)
    old_file = tmp_path / lookups.DATASETS_PATH
    old_file.parent.mkdir(parents=True)
    old_file.write_text("dataset_id,department_id,dataset_name\nold.ds,old,ds\n")

    lookups.upsert_dataset(storage, "pwd.vishwakarma", "pwd", "vishwakarma", owner="PWD IT Cell")

    rows = {r["dataset_id"]: r for r in storage.read_csv(lookups.DATASETS_PATH)}
    assert rows["pwd.vishwakarma"]["owner"] == "PWD IT Cell"
    assert rows["old.ds"]["owner"] == ""  # older row just gets a blank in the new column
    assert rows["old.ds"]["dataset_name"] == "ds"


def test_failed_write_leaves_previous_lookup_file_intact(tmp_path, monkeypatch):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "pwd", "Public Works Department")

    def _crash(fd):
        raise OSError("disk full")

    monkeypatch.setattr("src.storage.local.os.fsync", _crash)
    with pytest.raises(OSError, match="disk full"):
        lookups.register_department(storage, "welfare", "Social Welfare Department")
    monkeypatch.undo()

    assert storage.read_csv(lookups.DEPARTMENTS_PATH) == [
        {"department_id": "pwd", "department_name": "Public Works Department", "deleted": ""}
    ]
    leftovers = [p.name for p in (tmp_path / "_lookups").iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_a_missing_table_display_name_does_not_drop_other_batched_rows(tmp_path):
    """In a batch, one unknown table must not abandon the whole tables.csv write."""

    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_table(storage, "d.ds.real", "d.ds", "real", "public")

    with lookups.batched(storage):
        lookups.set_table_display_name(storage, "d.ds.real", "Real Table", missing_ok=True)
        lookups.set_table_display_name(storage, "d.ds.ghost", "Ghost", missing_ok=True)

    rows = {row["table_id"]: row for row in storage.read_csv(lookups.TABLES_PATH)}
    assert rows["d.ds.real"]["display_name"] == "Real Table"
    assert "d.ds.ghost" not in rows


def test_an_unknown_table_display_name_still_raises_by_default(tmp_path):
    storage = LocalObjectStorage(tmp_path)

    with pytest.raises(ValueError, match="Unknown table_id"):
        lookups.set_table_display_name(storage, "d.ds.ghost", "Ghost")
