"""Atomic local inventory storage with optimistic revisions and retained backups.

Never opens production HA storage. A separate process lock prevents two writers
from both passing the revision check. A crash can leave a .lock file; investigate
and remove only that stale lock rather than automatically breaking a live lock.
"""

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from .inventory import empty, validate


def encode(doc):
    validate(doc)
    return (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


class InventoryStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return empty()
        return validate(json.loads(self.path.read_text(encoding="utf-8")))

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(self.path.suffix + ".lock")
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.close(fd)
            yield
        finally:
            lock.unlink()

    def save(self, doc, *, expected_revision):
        """Return the committed document; conflict leaves existing bytes intact."""
        validate(doc)
        with self._locked():
            current = self.load()
            if current["revision"] != expected_revision or doc["revision"] != expected_revision:
                raise ValueError("Inventory changed; reload before saving")
            updated = deepcopy(doc)
            updated["revision"] += 1
            new_bytes = encode(updated)
            if self.path.exists():
                old = self.path.read_bytes()
                digest = hashlib.sha256(old).hexdigest()
                backup = self.path.parent / (self.path.name + ".history")
                backup.mkdir(exist_ok=True)
                target = backup / f"{current['revision']:08d}-{digest}.json"
                if not target.exists():
                    with target.open("xb") as stream:
                        stream.write(old)
                        stream.flush()
                        os.fsync(stream.fileno())
                elif target.read_bytes() != old:
                    raise ValueError("Backup integrity conflict")
            fd, name = tempfile.mkstemp(prefix=self.path.name + ".", dir=self.path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(new_bytes)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, self.path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
            return updated

    def restore(self, backup_path, *, expected_revision):
        """Restore content as a NEW revision, retaining the version being replaced."""
        backup_path = Path(backup_path)
        raw = backup_path.read_bytes()
        digest = backup_path.stem.rsplit("-", 1)[-1]
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Backup checksum does not match filename")
        restored = validate(json.loads(raw))
        restored["revision"] = expected_revision
        return self.save(restored, expected_revision=expected_revision)
