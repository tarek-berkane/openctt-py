# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Overview window page: all classes / teachers / rooms as rows, the whole week (or one day) as columns.
Plain lessons are grey on purpose: colour is kept for what needs attention (conflict, gap, best place, same teacher)."""
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QButtonGroup, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSizePolicy, QSplitter, QToolTip, QVBoxLayout, QWidget)

from octt import overview, views
from octt.i18n import N_, is_rtl, iso, t as tr
from octt.rules.place import plan_unplace
from octt.ui import theme
from octt.ui.theme import plain

FILTERS = {"all": N_("All"), "todo": N_("To place"), "clash": N_("Conflicts"), "gap": N_("Gaps")}

CHECKED = "QPushButton:checked { background: palette(highlight); color: palette(highlighted-text); font-weight: bold; }"


def colors() -> dict[str, QColor]:
    dark = theme.is_dark()
    names = (dict(lesson="#8b959e", same="#6fc0f5", clash="#ff9c9c", gap="#eab54e", off="#747474", best="#45b978", ok="#2f6a49",
                  ok_ink="#e9f7ef", poor="#6fae8a", low="#eab54e", warn="#f3cd85") if dark else
             dict(lesson="#aab4bd", same="#62b3ea", clash="#f28b8b", gap="#a86a00", off="#a8a8a8", best="#3fb274", ok="#b4e3c8",
                  ok_ink="#10301e", poor="#2f7d4f", low="#f3c15f", warn="#8a5300"))
    return {k: QColor(v) for k, v in names.items()} | {"ink": QColor("#141414")}


@dataclass
class Item:
    """One thing drawn in a line: `n` columns from column `col`, in lane `lane` of `lanes` (a shared cell is split)."""
    kind: str  # lesson | same | clash | gap | off | best | ok | poor | no
    col: int
    n: int = 1
    lane: int = 0
    lanes: int = 1
    text: str = ""
    tip: str = ""
    lesson: tuple | None = None  # (course id, term, day)
    slot: tuple | None = None  # (term, day) where a click places the picked course


def draw(p: QPainter, r: QRectF, kind: str, text: str, c: dict, ink: QColor):
    """One item (also used for the legend, so the two can never disagree)."""
    fill = {"lesson": c["lesson"], "same": c["same"], "clash": c["clash"], "best": c["best"], "ok": c["ok"]}.get(kind)
    p.setPen(Qt.NoPen)
    p.setBrush(fill or Qt.NoBrush)
    if kind == "off":
        p.fillRect(r, QBrush(c["off"], Qt.BDiagPattern))
    elif kind in ("gap", "poor"):
        p.setPen(QPen(c[kind], 1.4 if kind == "gap" else 1, Qt.SolidLine if kind == "gap" else Qt.DashLine))
        p.drawRoundedRect(r.adjusted(0.7, 0.7, -0.7, -0.7), 2, 2)
    elif fill:
        p.drawRoundedRect(r, 2, 2)
    if not text:
        return
    p.setPen(ink if kind in ("no", "poor") else c["ok_ink"] if kind == "ok" else c["ink"])
    fm = p.fontMetrics()
    if kind in ("best", "no"):
        p.drawText(r, Qt.AlignCenter, text)
    elif r.height() >= fm.ascent() and r.width() > 24:  # a lane too thin for text: the tooltip has it
        box = r.adjusted(5, 0, -4, 0)
        p.drawText(box, Qt.AlignLeading | Qt.AlignVCenter, fm.elidedText(text, Qt.ElideRight, int(box.width())))


def draw_tick(p: QPainter, r: QRectF, pal: QPalette, part: bool = False):
    """The badge of a ticked row; a dash when only part of a heading's rows are. Drawn, not typed: a ✓ is thin in many fonts."""
    p.setPen(Qt.NoPen)
    p.setBrush(pal.color(QPalette.Highlight))
    p.drawRoundedRect(r, 3, 3)
    p.setPen(QPen(pal.color(QPalette.HighlightedText), max(r.width() / 7, 1.8), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    at = ((0.27, 0.5), (0.73, 0.5)) if part else ((0.24, 0.53), (0.43, 0.72), (0.77, 0.31))
    p.drawPolyline([QPointF(r.x() + x * r.width(), r.y() + y * r.height()) for x, y in at])


class OverviewGrid(QAbstractScrollArea):
    changed = Signal()  # what is picked changed: the side panel follows
    place = Signal(int, int, int)  # course id, term, day
    open_view = Signal(object)  # ("class" | "teacher" | "room", id)
    day_picked = Signal()
    move = Signal(int, object, int, int, object)  # course id, (term, day) it leaves, term, day, room or None (= any)
    say = Signal(str)  # a short message for the status bar
    remove = Signal(int, object)  # course id, (term, day): take the picked lesson off

    def __init__(self):
        super().__init__()
        self.doc, self.read_only, self.table = None, False, overview.Table([], {}, set())
        self.kind, self.filter, self.query, self.day = "class", "all", "", None
        self.open: dict[str, set[str]] = {k: set() for k in views_kinds()}  # headings unfolded, per kind
        self.chosen: dict[str, set[int]] = {k: set() for k in views_kinds()}  # ids ticked with Ctrl+click, per kind
        self.only: dict[str, bool] = {k: False for k in views_kinds()}  # show nothing but the ticked rows
        self.shown = self.total = 0  # rows the filters let through (folded or not), and rows there are
        self.row: int | None = None  # id of the picked line
        self.armed: int | None = None  # course to place: its row shows where it fits
        self.lesson: tuple | None = None  # (course id, term, day) of a picked lesson
        self._lead = 130  # width of the names
        self._drawn: dict[int, list[Item]] = {}  # items per line id, until something changes
        self.cursor = 0  # index in self.rows, for the keyboard
        self.opts: dict = {}
        self.drag: tuple | None = None  # (course id, term, day) of the lesson being dragged along its row
        self.over: tuple | None = None  # the slot under the drag
        self._press = None  # where a lesson was pressed: a drag may start there
        self.rows: list = []  # Group and Line objects, as shown
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setMouseTracking(True)

    # --- state ----------------------------------------------------------------------------------
    def reload(self, doc=None):
        """Read the document again (after any edit, undo or load) and drop what no longer exists."""
        if doc is not None and doc is not self.doc:  # another timetable: the same ids are other people there
            self.chosen, self.only = {k: set() for k in views_kinds()}, {k: False for k in views_kinds()}
        self.doc = doc or self.doc
        self._end_drag()
        d = self.doc
        for kind, rows in (("class", d.eps), ("teacher", d.teachers), ("room", d.rooms)):
            self.chosen[kind] &= rows.keys()
            self.only[kind] &= bool(self.chosen[kind])
        self.table = overview.table(d, self.kind)
        ids = {ln.id for g in self.table.groups for ln in g.lines}
        if self.row not in ids:
            self.row = None
        if self.lesson and not any((p.course_id, p.term, p.day) == self.lesson for p in d.placements):
            self.armed, self.lesson = self.lesson[0], None  # just taken off: show where else it could go
        fm, bold = self.fontMetrics(), QFont(self.font())
        bold.setBold(True)
        fb = QFontMetrics(bold)
        self._lead = min(max([130, *(fm.horizontalAdvance(ln.name) + 34 for g in self.table.groups for ln in g.lines),
                              *(fb.horizontalAdvance(f"▾ {g.name} ({len(g.lines)})") + 38 for g in self.table.groups)]), 240)
        if self.day is not None and self.day >= len(d.days):
            self.day = None
        self._rearm(self.armed)

    def _rearm(self, cid: int | None):
        ok = cid in self.doc.courses and self.doc.unallocated(cid) > 0 and not self.read_only and self.kind != "room"
        self.armed = cid if ok else None
        self.opts = overview.options(self.doc, cid) if ok else {}
        self.relist()

    def relist(self):
        """Which rows show: the filters, then the folded headings."""
        self._drawn.clear()
        q, rows = self.query.strip().casefold(), []
        chosen = self.chosen[self.kind] if self.only[self.kind] else None
        self.shown, self.total = 0, sum(len(g.lines) for g in self.table.groups)
        for g in self.table.groups:
            lines = [ln for ln in g.lines if (chosen is None or ln.id in chosen)
                     and (not q or any(q in x.casefold() for x in (ln.name, g.name, ln.group)))
                     and {"all": True, "todo": ln.left > 0, "clash": ln.clash, "gap": bool(ln.gaps)}[self.filter]]
            self.shown += len(lines)
            if lines:
                rows.append(overview.Group(g.name, lines))
                if self.unfolded(g.name):
                    rows += lines
        self.rows = rows
        self.cursor = next((i for i, r in enumerate(rows) if isinstance(r, overview.Line) and r.id == self.row),
                           min(self.cursor, max(len(rows) - 1, 0)))
        self._ranges()
        self.viewport().update()
        self.changed.emit()

    def unfolded(self, name: str) -> bool:
        return bool(self.query.strip()) or self.filter != "all" or self.only[self.kind] or name in self.open[self.kind]

    def group_of(self, id_: int | None) -> overview.Group | None:
        return next((g for g in self.table.groups if any(ln.id == id_ for ln in g.lines)), None)

    def line(self) -> overview.Line | None:
        return next((ln for g in self.table.groups for ln in g.lines if ln.id == self.row), None)

    def show_kind(self, kind: str, id_: int | None = None):
        if kind != self.kind:
            self.kind, self.row, self.lesson, self.armed = kind, None, None, None
            self.reload()
        if id_ is not None:
            self.pick_line(id_, reveal=True)

    # --- ticking rows, to see only those ----------------------------------------------------------
    def choose(self, row):
        """Tick or untick a row; on a heading, all the rows listed under it."""
        ids = {ln.id for ln in row.lines} if isinstance(row, overview.Group) else {row.id}
        mine = self.chosen[self.kind]
        self._choose(mine - ids if ids <= mine else mine | ids, self.only[self.kind])

    def ticked(self, row) -> str:
        """"all", "part" or "" of the row (or of the rows under a heading)."""
        ids = {ln.id for ln in row.lines} if isinstance(row, overview.Group) else {row.id}
        n = len(ids & self.chosen[self.kind])
        return "" if not n else "all" if n == len(ids) else "part"

    def clear_chosen(self):
        self._choose(set(), False)

    def show_only(self, on: bool):
        self._choose(self.chosen[self.kind], on)

    def _choose(self, ids: set[int], only: bool):
        self.chosen[self.kind], self.only[self.kind] = ids, only and bool(ids)
        if self.only[self.kind] and self.row is not None and self.row not in ids:
            self.row = self.lesson = self.armed = None  # keys 1-3 and Del must not act on a row that just left the screen
        if self.lesson:
            self.relist()  # keeps the lesson picked
        else:
            self._rearm(self.armed)

    def pick_line(self, id_: int, reveal: bool = False):
        self.row, self.lesson = id_, None
        if reveal and (g := self.group_of(id_)):
            self.open[self.kind].add(g.name)
        ln = self.line()
        self._rearm(ln.todo[0][0] if ln and ln.todo else None)
        self._scroll_to_cursor()

    def pick_lesson(self, key: tuple, line_id: int):
        self.lesson, self.row = key, line_id
        self._rearm(None)

    # --- dragging a lesson to another period of its row -----------------------------------------
    def _start_drag(self):
        cid, t, d = self.lesson
        self._press = None
        if self.read_only:
            return self.say.emit(tr("Schedule is locked: unlock (Ctrl+L) to change lessons"))
        if any(p.locked for p in plan_unplace(self.doc, cid, t, d)):
            return self.say.emit(tr("locked: unlock it first"))
        self.drag = self.lesson
        self.opts = overview.options(self.doc, cid, (t, d), self.row if self.kind == "room" else None)
        self._drawn.clear()
        self.viewport().setCursor(Qt.ClosedHandCursor)
        self.viewport().update()

    def _drag_to(self, pos):
        row, it = self.item_at(pos)
        col = self.col_at(pos)
        slot = self._slot(col) if col is not None and isinstance(row, overview.Line) and row.id == self.row else None
        if slot == self.over:
            return
        self.over = slot
        o = self.opts.get(slot)
        self.viewport().setCursor(Qt.ForbiddenCursor if o is None or o.why else Qt.ClosedHandCursor)
        self.say.emit(o.why if o else "")
        self.viewport().update()

    def _end_drag(self):
        self._press = None
        if self.drag:
            self.drag, self.over, self.opts = None, None, {}
            self._drawn.clear()
            self.viewport().unsetCursor()
            self.viewport().update()

    def _drop(self):
        (cid, t, d), to = self.drag, self.over
        ok = to is not None and to in self.opts and not self.opts[to].why
        self._end_drag()
        if ok:
            old, self.lesson = self.lesson, (cid, *to)  # so that the refill finds it and keeps it picked
            self.move.emit(cid, (t, d), *to, self.row if self.kind == "room" else None)
            if not any((p.course_id, p.term, p.day) == self.lesson for p in self.doc.placements):
                self.lesson = old

    def arm(self, cid: int | None):
        self.lesson = None
        self._rearm(cid)

    def fold(self, name: str):
        self.open[self.kind] ^= {name}
        self.relist()

    def fold_all(self, folded: bool):
        self.open[self.kind] = set() if folded else {g.name for g in self.table.groups}
        self.relist()

    def set_day(self, day: int | None):
        self.day = day
        self._drawn.clear()
        self.viewport().update()
        self.day_picked.emit()

    # --- geometry ---------------------------------------------------------------------------------
    @property
    def row_h(self) -> int:
        return self.fontMetrics().height() + 8

    @property
    def head_h(self) -> int:
        return 2 * self.fontMetrics().height() + 14

    def _cols(self) -> int:
        n = len(self.doc.terms) if self.doc else 1
        return n if self.day is not None else n * (len(self.doc.days) if self.doc else 1)

    def _slot(self, col: int) -> tuple[int, int]:
        n = len(self.doc.terms)
        return (col, self.day) if self.day is not None else (col % n, col // n)

    def _col(self, slot: tuple[int, int]) -> int | None:
        t, d = slot
        return (d * len(self.doc.terms) + t) if self.day is None else (t if d == self.day else None)

    def _track(self) -> tuple[float, float]:
        """(start, width) of the week, measured from the leading edge."""
        fm, lead = self.fontMetrics(), self._lead
        return lead, max(self.viewport().width() - lead - fm.horizontalAdvance("00/00") - 60, 100)

    def _r(self, x: float, y: float, w: float, h: float) -> QRectF:
        """A rectangle placed from the leading edge: mirrored for right-to-left languages."""
        return QRectF(self.viewport().width() - x - w if self.isRightToLeft() else x, y, w, h)

    def _ranges(self):
        sb, page = self.verticalScrollBar(), self.viewport().height() - self.head_h
        sb.setPageStep(max(page, 1))
        sb.setSingleStep(self.row_h)
        sb.setRange(0, max(0, len(self.rows) * self.row_h - page))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ranges()

    def _scroll_to_cursor(self):
        sb, y = self.verticalScrollBar(), self.cursor * self.row_h
        if y < sb.value():
            sb.setValue(y)
        elif y + self.row_h > sb.value() + sb.pageStep():
            sb.setValue(y + self.row_h - sb.pageStep())

    # --- what a line holds ----------------------------------------------------------------------
    def _lit(self) -> int | None:
        cid = self.armed if self.armed is not None else self.lesson[0] if self.lesson else None
        return self.doc.courses[cid].teacher_id if cid in self.doc.courses else None

    def items(self, ln: overview.Line) -> list[Item]:
        if ln.id not in self._drawn:
            self._drawn[ln.id] = self._items(ln)
        return self._drawn[ln.id]

    def _items(self, ln: overview.Line) -> list[Item]:
        d, lit = self.doc, self._lit()
        opts = self.opts if (self.armed is not None or self.drag) and ln.id == self.row else {}
        cells: list[list[Item]] = []
        for col in range(self._cols()):
            slot = t, day = self._slot(col)
            when, here = f"{d.days[day]} {d.terms[t]}", []
            for p in ln.at.get(slot, []):
                c, key = d.courses[p.course_id], (p.course_id, t, day)
                clash = key in self.table.clashes
                other = d.eps[c.ep_id].name if self.kind != "class" else d.teachers[c.teacher_id].name
                here.append(Item("clash" if clash else "same" if c.teacher_id == lit else "lesson", col,
                                 text=f"{views.course_name(c)} · {other}" if self.day is not None else "",
                                 tip=views.tooltip(d, p) + ("\n" + tr("Conflict") if clash else ""), lesson=key))
            o = opts.get(slot)
            if o and not o.why:
                room = d.rooms[o.room].name
                here.append(Item("best" if o.rank else "ok" if o.cost <= 0 else "poor", col, text=str(o.rank or ""), slot=slot,
                                 tip=f"{when}\n" + tr("Place it here, room {room}", room=iso(room)) + "\n" +
                                     (tr("Meets the preferences") if o.cost <= 0 else tr("Misses more preferences"))))
            elif not here:
                if slot in ln.blocked:
                    here.append(Item("off", col, tip=f"{when}\n{tr('Not available')}"))
                elif o:
                    here.append(Item("no", col, text=tr(o.letter), tip=f"{when}\n{o.why}"))
                elif slot in ln.gaps:
                    here.append(Item("gap", col, tip=f"{when}\n{tr('Gap')}"))
            for i, it in enumerate(here):
                it.lane, it.lanes = i, len(here)
            cells.append(here)
        out: list[Item] = []
        for here in cells:
            last = out[-1] if out else None
            if (len(here) == 1 and last and here[0].lesson and last.lesson and last.lanes == 1 and last.kind == here[0].kind
                    and last.lesson[0] == here[0].lesson[0] and last.lesson[2] == here[0].lesson[2] and last.col + last.n == here[0].col):
                last.n += 1  # back-to-back lessons of a course are one block
            else:
                out += here
        return out

    def _item_rect(self, it: Item, y: float) -> QRectF:
        x0, w = self._track()
        cw, h = w / self._cols(), (self.row_h - 6) / it.lanes
        return self._r(x0 + it.col * cw + 1, y + 3 + it.lane * h, it.n * cw - 1.5, h - (1 if it.lanes > 1 else 0))

    def item_at(self, pos) -> tuple[object | None, Item | None]:
        """(row object, item) under a viewport position."""
        if pos.y() < self.head_h:
            return None, None
        i = int((pos.y() - self.head_h + self.verticalScrollBar().value()) // self.row_h)
        if not 0 <= i < len(self.rows):
            return None, None
        row = self.rows[i]
        if isinstance(row, overview.Group):
            return row, None
        y = self.head_h + i * self.row_h - self.verticalScrollBar().value()
        return row, next((it for it in self.items(row) if self._item_rect(it, y).adjusted(-1, -1, 1, 1).contains(QPointF(pos))), None)

    def col_at(self, pos) -> int | None:
        x0, w = self._track()
        x = (self.viewport().width() - pos.x() if self.isRightToLeft() else pos.x()) - x0
        return int(x / w * self._cols()) if 0 <= x < w else None

    # --- painting -------------------------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self.viewport())
        if self.doc is None:
            return
        p.setRenderHint(QPainter.Antialiasing)
        p.setLayoutDirection(self.layoutDirection())
        pal, c, fm = self.palette(), colors(), self.fontMetrics()
        ink, muted = pal.color(QPalette.WindowText), pal.color(QPalette.PlaceholderText)
        W, H, h, off = self.viewport().width(), self.viewport().height(), self.row_h, self.verticalScrollBar().value()
        x0, w = self._track()
        cw, T = w / self._cols(), len(self.doc.terms)
        bold = QFont(self.font())
        bold.setBold(True)
        p.fillRect(self.viewport().rect(), pal.window())
        thin, thick = QColor(ink), QColor(ink)
        thin.setAlpha(22)
        thick.setAlpha(80)
        lit, first = self._lit(), max(off // h, 0)
        picked = self._col(self.lesson[1:]) if self.lesson else None
        for i in range(first, min(len(self.rows), (off + H - self.head_h) // h + 2)):
            row, y = self.rows[i], self.head_h + i * h - off
            head = isinstance(row, overview.Group)
            if head:
                p.fillRect(QRectF(0, y, W, h), pal.alternateBase() if not theme.is_dark() else pal.button())
            elif row.id == self.row:
                sel = QColor(pal.color(QPalette.Highlight))
                sel.setAlpha(75)
                p.fillRect(QRectF(0, y, W, h), sel)
            for k in range(self._cols() + 1):
                p.fillRect(self._r(x0 + k * cw, y, 1, h), thick if self.day is None and k % T == 0 else thin)
            p.setFont(bold if head or row.id == self.row else self.font())
            p.setPen(ink)
            box = self._r(8 if head else 22, y, x0 - (30 if head else 26), h)  # a heading leaves room for its badge
            arrow = ("▾ " if self.unfolded(row.name) else "◂ " if self.isRightToLeft() else "▸ ") if head else ""
            text = f"{arrow}{iso(row.name)} ({len(row.lines)})" if head else row.name
            p.drawText(box, Qt.AlignLeading | Qt.AlignVCenter, p.fontMetrics().elidedText(text, Qt.ElideRight, int(box.width())))
            if ticked := self.ticked(row):
                side = min(h - 7, 15)
                draw_tick(p, self._r(x0 - side - 5 if head else 4, y + (h - side) / 2, side, side), pal, ticked == "part")
                p.setFont(bold if head or row.id == self.row else self.font())
            left = sum(ln.left for ln in row.lines) if head else row.left
            stat = self._stat(row, left)
            p.setPen(c["warn"] if left else muted)
            p.drawText(self._r(x0 + w + 4, y, W - x0 - w - 12, h), Qt.AlignTrailing | Qt.AlignVCenter, stat)
            if head:
                if not self.unfolded(row.name):
                    self._heat(p, row, y, x0, cw, c, lit)
                continue
            p.setFont(self.font())
            for it in self.items(row):
                p.setFont(bold if it.kind == "best" else self.font())
                draw(p, self._item_rect(it, y), it.kind, it.text, c, muted)
                if it.lesson and self.lesson and it.lesson[0] == self.lesson[0] and picked is not None and it.col <= picked < it.col + it.n:
                    p.setPen(QPen(ink, 2))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(self._item_rect(it, y), 2, 2)
                if self.drag and it.slot == self.over and self.over is not None and row.id == self.row:
                    p.setPen(QPen(ink, 2))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(self._item_rect(it, y).adjusted(-1, -1, 1, 1), 2, 2)
        if self.hasFocus() and self.rows:
            p.setPen(QPen(pal.color(QPalette.Highlight), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(1, self.head_h + self.cursor * h - off + 1, W - 2, h - 2))
        if not self.rows:
            p.setPen(muted)
            p.drawText(self.viewport().rect(), Qt.AlignCenter, tr("No rows match"))
        self._head(p, x0, cw, c, ink, muted, thick, bold, fm)

    def _stat(self, row, left: int) -> str:
        if self.kind == "room":
            total = len(self.doc.days) * len(self.doc.terms)
            return "" if isinstance(row, overview.Group) else f"{round(100 * len(row.at) / total)}%"
        if isinstance(row, overview.Group):
            return tr("{n} left", n=left) if left else "✓"
        return f"{row.want - row.left}/{row.want}"

    def _heat(self, p, g: overview.Group, y, x0, cw, c, lit):
        """A folded heading: the fuller the period, the stronger the shade; blue underline = the picked teacher is there."""
        for col in range(self._cols()):
            here = [ps for ln in g.lines if (ps := ln.at.get(self._slot(col)))]
            if here:
                shade = QColor(c["lesson"])
                shade.setAlphaF(0.15 + 0.85 * len(here) / len(g.lines))
                r = self._r(x0 + col * cw + 1, y + 5, cw - 1.5, self.row_h - 10)
                p.fillRect(r, shade)
                if lit is not None and any(self.doc.courses[q.course_id].teacher_id == lit for ps in here for q in ps):
                    p.fillRect(QRectF(r.x(), r.bottom() - 3, r.width(), 3), c["same"])

    def _head(self, p, x0, cw, c, ink, muted, thick, bold, fm):
        """Days (or the periods of one day) and the rooms still free in each period; painted last, over the scrolled rows."""
        W, h1, d = self.viewport().width(), fm.height() + 8, self.doc
        p.fillRect(QRectF(0, 0, W, self.head_h), self.palette().window())
        p.setFont(bold)
        p.setPen(ink)
        n = self._cols() if self.day is not None else len(d.days)
        for i in range(n):
            r = self._r(x0 + i * cw * (1 if self.day is not None else len(d.terms)), 0, cw * (self._cols() / n), h1)
            p.drawText(r, Qt.AlignCenter, p.fontMetrics().elidedText(d.terms[i] if self.day is not None else d.days[i], Qt.ElideRight, int(r.width()) - 4))
        p.setFont(self.font())
        p.setPen(muted)
        p.drawText(self._r(8, h1, x0 - 12, fm.height()), Qt.AlignLeading | Qt.AlignVCenter, tr("Rooms free"))
        p.drawText(self._r(x0 + cw * self._cols() + 4, 0, W - x0 - cw * self._cols() - 12, h1), Qt.AlignTrailing | Qt.AlignVCenter,
                   tr("In use") if self.kind == "room" else tr("Placed"))
        low = self.low_rooms()
        f = QFont(self.font())
        while f.pointSizeF() > 6 and QFontMetrics(f).horizontalAdvance(str(len(d.rooms))) > cw - 2:
            f.setPointSizeF(f.pointSizeF() - 0.5)
        p.setFont(f)
        for col in range(self._cols()):
            k, r = self.table.free_rooms[self._slot(col)], self._r(x0 + col * cw + 1, h1, cw - 1.5, fm.height())
            if d.rooms and k <= low:
                p.fillRect(r, c["low"])
            p.setPen(c["ink"] if d.rooms and k <= low else ink)
            p.drawText(r, Qt.AlignCenter, str(k))
        p.fillRect(QRectF(0, self.head_h - 1, W, 1), thick)

    def low_rooms(self) -> int:
        return max(1, len(self.doc.rooms) // 12)  # a period this short of rooms is marked

    # --- interaction ----------------------------------------------------------------------------
    def viewportEvent(self, e):
        if e.type() == QEvent.ToolTip and self.doc is not None:
            pos = e.pos()
            if pos.y() < self.head_h:
                col = self.col_at(pos)
                text = "" if col is None else self._head_tip(col, pos.y())
            else:
                row, it = self.item_at(pos)
                text = it.tip if it else self._heat_tip(row, self.col_at(pos)) if isinstance(row, overview.Group) else ""
            QToolTip.showText(e.globalPos(), plain(text), self.viewport()) if text else QToolTip.hideText()
            return True
        return super().viewportEvent(e)

    def _head_tip(self, col: int, y: float) -> str:
        t, d = self._slot(col)
        if y >= self.fontMetrics().height() + 8:
            return f"{self.doc.days[d]} {self.doc.terms[t]}\n" + tr("{n} of {m} rooms free", n=self.table.free_rooms[t, d], m=len(self.doc.rooms))
        return tr("Click to show only this day") if self.day is None else tr("Click to show the whole week")

    def _heat_tip(self, g: overview.Group, col: int | None) -> str:
        if col is None or self.unfolded(g.name):
            return g.name
        t, d = self._slot(col)
        return f"{self.doc.days[d]} {self.doc.terms[t]}\n" + tr("{n} of {m} have a lesson", n=sum((t, d) in ln.at for ln in g.lines), m=len(g.lines))

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self.drag:
            return self._drag_to(pos)
        if self._press is not None and e.buttons() & Qt.LeftButton and self.lesson and \
                (pos - self._press).manhattanLength() >= QApplication.startDragDistance():
            return self._start_drag()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = None
        if self.drag:
            return self._drop()
        super().mouseReleaseEvent(e)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.doc is None:
            return super().mousePressEvent(e)
        pos = e.position().toPoint()
        if pos.y() < self.head_h:
            if (col := self.col_at(pos)) is not None:
                self.set_day(self._slot(col)[1] if self.day is None else None)
            return
        row, it = self.item_at(pos)
        if row is None:
            return
        self.cursor = next(i for i, r in enumerate(self.rows) if r is row)
        if e.modifiers() & Qt.ControlModifier:  # anywhere on the row, even on a lesson or a green cell: it only ticks
            return self.choose(row)
        if isinstance(row, overview.Group):
            self.fold(row.name)
        elif it and it.slot is not None:
            self.place.emit(self.armed, *it.slot)
        elif it and it.lesson:
            c, t, d = it.lesson  # a block can stand for several lessons: take the one under the mouse
            col = self.col_at(pos)
            self.pick_lesson((c, self._slot(col)[0], d) if col is not None and it.col <= col < it.col + it.n else it.lesson, row.id)
            self._press = pos
        elif row.id != self.row or self.lesson:
            self.pick_line(row.id)

    def mouseDoubleClickEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:  # two quick Ctrl+clicks tick and untick, they open nothing
            return self.mousePressEvent(e)
        row, it = self.item_at(e.position().toPoint())
        if isinstance(row, overview.Line) and not (it and it.slot is not None):
            self.open_view.emit((self.kind, row.id))

    def keyPressEvent(self, e):
        if self.drag:  # Esc gives up the move; other keys wait until it is dropped
            return self._end_drag() if e.key() == Qt.Key_Escape else None
        key, step = e.key(), {Qt.Key_Up: -1, Qt.Key_Down: 1, Qt.Key_PageUp: -15, Qt.Key_PageDown: 15}.get(e.key())
        if step and self.rows:
            self.cursor = max(0, min(len(self.rows) - 1, self.cursor + step))
            if isinstance(row := self.rows[self.cursor], overview.Line):
                self.pick_line(row.id)
            self._scroll_to_cursor()
            self.viewport().update()
        elif key == Qt.Key_Space and e.modifiers() & Qt.ControlModifier and self.rows:
            self.choose(self.rows[self.cursor])
        elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self.rows:
            row = self.rows[self.cursor]
            self.fold(row.name) if isinstance(row, overview.Group) else self.open_view.emit((self.kind, row.id))
        elif key in (Qt.Key_1, Qt.Key_2, Qt.Key_3) and self.armed is not None:
            slot = next((s for s, o in self.opts.items() if o.rank == key - Qt.Key_0), None)
            if slot:
                self.place.emit(self.armed, *slot)
        elif key in (Qt.Key_Delete, Qt.Key_Backspace) and self.lesson:
            self.remove.emit(self.lesson[0], self.lesson[1:])
        elif key == Qt.Key_Escape and (self.armed is not None or self.lesson):
            self.arm(None)
        else:
            super().keyPressEvent(e)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.viewport().update()

    focusOutEvent = focusInEvent


def views_kinds() -> tuple[str, ...]:
    return "class", "teacher", "room"


class Legend(QWidget):
    ROWS = (("lesson", "", N_("Lesson")), ("same", "", N_("Same teacher as the picked lesson")), ("clash", "", N_("Conflict")),
            ("gap", "", N_("Gap in the day")), ("off", "", N_("Not available")), ("best", "1", N_("Best places, in order")),
            ("ok", "", N_("Fits, meets the preferences")), ("poor", "", N_("Fits, but misses more preferences")))

    def __init__(self):
        super().__init__()
        self.lay = QGridLayout(self)
        self.lay.setContentsMargins(0, 6, 0, 0)
        self.lay.setColumnStretch(1, 1)
        self.rows = [(k, s, text, QLabel(), QLabel(wordWrap=True)) for k, s, text in self.ROWS]
        self.letters, self.letters_text = QLabel(alignment=Qt.AlignCenter), QLabel(wordWrap=True)
        for i, (*_, pic, lbl) in enumerate([*self.rows, (self.letters, self.letters_text)]):
            self.lay.addWidget(pic, i, 0)
            self.lay.addWidget(lbl, i, 1)
        self.retranslate()

    def retranslate(self):
        c, ink = colors(), self.palette().color(QPalette.WindowText)
        for kind, sign, text, pic, lbl in self.rows:
            ratio = self.devicePixelRatioF()
            pm = QPixmap(QSize(26, 16) * ratio)
            pm.setDevicePixelRatio(ratio)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setFont(self.font())
            draw(p, QRectF(0, 0, 26, 16), kind, sign, c, ink)
            p.end()
            pic.setPixmap(pm)
            lbl.setText(tr(text))
        self.letters.setText(" ".join(tr(x) for x in ("T", "C", "R")))
        self.letters_text.setText(tr("Teacher busy, class busy, no room"))


class OverviewPage(QWidget):
    """The grid, its toolbar and the panel about what is picked. The window does the edits (signals)."""

    def __init__(self):
        super().__init__()
        g = self.grid = OverviewGrid()
        self.kinds, self.filters = QButtonGroup(self), QButtonGroup(self)
        bar = QHBoxLayout()
        for group, keys, fn in ((self.kinds, views_kinds(), lambda k: g.show_kind(k)), (self.filters, FILTERS, self._filter)):
            for k in keys:
                b = QPushButton(checkable=True)
                b.setStyleSheet(CHECKED)
                b.setProperty("key", k)
                b.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
                b.clicked.connect(lambda _=False, k=k, fn=fn: (fn(k), self._sync()))
                group.addButton(b)
                bar.addWidget(b)
            bar.addSpacing(14)
        self.only = QPushButton(checkable=True)
        self.only.setStyleSheet(CHECKED)
        self.only.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.only.clicked.connect(g.show_only)
        bar.addWidget(self.only)
        bar.addSpacing(14)
        self.day = QComboBox(sizeAdjustPolicy=QComboBox.AdjustToContents)
        self.day.activated.connect(lambda i: g.set_day(i - 1 if i else None))
        self.query = QLineEdit(clearButtonEnabled=True)
        self.query.textChanged.connect(self._query)
        self.expand, self.collapse = QPushButton(), QPushButton()
        self.expand.clicked.connect(lambda: g.fold_all(False))
        self.collapse.clicked.connect(lambda: g.fold_all(True))
        bar.addWidget(self.day)
        bar.addWidget(self.query, 1)
        bar.addWidget(self.expand)
        bar.addWidget(self.collapse)

        self.title, self.text, self.hint, self.todo_title = QLabel(wordWrap=True), QLabel(wordWrap=True), QLabel(wordWrap=True), QLabel()
        for x in (self.title, self.text):  # they show names from the file: never read them as HTML
            x.setTextFormat(Qt.PlainText)
        f = self.title.font()
        f.setBold(True)
        self.todo_title.setFont(f)
        f.setPointSizeF(f.pointSizeF() * 1.25)
        self.title.setFont(f)
        self.full, self.off = QPushButton(), QPushButton()
        self.full.clicked.connect(self._open)
        self.off.clicked.connect(lambda: g.lesson and g.remove.emit(g.lesson[0], g.lesson[1:]))
        self.todo = QListWidget()
        self.todo.itemClicked.connect(lambda it: g.arm(it.data(Qt.UserRole)))
        self.todo.itemActivated.connect(lambda it: g.arm(it.data(Qt.UserRole)))
        self.legend = Legend()
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 0, 8, 0)
        for x in (self.title, self.text, self.full, self.off, self.todo_title, self.todo, self.hint):
            sl.addWidget(x)
        sl.addStretch(1)
        sl.addWidget(self.legend)
        self.split = QSplitter()
        self.split.addWidget(g)
        self.split.addWidget(side)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([1000, 260])
        self.split.setChildrenCollapsible(False)
        self.note, self.clear = QLabel(wordWrap=True), QPushButton()
        self.clear.clicked.connect(g.clear_chosen)
        self.foot = QWidget()  # below the grid: above it, the rows would jump under the mouse at the first Ctrl+click
        fl = QHBoxLayout(self.foot)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self.note, 1)
        fl.addWidget(self.clear)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addLayout(bar)
        lay.addWidget(self.split, 1)
        lay.addWidget(self.foot)
        g.changed.connect(self._side)
        g.day_picked.connect(lambda: self.day.setCurrentIndex(0 if g.day is None else g.day + 1))
        self.retranslate()

    def retranslate(self):
        for b, text in zip(self.kinds.buttons(), (tr("Classes"), tr("Teachers"), tr("Rooms"))):
            b.setText(text)
        for b in self.filters.buttons():
            b.setText(tr(FILTERS[b.property("key")]))
        self.only.setText(tr("Only selected"))
        bold = QFont(self.font())
        bold.setBold(True)
        self.only.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(self.only.text()) + 24)  # it turns bold when on
        self.only.setToolTip(tr("Ctrl+click rows (or a heading) to select them, then show only those"))
        self.clear.setText(tr("Clear selection"))
        self.query.setPlaceholderText(tr("Filter (Ctrl+F)"))
        self.expand.setText(tr("Expand all"))
        self.collapse.setText(tr("Collapse all"))
        self.full.setText(tr("Open full timetable"))
        self.off.setText(tr("Remove from timetable"))
        self.todo_title.setText(tr("To place"))
        self.legend.retranslate()
        if self.grid.doc:
            self.reload()

    def reload(self, doc=None, read_only: bool | None = None):
        g = self.grid
        if read_only is not None:
            g.read_only = read_only
        g.reload(doc)
        self.day.clear()
        self.day.addItems([tr("Whole week"), *g.doc.days])
        self.day.setCurrentIndex(0 if g.day is None else g.day + 1)
        self._sync()

    def focus_on(self, view: views.View | None):
        """Opened from a timetable: start at the same class / teacher / room."""
        if view:
            self.query.clear()
            self._filter("all")
            kind, id_ = view
            g = self.grid  # "Only selected" stays on when coming back: a row it hides cannot be the starting point
            g.show_kind(kind, id_ if not g.only[kind] or id_ in g.chosen[kind] else None)
        self._sync()
        self.grid.setFocus()

    def _filter(self, key: str):
        self.grid.filter = key
        self.grid.relist()

    def _query(self, text: str):
        self.grid.query = text
        self.grid.relist()

    def _sync(self):
        g = self.grid
        if g.kind == "room" and g.filter in ("todo", "gap"):  # rooms have neither
            self._filter("all")
        for b in self.kinds.buttons():
            b.setChecked(b.property("key") == g.kind)
        for b in self.filters.buttons():
            b.setChecked(b.property("key") == g.filter)
            b.setEnabled(g.kind != "room" or b.property("key") in ("all", "clash"))

    def _open(self):
        g = self.grid
        if g.row is not None:
            g.open_view.emit((g.kind, g.row))

    def _say(self, text: str):
        """A label takes its direction from its first letter: a Latin name there would scramble the Arabic lines below."""
        self.text.setText("\n".join("\u200f" + x for x in text.split("\n")) if is_rtl() else text)

    def _note(self):
        """The line below the grid: how many rows are ticked, and that rows out of sight still count."""
        g = self.grid
        n, hidden = len(g.chosen[g.kind]), g.shown < g.total
        text = [tr("{n} selected", n=n)] if n else []
        if hidden:
            text.append(tr("{n} of {m} shown. The lessons of hidden rows still keep teachers and rooms busy.", n=g.shown, m=g.total))
        self.note.setText(" · ".join(text))
        self.only.setEnabled(bool(n))
        self.only.setChecked(g.only[g.kind])
        self.clear.setVisible(bool(n))
        self.foot.setVisible(bool(text))

    def _side(self):
        """The panel: the picked lesson, else the picked row and what is left to place there."""
        self._note()
        g, d = self.grid, self.grid.doc
        ln, group = g.line(), g.group_of(g.row)
        todo = ln.todo if ln and not g.lesson else []
        self.full.setVisible(ln is not None)
        self.off.setVisible(bool(g.lesson) and not g.read_only)
        self.todo_title.setVisible(bool(todo))
        self.todo.setVisible(bool(todo))
        self.todo.clear()
        self.hint.setVisible(bool(todo) or bool(g.lesson))
        if g.lesson:
            cid, t, day = g.lesson
            c = d.courses[cid]
            mine = [p for p in d.placements if d.courses[p.course_id].teacher_id == c.teacher_id]
            p = next(p for p in d.placements if (p.course_id, p.term, p.day) == g.lesson)
            self.title.setText(views.course_name(c))
            text = views.tooltip(d, p).split("\n", 1)[1] + ("\n" + tr("Locked: the solver and dragging leave it alone") if p.locked else "") + "\n\n"
            self.hint.setText(tr("Schedule is locked: unlock (Ctrl+L) to change lessons") if g.read_only else tr("Drag it along its row to move it."))
            if g.lesson in g.table.clashes:
                same = [q for q in d.placements if (q.term, q.day) == (t, day) and q is not p and
                        (q.room_id == p.room_id or (o := d.courses[q.course_id]).teacher_id == c.teacher_id or o.ep_id == c.ep_id)]
                text += tr("Conflict") + "\n" + "\n".join(
                    f"{views.course_name(d.courses[q.course_id])} · {d.eps[d.courses[q.course_id].ep_id].name}" for q in same)
            else:
                text += tr("{teacher}: {n} lesson(s) in {m} class(es), shown in blue", teacher=iso(d.teachers[c.teacher_id].name),
                           n=len(mine), m=len({d.courses[q.course_id].ep_id for q in mine}))
            self._say(text)
        elif ln:
            self.title.setText(ln.name)
            state = (tr("{used} of {free} periods in use", used=len(ln.at), free=len(d.terms) * len(d.days) - len(ln.blocked)) if g.kind == "room"
                     else tr("{n} of {m} lessons placed", n=ln.want - ln.left, m=ln.want) + "\n" + tr("{n} gap(s) in the week", n=len(ln.gaps)))
            self._say(f"{group.name}\n{state}")
            for cid, n in todo:
                it = QListWidgetItem(f"{iso(views.todo_label(d, (g.kind, ln.id), cid))}  ×{n}", self.todo)
                it.setData(Qt.UserRole, cid)
                if cid == g.armed:
                    self.todo.setCurrentItem(it)
            self.todo.setMaximumHeight(min(len(todo), 7) * (self.fontMetrics().height() + 8) + 8)
            self.hint.setText(tr("Schedule is locked: unlock (Ctrl+L) to change lessons") if g.read_only else
                              tr("Pick a lesson to see where it fits.") if g.armed is None else
                              tr("Click a green cell in this row to place it, or press 1, 2 or 3.") if any(not o.why for o in g.opts.values()) else
                              tr("It fits nowhere right now. The letters say what is in the way."))
        else:
            self.title.setText(tr("Nothing selected"))
            self.text.setText(tr("Click a name or a lesson."))
