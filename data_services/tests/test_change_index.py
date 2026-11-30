"""change_index: "unchanged" decided from listings, never at the expense of a real change."""

import hashlib

from src.schema_registry import inputs
from src.schema_registry.change_index import ChangeIndex, _root
from src.storage.local import LocalObjectStorage

PREFIX = "department/d/ds/t/raw/source/"


def _archive(storage, name, data):
    inputs.archive(storage, f"{PREFIX}{name}", data)


class CountingStorage(LocalObjectStorage):
    def __init__(self, root):
        super().__init__(root)
        self.listed = []
        self.downloads = 0

    def list_etags(self, prefix):
        self.listed.append(prefix)
        return super().list_etags(prefix)

    def read_bytes(self, path):
        self.downloads += 1
        return super().read_bytes(path)


def test_root_is_two_segments_and_never_the_whole_bucket():
    assert _root("inputs/hort/a/b.csv") == "inputs/hort/"
    assert _root("department/d/ds/t/raw/source/") == "department/d/"
    assert _root("inputs/file.csv") == "inputs/"
    assert _root("file.csv") == ""


def test_identical_content_is_unchanged_without_downloading(tmp_path):
    storage = CountingStorage(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"a,b\n1,2\n")
    _archive(storage, "20260101T000000000000Z__t.csv", b"a,b\n1,2\n")
    index = ChangeIndex(storage)
    assert index.same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is True
    assert storage.downloads == 0


def test_changed_content_is_not_unchanged(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"a,b\n1,3\n")
    _archive(storage, "20260101T000000000000Z__t.csv", b"a,b\n1,2\n")
    assert ChangeIndex(storage).same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is False


def test_compares_against_the_newest_archive_only(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"old")
    _archive(storage, "20260101T000000000000Z__t.csv", b"old")
    _archive(storage, "20260201T000000000000Z__t.csv", b"new")
    assert ChangeIndex(storage).same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is False


def test_metadata_and_source_archives_are_kept_apart(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"source")
    storage.write_bytes("inputs/d/t_meta.csv", b"meta")
    _archive(storage, "20260101T000000000000Z__t.csv", b"source")
    _archive(storage, "20260101T000000000000Z__metadata__t_meta.csv", b"meta")
    index = ChangeIndex(storage)
    assert index.same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is True
    assert index.same_as_latest_archive("storage:inputs/d/t_meta.csv", PREFIX, metadata=True) is True
    assert index.same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=True) is False


def test_missing_sha256_sidecar_falls_back(tmp_path):
    storage = LocalObjectStorage(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"x")
    storage.write_bytes(f"{PREFIX}20260101T000000000000Z__t.csv", b"x")  # no .sha256 written
    assert ChangeIndex(storage).same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is False


def test_non_md5_etags_never_count_as_equal(tmp_path):
    class MultipartLike(LocalObjectStorage):
        def list_etags(self, prefix):
            return {k: hashlib.md5(k.encode()).hexdigest()[:32] + "-2" for k in super().list_etags(prefix)}

    storage = MultipartLike(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"x")
    _archive(storage, "20260101T000000000000Z__t.csv", b"x")
    assert ChangeIndex(storage).same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is False


def test_backend_without_listings_and_local_paths_fall_back(tmp_path):
    class NoEtags(LocalObjectStorage):
        def list_etags(self, prefix):
            return None

    storage = NoEtags(tmp_path)
    storage.write_bytes("inputs/d/t.csv", b"x")
    _archive(storage, "20260101T000000000000Z__t.csv", b"x")
    index = ChangeIndex(storage)
    assert index.has("storage:inputs/d/t.csv") is False
    assert index.same_as_latest_archive("storage:inputs/d/t.csv", PREFIX, metadata=False) is False
    assert ChangeIndex(LocalObjectStorage(tmp_path)).same_as_latest_archive(str(tmp_path / "t.csv"), PREFIX, False) is False


def test_each_root_is_listed_once(tmp_path):
    storage = CountingStorage(tmp_path)
    for i in range(20):
        storage.write_bytes(f"inputs/d/t{i}.csv", b"x")
    _archive(storage, "20260101T000000000000Z__t.csv", b"x")
    index = ChangeIndex(storage)
    for i in range(20):
        index.same_as_latest_archive(f"storage:inputs/d/t{i}.csv", PREFIX, metadata=False)
    assert sorted(storage.listed) == ["department/d/", "inputs/d/"]
