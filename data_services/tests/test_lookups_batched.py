"""lookups.batched(): registry upserts are queued and written once per file."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from src.schema_registry.registry import lookups
from src.storage.local import LocalObjectStorage


class CountingStorage(LocalObjectStorage):
    """Local storage that counts writes and locks per path."""

    def __init__(self, root):
        super().__init__(root)
        self.writes: dict[str, int] = {}
        self.locks: dict[str, int] = {}

    def write_csv(self, path, rows):
        self.writes[path] = self.writes.get(path, 0) + 1
        super().write_csv(path, rows)

    def lock(self, path):
        self.locks[path] = self.locks.get(path, 0) + 1
        return super().lock(path)


def test_batch_writes_each_lookup_file_once(tmp_path):
    storage = CountingStorage(tmp_path)
    with lookups.batched(storage):
        for i in range(20):
            lookups.upsert_dataset(storage, "d.ds", "d", "ds", owner="Owner")
            lookups.upsert_table(storage, f"d.ds.t{i}", "d.ds", f"t{i}", "public")
            lookups.append_run(storage, {"run_id": f"r{i}", "table_id": f"d.ds.t{i}"})
        assert not storage.exists(lookups.TABLES_PATH)  # nothing written until the block ends

    for path in (lookups.DATASETS_PATH, lookups.TABLES_PATH, lookups.RUNS_PATH):
        assert storage.writes[path] == 1
        assert storage.locks[path] == 1
    assert len(storage.read_csv(lookups.TABLES_PATH)) == 20
    assert len(storage.read_csv(lookups.RUNS_PATH)) == 20
    assert len(storage.read_csv(lookups.DATASETS_PATH)) == 1


def test_batch_result_matches_unbatched(tmp_path):
    def apply(storage):
        lookups.upsert_dataset(storage, "d.ds", "d", "ds", owner="Owner", category="CAT-3")
        lookups.upsert_dataset(storage, "d.ds", "d", "ds", steward="Steward")  # blank owner carries forward
        lookups.upsert_table(storage, "d.ds.t", "d.ds", "t", "public")
        lookups.set_dataset_fields(storage, "d.ds", "d", "ds", {"owner": "Catalog Owner"})
        lookups.append_run(storage, {"run_id": "r1", "table_id": "d.ds.t", "mode": "create"})

    plain = LocalObjectStorage(tmp_path / "plain")
    apply(plain)
    batched = LocalObjectStorage(tmp_path / "batched")
    with lookups.batched(batched):
        apply(batched)

    for path in (lookups.DATASETS_PATH, lookups.TABLES_PATH, lookups.RUNS_PATH):
        assert batched.read_csv(path) == plain.read_csv(path)


def test_carry_forward_merges_against_existing_rows_at_flush(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.upsert_dataset(storage, "d.ds", "d", "ds", owner="Existing Owner", category="CAT-1")
    with lookups.batched(storage):
        lookups.upsert_dataset(storage, "d.ds", "d", "ds", frequency="Annual")
    row = lookups.get_dataset(storage, "d.ds")
    assert (row["owner"], row["category"], row["frequency"]) == ("Existing Owner", "CAT-1", "Annual")


def test_batch_flushes_even_when_the_block_raises(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    with pytest.raises(RuntimeError):
        with lookups.batched(storage):
            lookups.append_run(storage, {"run_id": "r1", "table_id": "d.ds.t", "error": "boom"})
            raise RuntimeError("ingest failed")
    assert [r["run_id"] for r in storage.read_csv(lookups.RUNS_PATH)] == ["r1"]


def test_reads_inside_batch_use_one_cached_read(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    lookups.register_department(storage, "d", "Dept")
    calls = {"n": 0}
    original = storage.read_csv

    def counting_read(path):
        if path == lookups.DEPARTMENTS_PATH:
            calls["n"] += 1
        return original(path)

    storage.read_csv = counting_read
    with lookups.batched(storage):
        assert all(lookups.department_exists(storage, "d") for _ in range(50))
    assert calls["n"] == 1


def test_batch_is_thread_safe(tmp_path):
    storage = CountingStorage(tmp_path)
    with lookups.batched(storage):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(
                lambda i: (lookups.upsert_table(storage, f"d.ds.t{i}", "d.ds", f"t{i}", "public"),
                           lookups.append_run(storage, {"run_id": f"r{i}", "table_id": f"d.ds.t{i}"})),
                range(200),
            ))
    assert len(storage.read_csv(lookups.TABLES_PATH)) == 200
    assert len(storage.read_csv(lookups.RUNS_PATH)) == 200
    assert storage.writes[lookups.TABLES_PATH] == 1


def test_nested_batch_joins_the_outer_one(tmp_path):
    storage = CountingStorage(tmp_path)
    with lookups.batched(storage):
        with lookups.batched(storage):
            lookups.upsert_table(storage, "d.ds.t1", "d.ds", "t1", "public")
        assert not storage.exists(lookups.TABLES_PATH)
        lookups.upsert_table(storage, "d.ds.t2", "d.ds", "t2", "public")
    assert storage.writes[lookups.TABLES_PATH] == 1
    assert len(storage.read_csv(lookups.TABLES_PATH)) == 2
