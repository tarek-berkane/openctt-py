# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Find free time for an extra session: describe it with the course form, see every slot where it fits now
(best first) on a week, pick one or more and add it as a course with those lessons placed and locked."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from octt import freetime
from octt.i18n import t as tr
from octt.ui.dialogs import KINDS, CourseEditor
from octt.ui import theme
from octt.ui.overview import colors
from octt.ui.theme import plain


class FreeTimeDialog(QDialog):
    def __init__(self, win, ep_id: int | None = None, teacher_id: int | None = None):
        super().__init__(win)
        self.win, self.found, self.booked = win, [], None
        self.setWindowTitle(tr("Find free time"))
        e = self.editor = CourseEditor(win.doc, None, ep_id=ep_id)
        e.name.setText(tr("Extra session"))
        e.teacher.setCurrentIndex(max(e.teacher.findData(teacher_id), 0))
        for w in (e.lessons, e.ht, e.blocks):  # one lesson per picked slot; a one-off is held with nothing
            e.form.setRowVisible(w, False)
        self.timer = QTimer(self, singleShot=True, interval=250, timeout=self.search)  # search once typing stops
        e.changed(lambda *_: self.timer.start())

        t = self.week = QTableWidget(len(win.doc.terms), len(win.doc.days))
        t.setHorizontalHeaderLabels(win.doc.days)
        t.setVerticalHeaderLabels([f"{i + 1}\n{x}" for i, x in enumerate(win.doc.terms)])
        t.setSelectionMode(QAbstractItemView.MultiSelection)  # a click picks a period, another click drops it
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        t.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        t.verticalHeader().setMinimumSectionSize(40)
        t.verticalHeader().setDefaultAlignment(Qt.AlignCenter)
        t.itemSelectionChanged.connect(self._update)
        self.summary = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.together = QLabel(wordWrap=True, textFormat=Qt.PlainText)  # the selection's real effect: lessons together are not the sum of each
        self.err = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        theme.mark(self.err)
        self.box = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.add_btn = self.box.addButton("", QDialogButtonBox.AcceptRole)
        self.box.accepted.connect(self.accept)
        self.box.rejected.connect(self.reject)

        right = QVBoxLayout()
        right.addWidget(self.summary)
        right.addWidget(t, 1)
        right.addWidget(self.together)
        left = QVBoxLayout()
        left.addWidget(e)
        left.addStretch(1)  # the form keeps its natural height
        cols = QHBoxLayout()
        cols.addLayout(left)
        cols.addLayout(right, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(cols, 1)
        lay.addWidget(self.err)
        lay.addWidget(self.box)
        self.resize(1100, 600)
        self.search()

    def search(self):
        self.timer.stop()  # this search is the fresh one
        c, doc = self.editor.result(), self.win.doc
        self.found = freetime.find(doc, c) if c.ep_id is not None and c.teacher_id is not None else []
        why = freetime.why_not(doc, c) if c.ep_id is not None and c.teacher_id is not None else {}
        col, t = colors(), self.week
        t.blockSignals(True)
        t.clearSelection()
        for (term, day), text in why.items():
            it = QTableWidgetItem()
            it.setFlags(Qt.NoItemFlags)
            it.setBackground(QBrush(col["off"], Qt.BDiagPattern))
            it.setToolTip(plain(text))
            t.setItem(term, day, it)
        for i, f in enumerate(self.found):
            best = i < 3 and f.penalty <= max(0, self.found[0].penalty)
            it = QTableWidgetItem((f"{i + 1} · " if best else "") + doc.rooms[f.rooms[0]].name)
            it.setTextAlignment(Qt.AlignCenter)
            if best or f.penalty <= 0:
                it.setBackground(col["best" if best else "ok"])
                it.setForeground(col["ink" if best else "ok_ink"])
            names = [doc.rooms[r].name for r in f.rooms]
            it.setToolTip(plain((tr("Meets the preferences") if f.penalty <= 0 else tr("Misses more preferences")) + "\n" +
                                tr("Free rooms") + ": " + ", ".join(names[:8]) + (" …" if len(names) > 8 else "")))
            it.setData(Qt.UserRole, i)
            t.setItem(f.term, f.day, it)
        t.blockSignals(False)
        self.summary.setText(
            tr("Click the periods you want: 1, 2 and 3 are the best, green ones meet the preferences. Each free period shows the room that will be booked.")
            if self.found else
            tr("No slot has the class, the teacher and a fitting room free at once. Try another teacher, "
               "fewer students, a sub-group or other rooms."))
        self.err.clear()
        self._update()

    def picked(self) -> list:
        return [self.found[i] for i in sorted(it.data(Qt.UserRole) for it in self.week.selectedItems())]

    def _update(self):
        picks = self.picked()
        n = len(picks)
        if n:
            change = freetime.effect(self.win.doc, self.editor.result(), freetime.rooms(picks))
            self.together.setText(tr("{n} lesson(s) picked.", n=n) + " " + (tr("Meets the preferences") if change <= 0 else tr("Misses more preferences")))
        else:
            self.together.clear()
        self.add_btn.setText(tr("Add {n} lesson(s)", n=n) if n else tr("Add"))
        self.add_btn.setEnabled(n > 0)

    def accept(self):
        if self.timer.isActive():  # the form changed after the last search: the picks may no longer fit
            return self.search()
        c, slots = self.editor.result(), freetime.rooms(self.picked())
        made = []
        problems = self.win.try_apply(tr(KINDS["course"].add), lambda d: made.append(freetime.book(d, c, slots)))
        if problems:
            return self.err.setText("\n".join(problems[:4]))
        self.booked = made[-1]
        super().accept()
