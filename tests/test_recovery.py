"""Crash recovery: unsaved work survives a kill; saved or closed work leaves nothing behind."""
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from octt import io, recovery
from octt.demo import demo
from octt.model import Document
from octt.rules.place import plan_place
from octt.commands import PlacementEdit
from octt.ui import main_window as mw

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parent.parent


def tmp() -> Path:
    return Path(tempfile.mkdtemp())


def window(rdir, doc=None, path=None):
    prefs = QSettings(str(tmp() / "prefs.ini"), QSettings.IniFormat)
    w = mw.MainWindow(doc, path, settings=prefs, recovery_dir=rdir)
    w.show()
    return w


def edit(w, term=3):
    remove, add, errors = plan_place(w.doc, 3, term, 3, None, None)
    assert add and not errors
    w.undo.push(PlacementEdit(w.doc, remove, add, "Place", w.placements_changed))


def files(rdir, ext):
    return sorted(Path(rdir).glob(f"*.{ext}"))


def test_an_edit_is_autosaved_soon_and_undoing_back_to_clean_removes_it():
    r = tmp()
    w = window(r, demo())
    assert not files(r, "json")  # nothing unsaved yet
    edit(w)
    assert w._autosave.isActive()  # scheduled, not written on the GUI thread per keystroke
    w.flush_recovery()
    (f,) = files(r, "json")
    assert len(io.load(f).placements) == len(w.doc.placements)
    w.undo.undo()
    assert not files(r, "json") and not files(r, "meta")


def test_saving_or_closing_leaves_nothing_to_recover_and_releases_the_lock():
    r = tmp()
    w = window(r, demo(), str(tmp() / "t.json"))
    edit(w)
    w.flush_recovery()
    assert files(r, "json")
    w.save()
    assert not files(r, "json")
    edit(w, 4)
    w.flush_recovery()
    assert files(r, "json")
    mw.QMessageBox.exec = lambda self: mw.QMessageBox.Discard  # "don't save" on close
    try:
        mw.MainWindow.maybe_save = lambda self: True
        w.close()
    finally:
        del mw.MainWindow.maybe_save
        del mw.QMessageBox.exec
    assert not files(r, "json") and not files(r, "lock")


def test_a_live_session_is_not_an_orphan_but_a_killed_one_is():
    r = tmp()
    live = recovery.Recovery(r)
    assert live.write(demo(), "/x/live.json")
    assert recovery.orphans(r) == []  # we hold its lock
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import os, signal\n"
            "from octt import recovery; from octt.demo import demo\n"
            f"rec = recovery.Recovery({str(r)!r}); rec.write(demo(), '/x/dead.json')\n"
            "print('written', flush=True); os.kill(os.getpid(), signal.SIGKILL)")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert "written" in p.stdout and p.returncode == -signal.SIGKILL
    (o,) = recovery.orphans(r)
    assert o.path == "/x/dead.json" and len(o.load().courses) == len(demo().courses)
    o.discard()
    assert recovery.orphans(r) == [] and files(r, "json")  # the live one is untouched
    live.close()
    assert not files(r, "json")


def click_later(text):
    def go():
        box = APP.activeModalWidget()
        if not isinstance(box, QMessageBox):
            return QTimer.singleShot(20, go)
        next(b for b in box.findChildren(QPushButton) if b.text() == text).click()
    QTimer.singleShot(20, go)


def test_recover_loads_the_work_unsaved_and_protects_it_before_dropping_the_old_copy():
    r = tmp()
    dead = recovery.Recovery(r)
    d = demo()
    d.placements = d.placements[:0]
    dead.write(d, str(tmp() / "orig.json"))
    dead.lock = None  # simulate the death: lock gone with the process
    os.remove(r / f"{dead.id}.lock") if (r / f"{dead.id}.lock").exists() else None
    (o,) = recovery.orphans(r)
    w = window(r)
    click_later("Recover")
    assert w.offer_recovery(o)
    assert w.path == o.path and w.isWindowModified() and len(w.doc.courses) == len(d.courses)
    assert len(files(r, "json")) == 1 and files(r, "json")[0].stem == w.recovery.id  # ours replaced theirs
    w2 = window(r)
    assert recovery.orphans(r) == []


def test_discard_deletes_and_decide_later_keeps():
    r = tmp()
    for choice, kept in (("Decide later", 1), ("Discard", 0)):
        rec = recovery.Recovery(r)
        rec.write(demo(), None)
        rec.lock.unlock()
        rec.lock = None
        (o,) = recovery.orphans(r)
        click_later(choice)
        assert not window(r).offer_recovery(o)
        assert len(recovery.orphans(r)) == kept
        for x in recovery.orphans(r):
            x.discard()


def test_newer_file_on_disk_is_flagged_and_a_failing_disk_never_raises():
    r = tmp()
    f = tmp() / "orig.json"
    io.save(Document(), f)
    rec = recovery.Recovery(r)
    rec.write(demo(), str(f))
    rec.lock.unlock()
    rec.lock = None
    (o,) = recovery.orphans(r)
    assert not o.newer_on_disk()
    os.utime(f, (time.time() + 60, time.time() + 60))
    assert o.newer_on_disk()
    blocker = tmp() / "afile"
    blocker.write_text("x")
    assert recovery.Recovery(blocker / "sub").write(demo(), None) is False  # a file where the folder should be


def test_without_a_recovery_dir_nothing_is_written():
    w = window(None, demo())
    edit(w)
    w.flush_recovery()
    assert w.recovery is None and not w._autosave.isActive()


def test_sigterm_on_the_real_app_flushes_unsaved_work_for_the_next_start():
    data = tmp()  # becomes XDG_DATA_HOME, so the app's recovery folder is a throwaway
    code = (f"import sys, os, signal, runpy; sys.path.insert(0, {str(ROOT)!r}); sys.argv = ['octt', '--demo']\n"
            "from PySide6.QtCore import QTimer\n"
            "from octt.ui import main_window as mw\n"
            "from octt.rules.place import plan_place\n"
            "from octt.commands import PlacementEdit\n"
            "show = mw.MainWindow.show\n"
            "def patched(self):\n"
            "    show(self)\n"
            "    def go():\n"
            "        rm, add, _ = plan_place(self.doc, 3, 3, 3, None, None)\n"
            "        self.undo.push(PlacementEdit(self.doc, rm, add, 'x', self.placements_changed))\n"
            "        QTimer.singleShot(50, lambda: os.kill(os.getpid(), signal.SIGTERM))  # before the 1 s autosave fires\n"
            "    QTimer.singleShot(300, go)\n"
            "mw.MainWindow.show = patched\n"
            "runpy.run_module('octt', run_name='__main__')\n")
    env = {**os.environ, "XDG_DATA_HOME": str(data), "QT_QPA_PLATFORM": "offscreen", "HOME": str(data)}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0, p.stderr[-800:]
    found = list(data.rglob("recovery/*.json"))
    assert len(found) == 1, (found, p.stderr[-500:])
    assert len(io.load(found[0]).placements) == len(demo().placements) + 1  # the edit that was never saved
    (o,) = recovery.orphans(found[0].parent)
    assert o.path is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
