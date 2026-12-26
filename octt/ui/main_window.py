# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
import copy
import os
import re
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QIcon, QKeySequence, QPalette, QShortcut, QUndoStack
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton, QSplitter, QStackedWidget,
                               QStyle, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from octt import i18n, io, ops, overview, recovery, views
from octt.i18n import LANGUAGES, N_, iso, t as tr
from octt.ui.properties_dialog import PropertiesDialog
from octt.commands import PlacementEdit, StateEdit, snapshot
from octt.model import Document
from octt.rules.place import bad_slots, plan_place, plan_unplace, set_locked
from octt.rules.soft import score
from octt.ui import language, theme
from octt.ui.dialogs import KINDS, EditDialog, SettingsDialog
from octt.ui.freetime_dialog import FreeTimeDialog
from octt.ui.grid import Block, Grid, LessonList, padlock, swatch
from octt.ui.manage import ManageDialog
from octt.ui.newdoc_dialog import NewDocumentDialog
from octt.ui.overview import OverviewPage
from octt.ui.problems import CONFLICT, PLACE, PREF, ProblemsPanel, rows as problem_rows
from octt.ui.report_dialog import ReportDialog
from octt.ui.solve_dialog import SolveDialog

KIND = Qt.UserRole + 1  # tree/list item -> (kind, id)
NAME = Qt.UserRole + 2  # the bare name (the visible text also carries "· n to place"), what the filter matches
LEFT = Qt.UserRole + 3  # lessons still to place under this item
HEAD = "head"  # a tree item that only gathers groups: a faculty, or the groups without classes
BIG = 30  # with more classes than this the tree opens folded
FILTER = "Timetable (*.json *.octt *.xml)"
MAX_RECENT = 8


def filter_item(it: QTreeWidgetItem, q: str, only: bool, inherited: bool = False) -> bool:
    """Show/hide a tree branch: it stays when its name matches (then so do its children) or a child stays."""
    match = inherited or q in (it.data(0, NAME) or "").lower()
    kids = [filter_item(it.child(i), q, only, match) for i in range(it.childCount())]
    show = (match and (not only or (it.data(0, LEFT) or 0) > 0)) or any(kids)
    it.setHidden(not show)
    return show


def push_recent(recent: list[str], path: str, limit: int = MAX_RECENT) -> list[str]:
    return [path, *[p for p in recent if p != path]][:limit]


