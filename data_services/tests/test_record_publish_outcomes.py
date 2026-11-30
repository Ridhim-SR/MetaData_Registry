"""lookups.record_publish_outcomes: every table's publish result in one runs.csv update."""

from src.schema_registry.catalog import parse_catalog
from src.schema_registry.registry import lookups
from src.schema_registry.sync import sync
from src.storage.local import LocalObjectStorage

from tests.test_sync import _CATALOG, _fake_client


class CountingStorage(LocalObjectStorage):
    def __init__(self, root):
        super().__init__(root)
        self.writes: dict[str, int] = {}

    def write_csv(self, path, rows):
        self.writes[path] = self.writes.get(path, 0) + 1
        super().write_csv(path, rows)


def _runs(storage, rows):
    storage.write_csv(lookups.RUNS_PATH, [{f: r.get(f, "") for f in lookups.RUN_FIELDS} for r in rows])


def test_updates_the_newest_snapshot_row_per_table_in_one_write(tmp_path):
    storage = CountingStorage(tmp_path)
    _runs(storage, [
        {"run_id": "r1", "table_id": "a", "publish_status": "published"},
        {"run_id": "r2", "table_id": "a", "publish_status": "unpublished"},
        {"run_id": "r3", "table_id": "a", "publish_status": "not_attempted", "error": "parse failed"},
        {"run_id": "r4", "table_id": "b", "publish_status": "unpublished"},
    ])
    storage.writes.clear()

    changed = lookups.record_publish_outcomes(storage, {"a": ("published", ""), "b": ("failed", "boom")})

    assert changed == 2
    assert storage.writes == {lookups.RUNS_PATH: 1}
    rows = {r["run_id"]: r for r in storage.read_csv(lookups.RUNS_PATH)}
    assert rows["r1"]["publish_status"] == "published"      # older row untouched
    assert rows["r2"]["publish_status"] == "published"      # newest snapshot row for a
    assert rows["r3"]["publish_status"] == "not_attempted"  # wrote no snapshot -- never the target
    assert (rows["r4"]["publish_status"], rows["r4"]["error"]) == ("failed", "boom")


def test_matches_the_old_per_table_update(tmp_path):
    rows = [
        {"run_id": "r1", "table_id": "a", "publish_status": "unpublished"},
        {"run_id": "r2", "table_id": "b", "publish_status": "failed", "error": "old"},
    ]
    old = LocalObjectStorage(tmp_path / "old")
    _runs(old, rows)
    for table_id, (status, error) in {"a": ("published", ""), "b": ("published", "")}.items():
        run = lookups.latest_snapshot_run(old, table_id)
        lookups.update_run(old, run["run_id"], publish_status=status, error=error)
    new = LocalObjectStorage(tmp_path / "new")
    _runs(new, rows)
    lookups.record_publish_outcomes(new, {"a": ("published", ""), "b": ("published", "")})
    assert new.read_csv(lookups.RUNS_PATH) == old.read_csv(lookups.RUNS_PATH)


def test_no_write_when_nothing_changes(tmp_path):
    storage = CountingStorage(tmp_path)
    _runs(storage, [{"run_id": "r1", "table_id": "a", "publish_status": "published"}])
    storage.writes.clear()
    assert lookups.record_publish_outcomes(storage, {"a": ("published", ""), "unknown": ("published", "")}) == 0
    assert storage.writes == {}


def test_sync_publish_phase_writes_runs_csv_once(tmp_path):
    storage = CountingStorage(tmp_path / "storage")
    storage.write_bytes("inputs/pwd/works.txt", b"work_id integer NOT NULL, total_cost numeric")
    storage.write_bytes("inputs/pwd/tenders.txt", b"tender_id integer NOT NULL, firm_pannumber character varying(10)")
    sync(storage, parse_catalog(_CATALOG), client=_fake_client())  # first sync: ingest + publish
    storage.writes.clear()

    sync(storage, parse_catalog(_CATALOG), client=_fake_client())  # unchanged files: publish only

    assert storage.writes.get(lookups.RUNS_PATH, 0) <= 1
    assert {r["publish_status"] for r in storage.read_csv(lookups.RUNS_PATH)} == {"published"}
