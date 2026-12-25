# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Crash recovery: while a document has unsaved changes a copy lives in the recovery folder.

One window = one session = three files: <id>.json (the document), <id>.meta (where it came from, when) and
<id>.lock (held while the window runs). A saved or closed window deletes its copy; one killed, crashed or cut off
by a shutdown leaves it behind with a dead lock, which the next start finds with `orphans()`."""
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths

from octt import io
from octt.model import Document


def default_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation) or str(Path.home() / ".octt")
    return Path(base) / "recovery"


def _lock(d: Path, sid: str) -> QLockFile:
    lock = QLockFile(str(d / f"{sid}.lock"))
    lock.setStaleLockTime(0)  # only a dead owner makes it stale, never just age: a window may sit idle for hours
    return lock


@dataclass
class Orphan:
    id: str
    path: str | None  # the file it was editing (None = never saved)
    saved_at: float
    dir: Path

    @property
    def doc_file(self) -> Path:
        return self.dir / f"{self.id}.json"

    def load(self) -> Document:
        return io.load(self.doc_file)

    def newer_on_disk(self) -> bool:
        """The original file was changed after this copy was made: recovering and saving would overwrite that."""
        try:
            return bool(self.path) and Path(self.path).stat().st_mtime > self.saved_at
        except OSError:
            return False

    def discard(self):
        for ext in ("json", "meta", "lock"):
            (self.dir / f"{self.id}.{ext}").unlink(missing_ok=True)


class Recovery:
    def __init__(self, dir: Path | None = None):
        self.dir, self.id = Path(dir) if dir else default_dir(), uuid.uuid4().hex
        self.lock: QLockFile | None = None

    def write(self, doc: Document, path: str | None) -> bool:
        """Store the current state. Never raises: a full disk must not take the editing session down with it."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            if self.lock is None:
                self.lock = _lock(self.dir, self.id)
                self.lock.tryLock(0)
            io.save(doc, self.dir / f"{self.id}.json")
            meta = self.dir / f"{self.id}.meta"
            tmp = meta.with_suffix(".meta.tmp")
            tmp.write_text(json.dumps({"path": path, "saved_at": time.time()}), encoding="utf-8")
            tmp.replace(meta)
            return True
        except OSError:
            return False

    def clear(self):
        """The document is saved (or deliberately thrown away): nothing left to recover."""
        for ext in ("json", "meta"):
            (self.dir / f"{self.id}.{ext}").unlink(missing_ok=True)

    def close(self):
        self.clear()
        if self.lock is not None:
            self.lock.unlock()
            self.lock = None


def orphans(dir: Path | None = None) -> list[Orphan]:
    """Copies left by sessions that no longer run, newest first."""
    d = Path(dir) if dir else default_dir()
    out = []
    for meta in d.glob("*.meta"):
        sid = meta.stem
        probe = _lock(d, sid)
        if not probe.tryLock(0):
            continue  # its window is still running
        probe.unlock()
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            o = Orphan(sid, info.get("path"), float(info["saved_at"]), d)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if o.doc_file.exists():
            out.append(o)
    return sorted(out, key=lambda o: -o.saved_at)