class MainWindow(QMainWindow):
    AUTOSAVE_MS = 1000  # unsaved changes reach the recovery folder at most this late

    def __init__(self, doc: Document | None = None, path: str | None = None, settings: QSettings | None = None,
                 recovery_dir: Path | None = None):
        """recovery_dir: where unsaved work is kept for crash recovery; None = do not keep any (tests, scripts)."""
        super().__init__()
        self.recovery = recovery.Recovery(recovery_dir) if recovery_dir else None
        self._autosave = QTimer(self, singleShot=True, interval=self.AUTOSAVE_MS, timeout=self.flush_recovery)
        self.prefs = settings or QSettings("OpenCTT", "OpenCTT")
        self.view: views.View | None = None
        self._hint_text = ""  # what _hint last put in the status bar
        self._tree_doc = None  # the document the tree was built for
        self._actions: list[QAction] = []
        self.path: str | None = None
        self.undo = QUndoStack(self)
        self.manager: ManageDialog | None = None  # created on first use
        self.read_only = False  # the lock: lessons on the grid cannot change while it is on
        self.undo.cleanChanged.connect(self._modified)
        self.undo.canUndoChanged.connect(self._undo_state)
        self.undo.canRedoChanged.connect(self._undo_state)
        self.undo.indexChanged.connect(self._dirty)
        self.undo.cleanChanged.connect(self._dirty)  # saving marks the stack clean without moving its index
        self.undo.indexChanged.connect(self._undo_state)
        self._build_widgets()
        self._build_actions()
        self.retranslate(rebuild_actions=False)
        self.restore_geometry()
        self.load(doc or Document(), path)

    # --- widgets ------------------------------------------------------------------------------
    def _build_widgets(self):
        self.tree = QTreeWidget(headerHidden=True)
        self.teachers, self.rooms = QListWidget(), QListWidget()
        self.tabs = QTabWidget()
        for w in (self.tree, self.teachers, self.rooms):
            self.tabs.addTab(w, "")  # titles are set in retranslate()
            w.setContextMenuPolicy(Qt.CustomContextMenu)
            w.customContextMenuRequested.connect(self._menu)
        self.todo_title = QLabel()
        bold = self.todo_title.font()
        bold.setBold(True)
        self.todo_title.setFont(bold)
        self.todo = LessonList()
        left = QWidget()
        lay = self.left_lay = QVBoxLayout(left)
        self.filter = QLineEdit(clearButtonEnabled=True)
        self.filter.textChanged.connect(lambda *_: self._apply_filter())
        self.only_left = QCheckBox()
        self.only_left.toggled.connect(lambda *_: self._apply_filter())
        QShortcut(QKeySequence.Find, self, activated=self.focus_filter)
        lay.addWidget(self.filter)
        lay.addWidget(self.only_left)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.todo_title)
        bl.addWidget(self.todo)
        self.left_split = QSplitter(Qt.Vertical)
        self.left_split.addWidget(self.tabs)
        self.left_split.addWidget(bottom)
        self.left_split.setStretchFactor(0, 3)
        self.left_split.setStretchFactor(1, 2)
        self.left_split.setChildrenCollapsible(False)
        lay.addWidget(self.left_split)

        self.title_lbl, self.summary_lbl, self.banner = QLabel(), QLabel(), QLabel()
        f = self.title_lbl.font()
        f.setPointSizeF(f.pointSizeF() * 1.5)
        f.setBold(True)
        self.title_lbl.setFont(f)
        self.summary_lbl.setForegroundRole(QPalette.PlaceholderText)  # palette roles, not stylesheets: they follow the theme
        self.banner.setWordWrap(True)
        for lbl in (self.title_lbl, self.summary_lbl, self.banner):  # they show names from the file: never read them as HTML
            lbl.setTextFormat(Qt.PlainText)
        self.hint_box = QFrame(objectName="hint")  # what to do next, with the buttons that do it
        hb = QHBoxLayout(self.hint_box)
        hb.setContentsMargins(8, 4, 8, 4)
        hb.addWidget(self.banner, 1)
        self.hint_btns = [QPushButton() for _ in range(3)]
        for i, b in enumerate(self.hint_btns):
            b.clicked.connect(lambda _=False, i=i: self._hint_fns[i]())
            hb.addWidget(b)
        self._hint_fns = []
        self.lock_banner = QLabel(alignment=Qt.AlignCenter, wordWrap=True)  # explicit colours (amber, dark text): readable in light and dark themes
        self.lock_banner.setStyleSheet(theme.LOCK_BANNER)
        self.hint_box.setStyleSheet(theme.hint_css())
        self.grid = Grid()
        right = QWidget()
        rl = self.right_lay = QVBoxLayout(right)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(self.title_lbl)
        hl.addWidget(self.summary_lbl)
        rl.addWidget(head)
        rl.addWidget(self.lock_banner)
        rl.addWidget(self.hint_box)
        rl.addWidget(self.grid, 1)

        self.split = QSplitter()
        self.split.addWidget(left)
        self.split.addWidget(right)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([300, 800])
        self.split.setChildrenCollapsible(False)
        self.overview = OverviewPage()
        self.overview.grid.place.connect(lambda cid, term, day: self.place(cid, None, term, day))
        self.overview.grid.remove.connect(self.unplace)
        self.overview.grid.move.connect(self.place)
        self.overview.grid.say.connect(lambda text: self.statusBar().showMessage(text, 5000))
        self.overview.grid.open_view.connect(self.show_view)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.split)
        self.pages.addWidget(self.overview)
        self.setCentralWidget(self.pages)

        self.problems = ProblemsPanel(self)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.problems)
        self.problems.hide()
        self.problems.jump.connect(self.show_view)
        self.problems.visibilityChanged.connect(lambda on: on and self.refresh())
        self.problems.visibilityChanged.connect(  # the panel takes height from the list: keep the picked line in sight
            lambda on: on and self.tree.currentItem() and QTimer.singleShot(0, lambda: self.tree.scrollToItem(self.tree.currentItem())))
        self.problems.toggleViewAction().setShortcut("F6")
        self.status_btns = {k: QPushButton(flat=True) for k in (PLACE, CONFLICT, PREF)}  # how the timetable stands
        for k, b in self.status_btns.items():
            b.clicked.connect(lambda _=False, k=k: self.toggle_problems(k))
            self.statusBar().addPermanentWidget(b)

        self.tree.currentItemChanged.connect(lambda *_: self.refresh())
        self.teachers.currentItemChanged.connect(lambda *_: self.refresh())
        self.rooms.currentItemChanged.connect(lambda *_: self.refresh())
        self.tabs.currentChanged.connect(self._tab_changed)
        for w in (self.tree, self.teachers, self.rooms):
            w.itemDoubleClicked.connect(lambda *_: self.edit_selected())
        sc = QShortcut(QKeySequence.Delete, self.tabs, activated=self.delete_selected)
        sc.setContext(Qt.WidgetWithChildrenShortcut)

        self.todo.currentItemChanged.connect(self._arm)
        self.grid.zoom_step.connect(self.zoom_by)
        self.grid.cancel.connect(lambda: self.todo.setCurrentRow(-1))
        self.todo.drag_begin.connect(self._tint)
        self.grid.drag_begin.connect(self._tint)
        self.todo.drag_end.connect(self.refresh)
        self.grid.drag_end.connect(self.refresh)
        self.grid.dropped.connect(self.place)
        self.todo.unplaced.connect(self.unplace)
        self.grid.remove.connect(self.unplace)
        self.grid.edit_course.connect(self.edit_course)
        self.grid.hint.connect(self._hint)
        self.grid.menu.connect(self._cell_menu)

    @property
    def language(self) -> str:
        return i18n.language()

    def set_language(self, code: str):
        """Switch the UI language live: persists the choice, mirrors the layout for Arabic, rebuilds the texts."""
        language.apply(code)
        self.prefs.setValue("language", i18n.language())
        if self.manager:  # rebuilt in the new language next time it opens
            self.manager.deleteLater()
            self.manager = None
        self.retranslate()

    def retranslate(self, rebuild_actions: bool = True):
        if rebuild_actions:
            self.menuBar().clear()
            self.removeToolBar(self.toolbar)
            self.toolbar.deleteLater()
            for a in self._actions:
                a.deleteLater()
            self._actions.clear()
            self._build_actions()
        # contents margins are physical (left/right), so mirror them by hand: no gap at the window edge, gap at the splitter
        rtl = i18n.is_rtl()
        self.left_lay.setContentsMargins(*((0, 6, 6, 6) if rtl else (6, 6, 0, 6)))
        self.right_lay.setContentsMargins(*((6, 6, 0, 6) if rtl else (0, 6, 6, 6)))
        for lbl in (self.title_lbl, self.summary_lbl):  # plain text aligns by its own script: pin it, or a Latin name sits left in Arabic
            lbl.setAlignment(Qt.AlignAbsolute | (Qt.AlignRight if rtl else Qt.AlignLeft) | Qt.AlignVCenter)
        for i, key in enumerate((N_("Classes"), N_("Teachers"), N_("Rooms"))):
            self.tabs.setTabText(i, tr(key))
        for w in (self.tree, self.teachers, self.rooms):
            w.setToolTip(tr("Double-click to edit · right-click for actions"))
        self.problems.retranslate()
        self.overview.retranslate()
        self.problems.toggleViewAction().setText(tr("&Problems panel"))
        self.filter.setPlaceholderText(tr("Filter (Ctrl+F)"))
        self.only_left.setText(tr("Only with lessons to place"))
        self.todo.setToolTip(tr("Click a lesson, then click a green cell on the grid to place it (Esc cancels) · or drag it"))
        for k, tip in ((PLACE, N_("Lessons on the grid, of all the lessons the courses need. Click to list the missing ones.")),
                       (CONFLICT, N_("Lessons that break a rule that must hold: someone in two places at once, an unsuitable room… Click to list them.")),
                       (PREF, N_("Wishes from the settings that are not met (gaps, long days…). Only placed lessons are judged, so this can grow as you place more. Click to list them."))):
            self.status_btns[k].setToolTip(tr(tip))
        if hasattr(self, "doc"):
            self._retitle()
            self.refresh()

    def _act(self, text, fn, keys=None, icon=None, tip=None) -> QAction:
        """`text` / `tip` are N_("...") keys; translated here so a language switch only has to rebuild the menus."""
        a = QAction(tr(text), self)
        self._actions.append(a)
        if icon:
            a.setIcon(QIcon.fromTheme(icon[0], self.style().standardIcon(icon[1])))
        if keys is not None:
            a.setShortcut(keys)
        if tip:
            a.setStatusTip(tr(tip))
        a.triggered.connect(lambda *_: fn())
        return a

    def _build_actions(self):
        S = QStyle
        new = self._act(N_("&New…"), self.new, QKeySequence.New, ("document-new", S.SP_FileIcon), N_("Start an empty timetable"))
        opn = self._act(N_("&Open…"), self.open, QKeySequence.Open, ("document-open", S.SP_DialogOpenButton))
        save = self._act(N_("&Save"), self.save, QKeySequence.Save, ("document-save", S.SP_DialogSaveButton))
        save_as = self._act(N_("Save &As…"), self.save_as, QKeySequence.SaveAs)
        pdf = self._act(N_("&Export…"), self.export_pdf, "Ctrl+P", ("document-print", S.SP_FileDialogDetailedView),
                        N_("Timetables, master timetable and lists as PDF, HTML or Excel"))
        demo = self._act(N_("Open &example"), self.open_example, tip=N_("Load a small sample timetable"))
        quit_ = self._act(N_("&Quit"), self.close, QKeySequence.Quit)
        undo = self.undo.createUndoAction(self, tr("&Undo"))
        redo = self.undo.createRedoAction(self, tr("&Redo"))
        self._actions += [undo, redo]
        self._undo_act, self._redo_act = undo, redo
        lock = self.lock_act = self._act(N_("&Lock schedule"), self.toggle_read_only, "Ctrl+L", tip=N_("Lock the lessons on the grid so they cannot be moved by accident; data stays editable"))
        lock.setCheckable(True)
        lock.setChecked(self.read_only)
        undo.setShortcut(QKeySequence.Undo)
        redo.setShortcut(QKeySequence.Redo)
        undo.setIcon(QIcon.fromTheme("edit-undo", self.style().standardIcon(S.SP_ArrowBack)))
        redo.setIcon(QIcon.fromTheme("edit-redo", self.style().standardIcon(S.SP_ArrowForward)))
        edit = self._act(N_("&Edit selected…"), self.edit_selected, "F2")
        delete = self._act(N_("&Delete selected"), self.delete_selected)
        solve = self._act(N_("&Solve automatically…"), self.solve, "F5", ("system-run", S.SP_MediaPlay),
                          N_("Let the solver place the remaining lessons"))
        free = self._act(N_("Find &free time…"), self.find_free_time, "Ctrl+Shift+F", ("appointment-new", S.SP_FileDialogContentsView),
                         tip=N_("Where an extra session fits now: class, teacher and a room all free"))
        settings = self._act(N_("S&ettings…"), self.settings, "Ctrl+,")
        props = self._act(N_("Timetable &properties…"), self.properties)
        manage = self._act(N_("&Manage data…"), self.manage, "Ctrl+M", ("x-office-address-book", S.SP_FileDialogListView),
                           N_("Groups, classes, teachers, rooms and courses: search, add, edit, duplicate, delete"))

        mb = self.menuBar()
        f = mb.addMenu(tr("&File"))
        self.recent_menu = QMenu(tr("Open &Recent"), self)
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        for x in (new, opn, self.recent_menu, demo, None, save, save_as, pdf, None, quit_):
            f.addSeparator() if x is None else (f.addMenu(x) if isinstance(x, QMenu) else f.addAction(x))
        e = mb.addMenu(tr("&Edit"))
        e.addAction(lock)
        e.addSeparator()
        e.addActions([undo, redo])
        e.addSeparator()
        e.addActions([edit, delete, props])
        vm = mb.addMenu(tr("&View"))
        zin = self._act(N_("Zoom &in"), lambda: self.zoom_by(1), QKeySequence.ZoomIn)
        zout = self._act(N_("Zoom &out"), lambda: self.zoom_by(-1), QKeySequence.ZoomOut)
        zreset = self._act(N_("&Reset zoom"), lambda: self.set_zoom(1.0), "Ctrl+0")
        over = self.overview_act = self._act(N_("&Overview"), self.toggle_overview, "F7", ("view-grid", S.SP_FileDialogListView),
                                             N_("Every class, teacher or room of the week on one screen"))
        over.setCheckable(True)
        self._zoom_acts = [zin, zout, zreset]
        vm.addAction(over)
        vm.addSeparator()
        vm.addActions(self._zoom_acts)
        vm.addSeparator()
        vm.addAction(self.problems.toggleViewAction())
        dm = mb.addMenu(tr("&Data"))
        dm.addAction(manage)
        dm.addSeparator()
        for text, fn in ((N_("Add &group"), self.add_group), (N_("Add &class"), self.add_class),
                         (N_("Add c&ourse"), self.add_course), (N_("Add &teacher"), self.add_teacher),
                         (N_("Add &room"), self.add_room)):
            dm.addAction(self._act(text, fn))
        dm.setMinimumWidth(max(dm.fontMetrics().horizontalAdvance(a.text()) for a in dm.actions()) + 80)  # no icon/shortcut column here, so some styles size it too tight
        tm = mb.addMenu(tr("&Tools"))
        tm.addActions([solve, free, settings])
        lm = tm.addMenu(tr("&Language"))  # names stay in their own script so a lost user can always find theirs
        group = QActionGroup(lm)
        for code, name in LANGUAGES.items():
            a = lm.addAction(name)
            a.setCheckable(True)
            a.setChecked(code == self.language)
            a.triggered.connect(lambda _=False, code=code: self.set_language(code))
            group.addAction(a)
            self._actions.append(a)

        hm = mb.addMenu(tr("&Help"))
        hm.addAction(self._act(N_("&Keyboard shortcuts…"), self.show_shortcuts, "F1"))
        hm.addSeparator()
        hm.addAction(self._act(N_("&About OpenCTT"), self.about))
        hm.addAction(self._act(N_("About &Qt"), QApplication.aboutQt))

        tb = QToolBar(tr("Main"), self)
        self.toolbar = tb
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        for x in (new, opn, save, None, undo, redo, lock, None, over, manage, solve, free, pdf):
            tb.addSeparator() if x is None else tb.addAction(x)
        self.addToolBar(tb)
        self._sync_lock()
        self._sync_overview()

    # --- overview -----------------------------------------------------------------------------
    @property
    def in_overview(self) -> bool:
        return self.pages.currentWidget() is self.overview

    def toggle_overview(self):
        self.set_overview(self.overview_act.isChecked())

    def set_overview(self, on: bool):
        """Swap the single timetable for the overview (starting at the same class / teacher / room), or back."""
        if on == self.in_overview:
            return self._sync_overview()
        self.todo.setCurrentRow(-1)  # a lesson picked over there must not stay armed behind this page
        self.pages.setCurrentWidget(self.overview if on else self.split)
        self._sync_overview()
        if on:
            self.overview.reload(self.doc, self.read_only)
            self.overview.focus_on(self.view)

    def _sync_overview(self):
        self.overview_act.setChecked(self.in_overview)
        for a in self._zoom_acts:  # they scale the single timetable
            a.setEnabled(not self.in_overview)

    def focus_filter(self):
        box = self.overview.query if self.in_overview else self.filter
        box.setFocus()
        box.selectAll()

    # --- read-only lock -----------------------------------------------------------------------
    def toggle_read_only(self):
        self.read_only = self.lock_act.isChecked()
        self._sync_lock()
        self.statusBar().showMessage(tr("Schedule locked: lessons cannot be changed") if self.read_only else tr("Schedule unlocked"), 4000)

    def _sync_lock(self):
        """Make the widgets agree with `read_only` (also called after the actions are rebuilt for a language switch)."""
        ro = self.read_only
        self.lock_act.setChecked(ro)
        self.grid.setDragEnabled(not ro)
        self.grid.setStyleSheet(theme.LOCK_GRID if ro else "")
        self.lock_banner.setVisible(ro)
        self.lock_banner.setText(tr("🔒 Schedule locked — lessons cannot be moved. Press Ctrl+L to unlock."))
        self.lock_act.setText(tr("Locked") if ro else tr("&Lock schedule"))
        self.lock_act.setIcon(padlock(ro))
        if btn := self.toolbar.widgetForAction(self.lock_act):  # amber pill while locked, so it reads as "on" at a glance
            btn.setStyleSheet(theme.LOCK_BUTTON if ro else "")
        self.todo.setDragEnabled(not ro)
        if ro:
            self.grid.end_drag()  # a lesson armed for click-to-place cannot be placed any more
        self._undo_state()
        if hasattr(self, "doc"):
            self._retitle()
            if self.in_overview:
                self.overview.reload(self.doc, ro)

    def _undo_state(self, *_):
        i = self.undo.index()  # QUndoStack re-enables its actions on every change; the lock then narrows them
        self._undo_act.setEnabled(self.undo.canUndo() and self._undo_ok(self.undo.command(i - 1)))
        self._redo_act.setEnabled(self.undo.canRedo() and self._undo_ok(self.undo.command(i)))

    def _touches_schedule(self, mutate) -> bool:
        t = copy.deepcopy(self.doc)
        try:
            mutate(t)
        except ValueError:
            return False  # refused anyway: trial() reports why
        return t.placements != self.doc.placements

    def _undo_ok(self, cmd) -> bool:
        """Under the lock, undo / redo may only step over edits that leave the schedule alone."""
        return not self.read_only or (isinstance(cmd, StateEdit) and cmd.before["placements"] == cmd.after["placements"])

    def _blocked(self) -> bool:
        """True (with a hint in the status bar) when the lock forbids editing."""
        if self.read_only:
            self.statusBar().showMessage(tr("Schedule is locked: unlock (Ctrl+L) to change lessons"), 5000)
        return self.read_only

    # --- window state -------------------------------------------------------------------------
    def restore_geometry(self):
        g, s = self.prefs.value("geometry"), self.prefs.value("splitter")
        if g:
            self.restoreGeometry(g)
        else:
            self.resize(1200, 720)
        if s:
            self.split.restoreState(s)
        try:
            self.grid.set_zoom(min(max(float(self.prefs.value("zoom", 1.0)), Grid.ZOOMS[0]), Grid.ZOOMS[-1]))
        except (TypeError, ValueError):
            pass

    def closeEvent(self, e):
        if self.manager and self.manager.isVisible() and not self.manager.close():  # it asks about an unsaved form
            e.ignore()
            return
        if self.maybe_save():
            if self.recovery:
                self.recovery.close()  # saved or discarded on purpose: nothing to recover
            self.prefs.setValue("geometry", self.saveGeometry())
            self.prefs.setValue("splitter", self.split.saveState())
            e.accept()
        else:
            e.ignore()

    def _modified(self, *_):
        self.setWindowModified(not self.undo.isClean())

    # --- crash recovery -----------------------------------------------------------------------
    def _dirty(self, *_):
        """Every change to the undo stack: keep a copy of unsaved work (soon), drop it once nothing is unsaved."""
        if not self.recovery:
            return
        if self.undo.isClean():
            self._autosave.stop()
            self.recovery.clear()
        elif not self._autosave.isActive():  # throttle, not debounce: a long run of edits still gets saved
            self._autosave.start()

    def flush_recovery(self):
        """Write the unsaved state now (also called when the system is shutting down or we are told to terminate)."""
        self._autosave.stop()
        if self.recovery and not self.undo.isClean():
            self.recovery.write(self.doc, self.path)

    def offer_recovery(self, orphan: "recovery.Orphan") -> bool:
        """Ask whether to bring back the work a dead session left behind; True when it was loaded into this window."""
        name = os.path.basename(orphan.path) if orphan.path else tr("Untitled")
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(orphan.saved_at))
        box = QMessageBox(QMessageBox.Question, tr("Recover unsaved work"),
                          tr("OpenCTT did not close properly. Recover the unsaved changes to {name} from {when}?", name=name, when=when),
                          parent=self)
        note = tr("The undo history cannot be recovered.")
        if orphan.newer_on_disk():
            note += " " + tr("The file was changed on disk after this copy was made: saving will replace those changes.")
        box.setTextFormat(Qt.PlainText)  # it shows a file name
        box.setInformativeText(note)
        yes = box.addButton(tr("Recover"), QMessageBox.AcceptRole)
        no = box.addButton(tr("Discard"), QMessageBox.DestructiveRole)
        box.addButton(tr("Decide later"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is no:
            orphan.discard()
            return False
        if box.clickedButton() is not yes:
            return False
        try:
            doc = orphan.load()
        except (OSError, ValueError) as e:
            theme.error_box(self, tr("Cannot open file"), f"{orphan.doc_file}\n\n{e}")
            return False
        self.load(doc, orphan.path)
        self.undo.resetClean()  # unsaved by definition
        self._retitle()
        self.flush_recovery()  # our own copy first, only then is the old one expendable
        if self.recovery:  # without a copy of our own the old one is the only safety net: keep it
            orphan.discard()
        return True

    def _retitle(self):
        name = os.path.basename(self.path) if self.path else tr("Untitled")
        self.setWindowTitle(f"{name}[*]{tr(' (schedule locked)') if self.read_only else ''} — OpenCTT")
        self._modified()

    # --- documents / files --------------------------------------------------------------------
    def load(self, doc: Document, path: str | None = None):
        self.doc, self.path = doc, path
        self.undo.clear()
        self.undo.setClean()
        self.grid.set_dims(doc.days, doc.terms)
        self._build()
        if path:
            self.prefs.setValue("recent", push_recent(self.recent(), path))
        self.refresh()
        self._retitle()
        if self.manager and self.manager.isVisible():
            self.manager.reload(force=True)

    def recent(self) -> list[str]:
        v = self.prefs.value("recent") or []
        return [v] if isinstance(v, str) else list(v)

    def _fill_recent(self):
        self.recent_menu.clear()
        files = [p for p in self.recent() if os.path.exists(p)]
        for p in files:
            self.recent_menu.addAction(self._act(os.path.basename(p), lambda p=p: self.open(p), tip=p))
        self.recent_menu.setEnabled(bool(files))

    def maybe_save(self) -> bool:
        """True when it is OK to throw the current document away (saved, discarded, or unchanged)."""
        if self.undo.isClean():
            return True
        name = os.path.basename(self.path) if self.path else tr("Untitled")
        box = QMessageBox(QMessageBox.Warning, tr("Unsaved changes"), tr("Save changes to {name}?", name=name),
                          QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)  # it shows a file name
        box.setInformativeText(tr("Your changes will be lost if you don't save them."))
        r = box.exec()
        return self.save() if r == QMessageBox.Save else r == QMessageBox.Discard

    def new(self):
        if self.maybe_save() and (dlg := NewDocumentDialog(self)).exec():
            self.load(dlg.document)

    def open(self, path: str | None = None):
        if not self.maybe_save():
            return
        path = path or QFileDialog.getOpenFileName(self, tr("Open timetable"), os.path.dirname(self.path or ""), FILTER)[0]
        if not path:
            return
        try:
            doc = io.load(path)
        except (OSError, ValueError) as e:
            theme.error_box(self, tr("Cannot open file"),
                                 tr("{name} is not a valid timetable.", name=os.path.basename(path)) + f"\n\n{e}")
            return
        imported = io.is_octt(path)
        self.load(doc, None if imported else path)  # an OpenCTT file is converted: Save asks for a new .json, never overwrites the original
        if imported:
            self.undo.resetClean()
            self._retitle()
            self._dirty()
            self.statusBar().showMessage(tr("Imported {name}. Save it as a new file.", name=os.path.basename(path)), 8000)

    def open_example(self):
        from octt.demo import demo
        if self.maybe_save():
            self.load(demo())

    def save(self) -> bool:
        return self._write(self.path) if self.path else self.save_as()

    def save_as(self) -> bool:
        path = QFileDialog.getSaveFileName(self, tr("Save timetable"), self.path or "timetable.json", FILTER)[0]
        if not path:
            return False
        return self._write(path if path.endswith(".json") else path + ".json")

    def _write(self, path: str) -> bool:
        try:
            io.save(self.doc, path)
        except OSError as e:
            theme.error_box(self, tr("Cannot save"), f"{path}\n\n{e}")
            return False
        self.path = path
        self.prefs.setValue("recent", push_recent(self.recent(), path))
        self.undo.setClean()
        self._retitle()
        self.statusBar().showMessage(tr("Saved {path}", path=path), 4000)
        return True

    def export_pdf(self):
        dlg = ReportDialog(self, self.doc, self.view[1] if self.view and self.view[0] == "class" else None, self.prefs)
        if dlg.exec() and dlg.saved:
            self.statusBar().showMessage(tr("Saved {path}", path=dlg.saved), 6000)
            if dlg.open_after.isChecked():
                QDesktopServices.openUrl(QUrl.fromLocalFile(dlg.saved))

    # --- tree / lists -------------------------------------------------------------------------
    def _build(self):
        """(Re)create the tree and the teacher / room lists; keeps what was selected."""
        d, keep = self.doc, self.view
        for w in (self.tree, self.teachers, self.rooms):
            w.blockSignals(True)
        folded, first = self._folds()
        self.tree.clear()
        self.items, self.ep_items = {}, {}
        used = {e.epg_id for e in d.eps.values()}
        shown = [g for g in d.epgs.values() if g.id in used] or list(d.epgs.values())
        empty = [g for g in d.epgs.values() if used and g.id not in used]
        heads, tops = overview.heads([g.name for g in shown]), {}

        def head(name: str, key: str) -> QTreeWidgetItem:
            hi = QTreeWidgetItem(self.tree, [name])
            hi.setData(0, KIND, (HEAD, key))
            hi.setData(0, NAME, name)
            return hi

        def order(g):
            return views.sort_key(heads.get(g.name, g.name)), views.sort_key(g.name)

        for g in [*sorted(shown, key=order), *sorted(empty, key=order)]:
            if g in empty:  # out of the way, but still there to edit or to receive a class
                name = tr("Groups without classes ({n})", n=len(empty))
            else:
                name = heads[g.name] if heads[g.name] != g.name else None  # a faculty with several years
            if name and name not in tops:
                tops[name] = head(name, "" if g in empty else name)  # "" = the groups without classes, whatever their number
            parent = tops.get(name, self.tree)
            gi = QTreeWidgetItem(parent, [re.sub(r"^\s*[—–-]\s*", "", g.name[len(name):]) if name and g not in empty else g.name])
            gi.setToolTip(0, theme.plain(g.name))
            gi.setData(0, KIND, ("epg", g.id))
            gi.setData(0, NAME, g.name)
            for ep in sorted((x for x in d.eps.values() if x.epg_id == g.id), key=lambda x: views.sort_key(x.name)):
                ei = self.ep_items[ep.id] = QTreeWidgetItem(gi, [ep.name])
                ei.setData(0, KIND, ("ep", ep.id))
                for c in sorted((c for c in d.courses.values() if c.ep_id == ep.id), key=lambda c: views.sort_key(views.course_name(c))):
                    self.items[c.id] = ci = QTreeWidgetItem(ei)
                    ci.setIcon(0, swatch(views.color(c.id)))
                    ci.setData(0, KIND, ("course", c.id))
        if first:
            self._restore_folds(folded, True)
        for w, rows, kind in ((self.teachers, [(t.id, t.name) for t in sorted(d.teachers.values(), key=lambda t: views.sort_key(t.name))], "teacher"),
                              (self.rooms, [(r.id, f"{r.name} · {r.capacity} seats") for r in sorted(d.rooms.values(), key=lambda r: views.sort_key(r.name))], "room")):
            w.clear()
            for id_, text in rows:
                QListWidgetItem(text, w).setData(KIND, (kind, id_))
        # restore the selection of the view that was open, else pick something so the grid is never blank
        pick = {"class": (self.tree, self.ep_items), "teacher": (self.teachers, None), "room": (self.rooms, None)}
        if keep and keep[0] == "class" and keep[1] in self.ep_items:
            self.tree.setCurrentItem(self.ep_items[keep[1]])
        elif keep and keep[0] in ("teacher", "room"):
            lst = pick[keep[0]][0]
            for i in range(lst.count()):
                if lst.item(i).data(KIND)[1] == keep[1]:
                    lst.setCurrentRow(i)
        elif self.ep_items:
            self.tree.setCurrentItem(next(iter(self.ep_items.values())))
            self.tree.scrollToItem(self.tree.currentItem())
        if not first:  # last: selecting an item opens the branches above it
            self._restore_folds(folded, False)
        for w in (self.tree, self.teachers, self.rooms):
            w.blockSignals(False)

    def _tree_items(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            yield it
            stack += [it.child(i) for i in range(it.childCount())]

    def _folds(self) -> tuple[set, bool]:
        """(the branches folded now, whether this document is shown for the first time)."""
        first = self._tree_doc is not self.doc
        self._tree_doc = self.doc
        return {it.data(0, KIND) for it in self._tree_items() if it.childCount() and not it.isExpanded()}, first

    def _restore_folds(self, folded: set, first: bool):
        """An edit must not reopen what was folded. A big document starts folded: a hundred classes are not a list to scroll."""
        for it in self._tree_items():
            kind = it.data(0, KIND)
            if first:
                it.setExpanded(kind != (HEAD, "") and len(self.doc.eps) <= BIG)
            else:
                it.setExpanded(kind not in folded)

    def structure_changed(self):
        self.grid.set_dims(self.doc.days, self.doc.terms)
        self._build()
        self.placements_changed()

    def placements_changed(self):
        """After any edit, undo or redo: the view, and the tables of the data manager if it is open.
        (Called by the undo commands, never by a signal, so it cannot fire while the window is being torn down.)"""
        self.refresh()
        if self.manager and self.manager.isVisible():
            self.manager.reload()

    def _tab_changed(self, i: int):
        w = self.tabs.widget(i)
        if isinstance(w, QListWidget) and w.currentRow() < 0 and w.count():
            w.setCurrentRow(0)  # emits currentItemChanged -> refresh
        else:
            self.refresh()

    def _current_view(self) -> views.View | None:
        i = self.tabs.currentIndex()
        if i == 0:
            it = self.tree.currentItem()
            kind, id_ = it.data(0, KIND) if it else (None, None)
            if kind == "course":
                return "class", self.doc.courses[id_].ep_id
            return ("class", id_) if kind == "ep" else None
        it = (self.teachers, self.rooms)[i - 1].currentItem()
        return (("teacher", "room")[i - 1], it.data(KIND)[1]) if it else None

    def _current(self):
        if self.in_overview:  # F2 / Edit menu act on what is picked on screen, never on the hidden side panel
            g = self.overview.grid
            if g.lesson:
                return "course", g.lesson[0]
            return ({"class": "ep"}.get(g.kind, g.kind), g.row) if g.row is not None else None
        w = self.tabs.currentWidget()
        it = w.currentItem()
        if it:
            cur = it.data(0, KIND) if w is self.tree else it.data(KIND)
            return cur if cur[0] != HEAD else None  # a heading is nothing to edit

    # --- the view (grid, to-place list, header) -----------------------------------------------
    def refresh(self):
        d = self.doc
        self.view = v = self._current_view()
        for cid, item in self.items.items():
            left = d.unallocated(cid)
            item.setData(0, NAME, views.course_name(d.courses[cid]))
            item.setData(0, LEFT, max(left, 0))
            item.setText(0, tr("{name}  · {n} to place", name=iso(views.course_name(d.courses[cid])), n=left) if left > 0
                         else views.course_name(d.courses[cid]))
        for eid, item in self.ep_items.items():
            left = sum(max(d.unallocated(c.id), 0) for c in d.courses.values() if c.ep_id == eid)
            item.setData(0, NAME, d.eps[eid].name)
            item.setData(0, LEFT, left)
            item.setText(0, tr("{name}  · {n} to place", name=iso(d.eps[eid].name), n=left) if left else d.eps[eid].name)

        for lst, kind in ((self.teachers, "teacher"), (self.rooms, "room")):
            for i in range(lst.count()):
                it = lst.item(i)
                id_ = it.data(KIND)[1]
                if kind == "teacher":
                    left = sum(max(d.unallocated(c.id), 0) for c in d.courses.values() if c.teacher_id == id_)
                    it.setData(NAME, d.teachers[id_].name)
                    it.setData(LEFT, left)
                    it.setText(tr("{name}  · {n} to place", name=iso(d.teachers[id_].name), n=left) if left else d.teachers[id_].name)
                else:
                    it.setData(NAME, d.rooms[id_].name)
                    it.setText(tr("{name} · {n} seats", name=iso(d.rooms[id_].name), n=d.rooms[id_].capacity))

        cells: dict = {}
        if v:
            for p in views.lessons(d, v):
                t, det = views.cell(d, v, p)
                cells.setdefault((p.term, p.day), []).append(
                    Block(p.course_id, t, det, views.color(p.course_id), views.tooltip(d, p), p.locked))
        self.grid.fill(cells, views.blocked(d, v) if v else set())
        self.grid.setEnabled(v is not None)

        ids = views.todo(d, v) if v else []
        self.todo.fill([(c, views.todo_label(d, v, c), views.color(c)) for c in ids])
        self.todo.empty_text = (tr("Select a class, teacher or room") if not v else
                                tr("Nothing left to place") if not d.courses else
                                tr("Nothing left to place here ✓"))
        self.todo_title.setText(tr("To place ({n}) — click or drag onto the grid", n=len(ids)) if ids else tr("To place ({n})", n=0))

        self.title_lbl.setText(views.title(d, v) if v else tr("Nothing selected"))
        self.summary_lbl.setText(views.summary(d, v) if v else
                                 tr("Pick a class, teacher or room on the side panel to see its timetable."))
        hint = views.next_step(d)
        self.banner.setText(hint or "")
        self.hint_box.setVisible(bool(hint))
        self._hint_buttons()
        pens = score(d)
        problems = problem_rows(d, pens, self.problems.isVisible())
        placed, want = views.progress(d)
        conflicts = sum(r.kind == CONFLICT for r in problems)
        self._show_status(placed, want, conflicts, len(pens))
        self._apply_filter()
        if self.problems.isVisible():
            self.problems.set_rows(problems, (want - placed, conflicts, len(pens)))
        self._clear_hint()  # the refill above disarmed the grid
        if self.in_overview:
            self.overview.reload(d, self.read_only)

    def _hint_buttons(self):
        """The banner's buttons do what it says, instead of naming a menu to look for."""
        kind = views.next_kind(self.doc)
        todo = [] if kind is None else [(tr("Solve automatically…"), self.solve)] if kind == "solve" else [
            (tr(KINDS[kind].add) + "…", {"epg": self.add_group, "ep": self.add_class, "teacher": self.add_teacher,
                                          "room": self.add_room, "course": self.add_course}[kind]),
            (tr("Paste from a spreadsheet…"), lambda: self.paste_list("ep" if kind == "epg" else kind))]  # a class list brings its groups
        if kind == "epg":
            todo.append((tr("Open an example"), self.open_example))
        self._hint_fns = [fn for _, fn in todo]
        for i, b in enumerate(self.hint_btns):
            b.setVisible(i < len(todo))
            if i < len(todo):
                b.setText(todo[i][0])

    def paste_list(self, kind: str):
        self.manage(kind)
        self.manager.pages[kind].paste_list(QApplication.clipboard().text() if "\t" in QApplication.clipboard().text() else "")

    def _show_status(self, placed: int, want: int, conflicts: int, missed: int):
        place, conflict, pref = self.status_btns.values()
        place.setText(tr("No lessons yet") if not want else
                      tr("{n}/{m} placed ✓" if placed == want else "{n}/{m} placed", n=placed, m=want))
        conflict.setText(tr("{n} conflict(s)", n=conflicts))
        conflict.setStyleSheet(f"font-weight:bold; {theme.error_css()}" if conflicts else "")
        pref.setText(tr("{n} preference(s) missed", n=missed))
        conflict.setVisible(bool(want or conflicts))
        pref.setVisible(bool(want))  # nothing to judge on an empty timetable

    def toggle_problems(self, kind: str):
        """A status bar count was clicked: list just those; a second click on the same one closes the panel."""
        if self.problems.isVisible() and self.problems.kind == kind:
            self.problems.hide()
        else:
            self.problems.show_kind(kind)

    def _hint(self, text: str):
        """A status bar message about the lesson in hand: it has no timeout, _clear_hint takes it away."""
        self._hint_text = text
        self.statusBar().showMessage(text) if text else self.statusBar().clearMessage()

    def _clear_hint(self):
        if self._hint_text and self.statusBar().currentMessage() == self._hint_text:  # never wipe an error or "Saved"
            self.statusBar().clearMessage()
        self._hint_text = ""

    def changeEvent(self, e):
        if e.type() == QEvent.PaletteChange and hasattr(self, "doc"):  # the desktop switched between light and dark
            self.hint_box.setStyleSheet(theme.hint_css())
        super().changeEvent(e)

    def set_zoom(self, z: float):
        self.grid.set_zoom(z)
        self.prefs.setValue("zoom", z)
        self.statusBar().showMessage(tr("Zoom {n}%", n=round(z * 100)), 2000)

    def zoom_by(self, step: int):
        zs = Grid.ZOOMS
        i = min(range(len(zs)), key=lambda i: abs(zs[i] - self.grid.zoom))  # the nearest preset, then one step along
        self.set_zoom(zs[max(0, min(len(zs) - 1, i + step))])

    def _apply_filter(self):
        q, only = self.filter.text().strip().lower(), self.only_left.isChecked()
        for i in range(self.tree.topLevelItemCount()):
            filter_item(self.tree.topLevelItem(i), q, only)
        for lst in (self.teachers, self.rooms):
            for i in range(lst.count()):
                it = lst.item(i)
                left = it.data(LEFT)  # rooms have none: "only with lessons to place" does not apply to them
                it.setHidden(q not in it.data(NAME).lower() or (only and left is not None and left <= 0))

    def _arm(self, cur, _prev=None):
        """A lesson picked in the to-place list: light up where it fits; a click on a green cell places it."""
        if self.read_only or not cur or not self.view:
            self.grid.end_drag()
            return self._clear_hint()
        cid = cur.data(Qt.UserRole)
        title, detail = views.preview(self.doc, self.view, cid)
        self.grid.arm(Block(cid, title, detail, views.color(cid)), bad_slots(self.doc, cid, None, self._room()),
                      overview.options(self.doc, cid, None, self._room()))
        self._hint(tr("Click a green cell to place {label}, or press 1, 2 or 3 for the best places · Esc to cancel", label=cur.text()))

    def _room(self) -> int | None:
        return self.view[1] if self.view and self.view[0] == "room" and not self.in_overview else None

    def _tint(self, cid, src):
        """A drag started: tell the grid which cells accept the lesson (green) and which refuse it (red)."""
        title, detail = views.preview(self.doc, self.view, cid)
        self.grid.show_drag(Block(cid, title, detail, views.color(cid)), src, bad_slots(self.doc, cid, src, self._room()),
                            overview.options(self.doc, cid, src, self._room()))
        self.todo.set_target(src is not None)  # a placed lesson can be dropped on the list to take it off

    # --- data dialogs -------------------------------------------------------------------------
    def try_apply(self, text, mutate) -> list[str]:
        """Validate `mutate`, then apply it as one undoable step. Returns what blocked it (empty = applied)."""
        if self.read_only and self._touches_schedule(mutate):
            return [tr("Schedule is locked: this would change lessons. Unlock (Ctrl+L) first")]
        problems = ops.trial(self.doc, mutate)
        if not problems:
            before = snapshot(self.doc)
            mutate(self.doc)
            self.undo.push(StateEdit(self.doc, before, snapshot(self.doc), text, self.structure_changed))
        return problems

    def apply(self, text, mutate) -> bool:
        problems = self.try_apply(text, mutate)
        if problems:
            self.statusBar().showMessage("; ".join(problems[:3]), 6000)
        return not problems

    def edit(self, kind: str, id_: int | None = None, over=None, **defaults) -> bool:
        """Add (id_=None) or edit one group / class / teacher / room / course in a dialog, as one undo step.
        over: the dialog it opens on top of (default: this window)."""
        k = KINDS[kind]
        entity = getattr(self.doc, k.table)[id_] if id_ is not None else None
        dlg = EditDialog(over or self, k.editor(self.doc, entity, **defaults))
        return bool(dlg.exec()) and self.apply(tr(k.add if id_ is None else k.edit), lambda d: k.editor.save(d, dlg.entity))

    def delete(self, kind: str, *ids: int) -> list[str]:
        """Delete entities as one undo step; all or none. Returns why it was refused (empty = deleted, or the user said no)."""
        if len(ids) > 1:
            question = tr("Delete these {n} items?", n=len(ids))
        elif kind == "course" and any(p.course_id == ids[0] for p in self.doc.placements):
            question = tr("This course has placed lessons. Delete anyway?")
        else:
            question = None
        k = KINDS[kind]
        if self.read_only and self._touches_schedule(lambda d: [k.remove(d, i) for i in ids]):
            return [tr("Schedule is locked: this would change lessons. Unlock (Ctrl+L) first")]  # before asking, not after
        if question and QMessageBox.question(self, tr("Delete"), question) != QMessageBox.Yes:
            return []
        k = KINDS[kind]
        text = tr(k.delete) if len(ids) == 1 else f"{tr(k.delete)} ({len(ids)})"
        return self.try_apply(text, lambda d: [k.remove(d, i) for i in ids])

    def find_free_time(self):
        if self._blocked():
            return
        if not self.doc.eps or not self.doc.teachers:
            return self.statusBar().showMessage(tr("A course needs a class and a teacher first"), 6000)
        kind, id_ = self.view or (None, None)
        dlg = FreeTimeDialog(self, ep_id=id_ if kind == "class" else None, teacher_id=id_ if kind == "teacher" else None)
        if dlg.exec():
            self.show_view(("class", self.doc.courses[dlg.booked].ep_id))  # the new, locked lessons in place

    def manage(self, kind: str | None = None, id_: int | None = None):
        if self.manager is None:
            self.manager = ManageDialog(self)
        elif not self.manager.isVisible():
            self.manager.reload(force=True)  # closing it checked for unsaved forms, so nothing is lost
        if kind:
            self.manager.show_kind(kind, id_)
        self.manager.show()
        self.manager.raise_()
        self.manager.activateWindow()

    def show_view(self, view: views.View):
        """Bring up the timetable of one class / teacher / room."""
        kind, id_ = view
        self.set_overview(False)
        if self.filter.text() or self.only_left.isChecked():  # the filter must not hide where we are going
            self.filter.clear()
            self.only_left.setChecked(False)
        if kind == "class":
            self.tabs.setCurrentIndex(0)
            it = self.ep_items[id_]
            self.tree.setCurrentItem(it)
            self.tree.scrollToItem(it)  # opens the branches above it
        else:
            lst = self.teachers if kind == "teacher" else self.rooms
            self.tabs.setCurrentWidget(lst)
            lst.setCurrentRow(next(i for i in range(lst.count()) if lst.item(i).data(KIND)[1] == id_))
        self.raise_()
        self.activateWindow()

    def _group_id(self) -> int | None:
        """The group selected in the tree (or the one holding the selected class / course)."""
        sel = self.tree.currentItem()
        while sel and sel.data(0, KIND)[0] != "epg":
            sel = sel.parent()
        return sel.data(0, KIND)[1] if sel else None

    def add_group(self):
        if self.edit("epg"):  # show it: a group without classes sits under a heading that may be folded
            it = next(it for it in self._tree_items() if it.data(0, KIND) == ("epg", max(self.doc.epgs)))
            self.tabs.setCurrentIndex(0)
            self.tree.setCurrentItem(it)
            self.tree.scrollToItem(it)

    def add_class(self):
        if not self.doc.epgs:
            self.statusBar().showMessage(tr("Add a group first"), 4000)
        else:
            self.edit("ep", epg_id=self._group_id())

    def add_course(self):
        if not self.doc.eps or not self.doc.teachers:
            self.statusBar().showMessage(tr("A course needs a class and a teacher first"), 4000)
        else:
            self.edit("course", ep_id=self.view[1] if self.view and self.view[0] == "class" else None)

    def add_teacher(self):
        self.edit("teacher")

    def add_room(self):
        self.edit("room")

    def edit_course(self, cid: int):
        self.edit("course", cid)

    def edit_selected(self):
        if cur := self._current():
            self.edit(*cur)

    def delete_selected(self):
        if (cur := self._current()) and (problems := self.delete(*cur)):
            self.statusBar().showMessage("; ".join(problems[:3]), 6000)

    def _menu(self, pos):
        w = self.tabs.currentWidget()
        m = QMenu(self)
        kind = (self._current() or (None,))[0]
        add = {0: [(N_("Add group…"), self.add_group), (N_("Add class…"), self.add_class), (N_("Add course…"), self.add_course)],
               1: [(N_("Add teacher…"), self.add_teacher)], 2: [(N_("Add room…"), self.add_room)]}[self.tabs.currentIndex()]
        for text, fn in add:
            m.addAction(self._act(text, fn))
        if kind:
            id_ = self._current()[1]
            m.addSeparator()
            m.addAction(self._act(N_("Edit…"), self.edit_selected))
            m.addAction(self._act(N_("Delete"), self.delete_selected))
            m.addAction(self._act(N_("Open in data manager"), lambda: self.manage(kind, id_)))
        if w is self.tree:
            m.addSeparator()
            m.addAction(self._act(N_("Collapse all"), self.tree.collapseAll))
            m.addAction(self._act(N_("Expand all"), self.tree.expandAll))
            m.addAction(self._act(N_("Collapse others"), self.collapse_others))
        m.exec(w.viewport().mapToGlobal(pos))

    def collapse_others(self):
        """Collapse every branch of the tree except the one holding the current item."""
        keep, it = set(), self.tree.currentItem()
        while it:
            keep.add(id(it))
            it = it.parent()
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            n = stack.pop()
            n.setExpanded(id(n) in keep)
            stack.extend(n.child(i) for i in range(n.childCount()))

    # --- tools --------------------------------------------------------------------------------
    def settings_dialog(self):
        return SettingsDialog(self, self.doc)

    def settings(self):
        dlg = self.settings_dialog()
        if dlg.exec() and dlg.values() != (self.doc.params, self.doc.weights):
            before = snapshot(self.doc)
            self.doc.params, self.doc.weights = dlg.values()
            self.undo.push(StateEdit(self.doc, before, snapshot(self.doc), tr("Change settings"), self.refresh))

    def properties_dialog(self):
        return PropertiesDialog(self.doc, self)

    def properties(self):
        dlg = self.properties_dialog()
        if not dlg.exec():
            return
        n = len(self.doc.placements)
        if self.apply(tr("Timetable properties"), lambda d: ops.set_schedule(
                d, dlg.institution.text().strip(), dlg.year.text().strip(), dlg.days(), dlg.terms())):
            if len(self.doc.placements) < n:
                self.statusBar().showMessage(tr("{n} lesson(s) unplaced", n=n - len(self.doc.placements)), 6000)

    def solve(self):
        if self._blocked():
            return
        dlg = SolveDialog(self, self.doc)
        if dlg.exec() and dlg.result:
            res = dlg.result
            remove = list(res.removes)
            self.undo.push(PlacementEdit(self.doc, remove, res.placements, tr("Automatic timetable"), self.placements_changed))
            if n := sum(x.n for x in res.left):  # the list says why, and a click opens the class
                self.problems.show_kind(PLACE)
                self.statusBar().showMessage(tr("{n} lesson(s) could not be placed. The list says why.", n=n), 10000)

    def shortcuts(self) -> list[tuple[str, str]]:
        """(what, keys): every menu action that has a shortcut, then the keys the widgets answer to."""
        rows = [(a.text().replace("&", "").replace("…", ""), a.shortcut().toString(QKeySequence.NativeText))
                for a in self._actions if not a.shortcut().isEmpty()]
        return rows + [(tr("Filter the side panel"), QKeySequence(QKeySequence.Find).toString(QKeySequence.NativeText)),
                       (tr("Place the picked lesson on the selected green cell"), "Enter"),
                       (tr("Put the picked lesson in the best, second or third place"), "1 / 2 / 3"),
                       (tr("Cancel picking a lesson"), "Esc"),
                       (tr("Take the selected lesson off the grid"), "Del"),
                       (tr("Edit the course of a lesson"), tr("Double-click")),
                       (tr("Select a row of the overview"), tr("Ctrl+click"))]

    def show_shortcuts(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Keyboard shortcuts"))
        rows = self.shortcuts()
        tbl = QTableWidget(len(rows), 2, dlg)
        tbl.setHorizontalHeaderLabels([tr("Action"), tr("Keys")])
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.setSelectionMode(QTableWidget.NoSelection)
        tbl.verticalHeader().hide()
        tbl.horizontalHeader().setStretchLastSection(True)
        for r, (what, keys) in enumerate(rows):
            tbl.setItem(r, 0, QTableWidgetItem(what))
            tbl.setItem(r, 1, QTableWidgetItem(keys))
        tbl.resizeColumnToContents(0)
        QVBoxLayout(dlg).addWidget(tbl)
        dlg.resize(520, 440)
        dlg.exec()

    def about(self):
        QMessageBox.about(self, tr("About OpenCTT"), tr(
            "<h3>OpenCTT</h3><p>A course timetabler for schools and universities: place lessons by hand with live "
            "constraint checks, or let the solver fill the grid.</p><p>Based on OpenCTT by Ivan Ćurak. "
            "Free software, GNU GPL v2 or later.</p>"))

    # --- placing lessons ----------------------------------------------------------------------
    def place(self, cid, src, term, day, room=None):
        if self._blocked():
            return
        remove, add, errors = plan_place(self.doc, cid, term, day, src, self._room() if room is None else room)
        if errors:
            self.statusBar().showMessage("; ".join(errors), 5000)
        elif add:
            by_click = src is None and self.grid.armed
            text = tr("Move {course}" if src else "Place {course}", course=views.course_name(self.doc.courses[cid]))
            self.undo.push(PlacementEdit(self.doc, remove, add, text, self.placements_changed))
            if by_click:  # placed by click: stay armed for the course's next lesson
                self.todo.pick(cid)

    def unplace(self, cid, src):
        if self._blocked():
            return
        remove = plan_unplace(self.doc, cid, *src)
        if any(p.locked for p in remove):
            self.statusBar().showMessage(tr("locked: unlock it first"), 5000)
        elif remove:
            self.undo.push(PlacementEdit(self.doc, remove, [],
                                         tr("Remove {course}", course=views.course_name(self.doc.courses[cid])), self.placements_changed))

    def lock(self, cid, term, day, locked):
        if self._blocked():
            return
        before = snapshot(self.doc)
        set_locked(self.doc, cid, term, day, locked)
        name = views.course_name(self.doc.courses[cid])
        self.undo.push(StateEdit(self.doc, before, snapshot(self.doc),
                                 tr("Lock {course}" if locked else "Unlock {course}", course=name), self.refresh))

    def cell_actions(self, row: int, col: int, cid: int | None) -> list[tuple[str, bool, object]]:
        """What the right-click menu of a grid cell offers: (text, enabled, callback)."""
        if cid is not None:
            locked = any(p.locked for p in plan_unplace(self.doc, cid, row, col))
            return [(tr("Unlock lesson") if locked else tr("Lock lesson"), True, lambda: self.lock(cid, row, col, not locked)),
                    (tr("Remove from timetable"), True, lambda: self.unplace(cid, (row, col))),
                    (tr("Edit course…"), True, lambda: self.edit_course(cid))]
        out, seen = [], set()
        for c in views.todo(self.doc, self.view) if self.view else []:
            if c in seen:
                continue
            seen.add(c)
            errs = plan_place(self.doc, c, row, col, None, self._room())[2]
            label = views.todo_label(self.doc, self.view, c)
            out.append((tr("Place {label}", label=label) if not errs else tr("{label} — {reason}", label=label, reason=errs[0]), not errs,
                        lambda c=c: self.place(c, None, row, col)))
        return out or [(tr("Nothing to place"), False, lambda: None)]

    def _cell_menu(self, row, col, cid, gpos):
        m = QMenu(self)
        for text, enabled, fn in self.cell_actions(row, col, cid):
            a = m.addAction(text)
            a.setEnabled(enabled and not self.read_only)
            a.triggered.connect(lambda *_, fn=fn: fn())
        m.exec(gpos)
