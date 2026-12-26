# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Problems panel: what is still wrong with the whole timetable, worst first; click a row to open that timetable.
The status bar shows the same three counts (lessons to place, conflicts, preferences missed) and opens the panel on one."""
from dataclasses import dataclass

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDockWidget, QHeaderView, QLabel, QTabBar, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from octt import diagnose, ops, views
from octt.i18n import N_, is_rtl, t as tr
from octt.model import Document
from octt.rules.place import placement_conflicts
from octt.rules.soft import Penalty, label

ALL, PLACE, CONFLICT, PREF = KINDS = ("all", "place", "conflict", "pref")  # the panel's tabs, in order
RULE = "rule"  # a heading that stands for all the preferences missed under one rule


@dataclass
class Row:
    issue: str
    who: str
    cost: str
    detail: str
    view: tuple | None
    kind: str = PREF
    key: str = ""  # the soft rule, for preferences


def rows(doc: Document, pens: list[Penalty], why: bool = False) -> list[Row]:
    """why: also say what keeps the missing lessons off the grid (costs a little time on big schools).
    Broken hard rules, then lessons not placed yet (most missing first), then missed preferences (dearest first)."""
    out = [Row(tr("Invalid data"), "", "–", msg, None, CONFLICT) for msg in ops.data_problems(doc)]
    if not out:  # the hard rules can only be checked on sound data
        broken: dict[tuple, list[str]] = {}  # one row per lesson, however many rules it breaks: the count means lessons
        for p, why in placement_conflicts(doc):
            broken.setdefault((p.course_id, p.term, p.day), []).append(why)
        for (cid, term, day), why in broken.items():
            c = doc.courses[cid]
            out.append(Row(tr("Conflict"), f"{views.course_name(c)} · {doc.eps[c.ep_id].name}", "–",
                           f"{doc.days[day]} {doc.terms[term]} — {' · '.join(dict.fromkeys(why))}", ("class", c.ep_id), CONFLICT))
    reasons = diagnose.Reasons(doc) if why and all(r.issue != tr("Invalid data") for r in out) else None
    left = sorted(((doc.unallocated(c.id), c) for c in doc.courses.values()), key=lambda x: -x[0])
    for n, c in left:
        if n > 0:
            text = tr("{n} lesson(s) to place", n=n)
            if reasons and (x := reasons.why(c.id)).why:
                text += " — " + (tr("only {n} free period(s)", n=x.free) + ": " if x.free else "") + x.why
            out.append(Row(tr("Not placed"), f"{views.course_name(c)} · {doc.eps[c.ep_id].name}", "–", text, ("class", c.ep_id), PLACE))
    for p in sorted(pens, key=lambda p: -p.amount):
        out.append(Row(label(p.key), p.subject, f"{p.amount:g}", p.why, p.view, PREF, p.key))
    return out


class ProblemsPanel(QDockWidget):
    jump = Signal(object)  # ("class" | "teacher" | "room", id)

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("problems")
        self.rows: list[Row] = []
        self.shown: list[Row] = []  # the rows of the current tab
        self.open: set[str] = set()  # rules whose cases are listed
        self.counts = (0, 0, 0)
        self.bar = QTabBar(drawBase=False, expanding=False)
        for _ in KINDS:
            self.bar.addTab("")
        t = self.table = QTableWidget(0, 4)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.verticalHeader().hide()
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        # the view change redraws this very table: let the click finish first
        t.cellClicked.connect(lambda r, _c: QTimer.singleShot(0, lambda: self._go(r)))
        t.cellActivated.connect(lambda r, _c: self._go(r))
        self.empty = QLabel(margin=12)
        self.empty.setForegroundRole(self.empty.palette().ColorRole.PlaceholderText)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.bar)
        lay.addWidget(self.empty)
        lay.addWidget(t, 1)
        self.setWidget(box)
        self.bar.currentChanged.connect(lambda _i: self._fill())
        self.retranslate()

    @property
    def kind(self) -> str:
        return KINDS[self.bar.currentIndex()]

    def show_kind(self, kind: str):
        self.bar.setCurrentIndex(KINDS.index(kind))
        self.show()

    def retranslate(self):
        self.setWindowTitle(tr("Problems"))
        for i, text in enumerate((tr("All"), *(f"{tr(k)} ({n})" for k, n in zip(
                (N_("Not placed"), N_("Conflicts"), N_("Preferences missed")), self.counts)))):
            self.bar.setTabText(i, text)
        self.table.setHorizontalHeaderLabels([tr(h) for h in (N_("Issue"), N_("Who"), N_("Penalty"), N_("Detail"))])
        self.table.setToolTip(tr("Click a row to open that timetable"))
        self.empty.setText(tr("Nothing here ✓"))

    def set_rows(self, new: list[Row], counts: tuple[int, int, int]):
        """counts: lessons to place, conflicts, preferences missed (a "not placed" row can stand for several lessons)."""
        if new == self.rows and counts == self.counts:  # nothing changed: keep the selection and scroll position
            return
        self.rows, self.counts = new, counts
        self.retranslate()
        self._fill()

    def _fill(self):
        self.shown = self._folded([r for r in self.rows if self.kind in (ALL, r.kind)])
        t = self.table
        t.setRowCount(len(self.shown))
        for r, row in enumerate(self.shown):
            for c, text in enumerate((row.issue, row.who, row.cost, row.detail)):
                t.setItem(r, c, QTableWidgetItem(text))
        t.setColumnHidden(2, self.kind in (PLACE, CONFLICT))  # only a preference has a price
        t.setVisible(bool(self.shown))
        self.empty.setVisible(not self.shown)

    def _folded(self, rows: list[Row]) -> list[Row]:
        """The preferences missed under one rule become one line (dearest rule first), to unfold with a click:
        a rule that is missed fifty times must not hide the others."""
        rules: dict[str, list[Row]] = {}
        for r in rows:
            if r.kind == PREF:
                rules.setdefault(r.key, []).append(r)
        out = [r for r in rows if r.kind != PREF]
        for key, rs in sorted(rules.items(), key=lambda kv: -sum(float(r.cost) for r in kv[1])):
            if len(rs) == 1:
                out += rs
                continue
            arrow = "▾" if key in self.open else "◂" if is_rtl() else "▸"
            out.append(Row(f"{arrow} {rs[0].issue}", tr("{n} case(s)", n=len(rs)), f"{sum(float(r.cost) for r in rs):g}",
                           tr("Click to hide them") if key in self.open else tr("Click to list them"), None, RULE, key))
            out += rs if key in self.open else []
        return out

    def _go(self, r: int):
        if 0 <= r < len(self.shown) and self.shown[r].kind == RULE:
            self.open ^= {self.shown[r].key}
            self._fill()
            return self.table.setCurrentCell(r, 0)
        if 0 <= r < len(self.shown) and self.shown[r].view:
            self.jump.emit(self.shown[r].view)
