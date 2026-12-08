"""Decide "this file is unchanged" from storage listings, without downloads.

sync's change check used to cost ~8 storage requests per table: HEAD + GET of
the department's input file to hash it, then a LIST of the table's archive
folder and a GET of the newest `.sha256` sidecar -- and all of that again for
the table's metadata file. On Dev Wasabi (~330 ms per request) that was ~70 s
for Horticulture's 162 tables even when nothing had changed.

S3 already stores a fingerprint for every object (the ETag: the content's MD5
for a single-part upload), and LIST returns it for free, 1,000 objects per
request. So a department's inputs folder and its archive folder are listed
once per sync, and a table is unchanged when its input file's MD5 equals the
MD5 of the newest archived copy -- the exact bytes the last ingest parsed.

Safety: this only ever answers "unchanged" (equal MD5s of byte-identical
copies, with the archive's `.sha256` sidecar present, as the exact check
requires). Anything else -- different or non-MD5 ETags (multipart uploads,
encrypted objects), local file paths, a backend without listings, a missing
file -- returns False and the caller runs the original download + SHA-256
check unchanged. A real change can therefore never be skipped.
"""

from __future__ import annotations

import re
import threading

from src.schema_registry.inputs import STORAGE_SCHEME
from src.storage.base import ObjectStorage
from src.utils.logger import get_logger

logger = get_logger(__name__)

_MD5 = re.compile(r"^[0-9a-f]{32}$")


def _root(key: str) -> str:
    """The folder listed once per sync for `key`: its first two segments
    (`inputs/<dept>/`, `department/<dept>/`), or its parent folder when the
    key is shallower. Never the whole bucket."""

    parts = key.strip("/").split("/")
    if len(parts) > 2:
        return "/".join(parts[:2]) + "/"
    if len(parts) == 2:
        return parts[0] + "/"
    return ""


class ChangeIndex:
    """Per-sync cache of `storage.list_etags()` results, shared by threads."""

    def __init__(self, storage: ObjectStorage) -> None:
        self.storage = storage
        self._lock = threading.Lock()
        self._root_locks: dict[str, threading.Lock] = {}
        self._listings: dict[str, dict[str, str] | None] = {}

    def _listing(self, key: str) -> dict[str, str] | None:
        root = _root(key)
        if not root:
            return None
        with self._lock:
            if root in self._listings:
                return self._listings[root]
            root_lock = self._root_locks.setdefault(root, threading.Lock())
        with root_lock:  # one LIST per root even when many threads ask at once
            with self._lock:
                if root in self._listings:
                    return self._listings[root]
            try:
                listing = self.storage.list_etags(root)
            except Exception as exc:  # noqa: BLE001 -- fall back to the exact check
                logger.warning(f"Change check: couldn't list {root} ({exc}); using full downloads")
                listing = None
            with self._lock:
                self._listings[root] = listing
            return listing

    def _etag(self, key: str) -> str | None:
        listing = self._listing(key)
        return None if listing is None else listing.get(key)

    def has(self, ref: str) -> bool:
        """True if `ref` is a storage:<key> the listing shows exists."""

        if not ref.startswith(STORAGE_SCHEME):
            return False
        return self._etag(ref[len(STORAGE_SCHEME):].lstrip("/")) is not None

    def same_as_latest_archive(self, ref: str, archive_prefix: str, metadata: bool) -> bool:
        """True only if `ref`'s content provably equals the newest archived
        copy under `archive_prefix` (metadata copies are the `__metadata__`
        ones, matching sync._latest_archived_sha). False means "check the
        slow, exact way", not "changed"."""

        if not ref.startswith(STORAGE_SCHEME):
            return False
        input_tag = self._etag(ref[len(STORAGE_SCHEME):].lstrip("/"))
        listing = self._listing(archive_prefix)
        if not input_tag or not _MD5.match(input_tag) or listing is None:
            return False
        archived = sorted(
            path for path in listing
            if path.startswith(archive_prefix)
            and not path.endswith(".sha256")
            and ("__metadata__" in path) == metadata
        )
        if not archived:
            return False
        latest = archived[-1]
        # The exact check compares against the newest `.sha256`; require it
        # to exist for this copy so both checks look at the same archive.
        if f"{latest}.sha256" not in listing:
            return False
        return listing[latest] == input_tag
