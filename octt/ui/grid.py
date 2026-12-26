# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Timetable grid + to-place list: custom-painted lesson blocks, drag chips, hover reasons."""
from dataclasses import dataclass, field

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QDrag, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView, QListWidget, QListWidgetItem,
                               QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem)

from octt.i18n import t as tr
from octt.ui import theme

MIME = "application/x-octt-lesson"
BLOCKS = Qt.UserRole  # item data: list[Block]
UNAVAILABLE = QBrush(QColor(120, 120, 120, 130), Qt.BDiagPattern)
INK = QColor("#1b1b1b")  # pastel blocks always get dark text, whatever the theme
GREEN, RED = QColor(46, 160, 67), QColor(214, 69, 65)  # "you can drop here" / "you can't"


@dataclass
class Block:
    course_id: int
    title: str
    detail: str
    color: str
    tip: str = ""
    locked: bool = False  # pinned: drawn with a padlock, the solver and drag/drop leave it alone


def padlock(locked: bool, size: int = 32) -> QIcon:
    """A drawn padlock (closed on amber-brown, open in the text colour): theme icon sets don't all ship one."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    col = QColor("#1c1917") if locked else QApplication.palette().text().color()
    pen = QPen(col, size / 9)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    u = size / 32
    shackle = QPainterPath()
    if locked:
        shackle.moveTo(9 * u, 14 * u)
        shackle.lineTo(9 * u, 10 * u)
    else:  # open: the left leg floats free of the body
        shackle.moveTo(9 * u, 7 * u)
    shackle.arcTo(9 * u, 3 * u, 14 * u, 14 * u, 180, -180)  # the arch
    shackle.lineTo(23 * u, 14 * u)
    p.drawPath(shackle.translated(0, 0 if locked else -2 * u))  # open: lifted clear of the body
    p.setBrush(col)
    p.drawRoundedRect(5 * u, 14 * u, 22 * u, 15 * u, 3 * u, 3 * u)
    p.end()
    return QIcon(pm)


def swatch(color: str, size: int = 14) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor(0, 0, 0, 70)))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
    p.end()
    return QIcon(pm)


def chip(text: str, color: str, font: QFont) -> QPixmap:
    """The little label that follows the cursor while dragging a lesson."""
    fm = QFontMetrics(font)
    w, h = fm.horizontalAdvance(text) + 22, fm.height() + 12
    pm = QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor(0, 0, 0, 120), 1))
    p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 6, 6)
    p.setPen(INK)
    p.setFont(font)
    p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, text)
    p.end()
    return pm


def no_entry(size: int = 28) -> QPixmap:
    """The cursor shown while hovering a refused cell: a red disc with a white bar."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    _no_entry(p, QPointF(size / 2, size / 2), size / 2 - 1)
    p.end()
    return pm


def _check(p: QPainter, c: QPointF, r: float):
    """Green disc with a white tick: the shape that says "accepted" for those who cannot tell green from red."""
    p.save()
    p.setPen(QPen(Qt.white, max(1.0, r / 7)))
    p.setBrush(GREEN)
    p.drawEllipse(c, r, r)
    p.setPen(QPen(Qt.white, max(1.5, r / 4), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPolyline([QPointF(c.x() - r * 0.45, c.y() + r * 0.02), QPointF(c.x() - r * 0.1, c.y() + r * 0.38),
                    QPointF(c.x() + r * 0.5, c.y() - r * 0.35)])
    p.restore()


def _number(p: QPainter, c: QPointF, r: float, text: str):
    """White disc with the rank: 1 = the best place for the lesson."""
    p.save()
    p.setPen(QPen(GREEN.darker(140), 1.5))
    p.setBrush(Qt.white)
    p.drawEllipse(c, r, r)
    f = QFont(p.font())
    f.setBold(True)
    p.setFont(f)
    p.setPen(INK)
    p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, text)
    p.restore()


def _no_entry(p: QPainter, c: QPointF, r: float):
    p.save()
    p.setPen(QPen(Qt.white, max(1.0, r / 7)))
    p.setBrush(RED)
    p.drawEllipse(c, r, r)
    p.setPen(Qt.NoPen)
    p.setBrush(Qt.white)
    p.drawRoundedRect(QRectF(c.x() - r * 0.58, c.y() - r * 0.17, r * 1.16, r * 0.34), r * 0.1, r * 0.1)
    p.restore()


def _start_drag(w, cid: int, src, label: str, color: str):
    m = QMimeData()
    m.setData(MIME, f"{cid}|{'' if src is None else src[0]}|{'' if src is None else src[1]}".encode())
    w.drag_begin.emit(cid, src)
    d = QDrag(w)
    d.setMimeData(m)
    pm = chip(label, color, w.font())
    d.setPixmap(pm)
    d.setHotSpot(QPoint(12, pm.height() // 2))
    d.setDragCursor(no_entry(), Qt.IgnoreAction)  # where the drop is refused the cursor says so
    d.exec(Qt.MoveAction)
    w.drag_end.emit()


def _read(e):
    """-> (course_id, src_slot_or_None), or None if the drag isn't ours."""
    if not e.mimeData().hasFormat(MIME):
        return None
    c, t, d = bytes(e.mimeData().data(MIME)).decode().split("|")
    return int(c), ((int(t), int(d)) if t else None)


class LessonList(QListWidget):
    """Lessons still to place (drag source). Dropping a placed lesson here takes it off the grid."""
    drag_begin, drag_end = Signal(int, object), Signal()
    unplaced = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.setDragEnabled(True)
        self.viewport().setAcceptDrops(True)
        self.setAlternatingRowColors(True)
        self.setIconSize(QPixmap(14, 14).size())
        self.empty_text = tr("Nothing left to place")
        self.target = False  # a placed lesson is being dragged: this list is where it can go to be removed
        self.hover = False

    def set_target(self, on: bool):
        self.target, self.hover = on, False
        self.viewport().update()

    def fill(self, rows: list[tuple[int, str, str]]):
        """rows: (course_id, text, color)"""
        self.target = self.hover = False
        self.blockSignals(True)  # a refill is not a pick: currentItemChanged would arm the grid
        self.clear()
        for cid, text, color in rows:
            it = QListWidgetItem(swatch(color), text, self)
            it.setData(Qt.UserRole, cid)
            it.setData(Qt.UserRole + 1, color)
        self.blockSignals(False)

    def pick(self, cid: int) -> bool:
        for r in range(self.count()):
            if self.item(r).data(Qt.UserRole) == cid:
                self.setCurrentRow(r)
                return True
        return False

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.currentRow() >= 0:
            self.setCurrentRow(-1)
            self.clearSelection()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self.viewport())
        r = self.viewport().rect()
        if self.target:  # cue for "drop a placed lesson here to take it off the grid"
            p.setRenderHint(QPainter.Antialiasing)
            c = QColor(GREEN)
            c.setAlpha(110 if self.hover else 45)
            p.fillRect(r, c)
            p.setPen(QPen(GREEN, 3 if self.hover else 1.5, Qt.SolidLine if self.hover else Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(r).adjusted(1.5, 1.5, -1.5, -1.5))
            p.setPen(self.palette().text().color())
            f = p.font()
            f.setBold(True)
            p.setFont(f)
            p.drawText(r.adjusted(12, 0, -12, 0), Qt.AlignCenter | Qt.TextWordWrap, tr("Drop here to take the lesson off the timetable"))
        elif not self.count():
            p.setPen(self.palette().placeholderText().color())
            p.drawText(r.adjusted(12, 0, -12, 0), Qt.AlignCenter | Qt.TextWordWrap, self.empty_text)

    def startDrag(self, actions):
        if it := self.currentItem():
            _start_drag(self, it.data(Qt.UserRole), None, it.text(), it.data(Qt.UserRole + 1))

    def dragEnterEvent(self, e):
        if (r := _read(e)) and r[1]:
            self.hover = True
            self.viewport().update()
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, e):
        self.hover = False
        self.viewport().update()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        if (r := _read(e)) and r[1]:
            self.unplaced.emit(*r)
            e.acceptProposedAction()


@dataclass
class DragState:
    """What the grid knows about the lesson currently being dragged."""
    block: Block
    src: tuple | None  # slot it comes from (a move), None when dragged from the to-place list
    bad: dict  # slot -> reasons it cannot go there; every other slot accepts the drop
    hover: tuple | None = None
    ranks: dict = field(default_factory=dict)  # slot -> 1..3, the best places
    poor: set = field(default_factory=set)  # slots that fit but miss more preferences


class CellDelegate(QStyledItemDelegate):
    """Paints each lesson of a cell as a rounded coloured block, plus live drag feedback on top:
    green = you can drop here, red hatch + no-entry sign = you can't (with the reason on hover)."""

    def __init__(self, parent, highlight: QColor):
        super().__init__(parent)
        self.highlight = highlight  # the view's own selection fill is made transparent; we draw an outline

    @staticmethod
    def block(p: QPainter, box: QRectF, b: Block, font: QFont, ghost: bool = False, rtl: bool = False):
        p.setPen(QPen(QColor(0, 0, 0, 120 if ghost else 60), 1, Qt.DashLine if ghost else Qt.SolidLine))
        p.setBrush(QColor(b.color))
        p.drawRoundedRect(box, 5, 5)
        inner = box.adjusted(6, 3, -6, -3)
        if b.locked and not ghost:  # padlock in the trailing corner; the text gives way to it
            w = 11.0
            x = inner.left() if rtl else inner.right() - w
            p.setPen(QPen(INK, 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(x + 2, inner.top() + 0.5, w - 4, 7), 0, 180 * 16)
            p.setBrush(INK)
            p.drawRoundedRect(QRectF(x, inner.top() + 4.5, w, 6.5), 1.5, 1.5)
            inner = inner.adjusted(w + 3 if rtl else 0, 0, 0 if rtl else -(w + 3), 0)
        bold = QFont(font)
        bold.setBold(True)
        p.setPen(INK)
        p.setFont(bold)
        p.setLayoutDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)  # AlignLeading = right edge when RTL
        fm = QFontMetrics(bold)
        flags = Qt.AlignLeading | Qt.AlignTop
        two = box.height() - 6 >= 2 * fm.height() + 6
        name = fm.elidedText(b.title, Qt.ElideRight, int(inner.width() * (1 if two else 0.6)))
        p.drawText(QRectF(inner.left(), inner.top(), inner.width(), fm.height()), flags, name)
        p.setFont(font)
        fm2 = QFontMetrics(font)
        if not two:  # lessons sharing a cell: the detail follows on the same line, or two "Civil Law" look alike
            gap = fm.horizontalAdvance(name) + 8
            rest = QRectF(inner.left() + (0 if rtl else gap), inner.top(), inner.width() - gap, fm.height())
            p.drawText(rest, flags, fm2.elidedText(b.detail, Qt.ElideRight, int(rest.width())))
        else:
            p.drawText(QRectF(inner.left(), inner.top() + fm.height(), inner.width(), fm2.height()), flags,
                       fm2.elidedText(b.detail, Qt.ElideRight, int(inner.width())))

    def _font(self, option) -> QFont:
        f = QFont(option.font)
        f.setPointSizeF(f.pointSizeF() * self.parent().zoom)
        return f

    def paint(self, painter, option, index):
        st: DragState | None = self.parent().dnd
        slot = (index.row(), index.column())
        r = QRectF(option.rect)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        bg = index.data(Qt.BackgroundRole)
        if bg is not None:
            painter.fillRect(r, bg)
        blocks = index.data(BLOCKS) or []
        rtl = option.direction == Qt.RightToLeft
        if st and st.src == slot:
            painter.setOpacity(0.35)  # the lesson being moved looks "lifted" from its cell
        font = self._font(option)
        for i, b in enumerate(blocks):
            h = r.height() / len(blocks)
            self.block(painter, QRectF(r.x() + 3, r.y() + i * h + 3, r.width() - 6, h - 6), b, font, rtl=rtl)
        painter.setOpacity(1)
        if st:
            self._feedback(painter, option, r, st, slot, blocks, rtl)
        if option.state & QStyle.State_Selected:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(self.highlight, 2.5))
            box = r
            if len(blocks) > 1:  # a shared cell: outline the one lesson Delete would take off
                cur = self.parent().current_block()
                h, k = r.height() / len(blocks), blocks.index(cur) if cur in blocks else 0
                box = QRectF(r.x(), r.y() + k * h, r.width(), h)
            painter.drawRect(box.adjusted(1.5, 1.5, -1.5, -1.5))
        painter.restore()

    def _feedback(self, p: QPainter, option, r: QRectF, st: "DragState", slot, blocks, rtl: bool = False):
        hover = st.hover == slot
        frame = r.adjusted(1.5, 1.5, -1.5, -1.5)
        if st.src == slot:  # where it came from: dashed outline, nothing to decide
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(option.palette.text().color(), 1.5, Qt.DashLine))
            p.drawRect(frame)
            return
        reasons = st.bad.get(slot)
        if reasons is not None:  # refused
            fill = QColor(RED)
            fill.setAlpha(100 if hover else 42)
            p.fillRect(r, fill)
            hatch = QColor(RED)
            hatch.setAlpha(110 if hover else 70)
            p.fillRect(r, QBrush(hatch, Qt.BDiagPattern))
            p.setBrush(Qt.NoBrush)
            if hover:
                p.setPen(QPen(RED, 3))
                p.drawRect(frame)
                self._reason(p, option, r, reasons[0])
            else:
                _no_entry(p, QPointF(r.left() + 12 if rtl else r.right() - 12, r.top() + 12), 8)
            return
        rank, poor = st.ranks.get(slot), slot in st.poor  # accepted; the better the place, the stronger the green
        fill = QColor(GREEN)
        fill.setAlpha(150 if hover else 120 if rank else 12 if poor else 45)
        p.fillRect(r, fill)
        p.setBrush(Qt.NoBrush)
        p.save()
        p.setOpacity(0.55 if poor and not hover else 1)
        at = QPointF(r.left() + 12 if rtl else r.right() - 12, r.top() + 12)
        _number(p, at, 9, str(rank)) if rank else _check(p, at, 8)
        p.restore()
        if hover:
            p.setPen(QPen(GREEN, 3))
            p.drawRect(frame)
            if not blocks:  # preview of the lesson as it will look once dropped
                p.setOpacity(0.9)
                self.block(p, r.adjusted(3, 3, -3, -3), st.block, self._font(option), ghost=True, rtl=rtl)
                p.setOpacity(1)
        else:
            c = QColor(GREEN)
            c.setAlpha(80 if poor else 170)
            p.setPen(QPen(c, 1.5, Qt.DashLine))
            p.drawRect(frame)

    @staticmethod
    def _reason(p: QPainter, option, r: QRectF, text: str):
        """No-entry sign in the middle of the hovered cell and the reason written under it."""
        side = min(14.0, r.height() * 0.2)
        _no_entry(p, QPointF(r.center().x(), r.top() + r.height() * 0.32), side)
        flags = Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap
        area = r.adjusted(8, 0, -8, -6).toRect()
        want = p.fontMetrics().boundingRect(area, flags, text)
        box = QRectF(want).adjusted(-6, -3, 6, 3)
        p.setPen(QPen(RED, 1))
        c = option.palette.base().color()
        c.setAlpha(240)
        p.setBrush(c)
        p.drawRoundedRect(box, 4, 4)
        p.setPen(option.palette.text().color())
        p.drawText(area, flags, text)


class Grid(QTableWidget):
    """Terms down, days across. Cells hold Block lists; drag a block to move it, drop on a cell to place."""
    drag_begin, drag_end = Signal(int, object), Signal()
    dropped = Signal(int, object, int, int)  # course, src slot or None, row, col
    hint = Signal(str)  # why the cell under a drag is refused ("" = fine)
    remove = Signal(int, object)  # course, slot (Delete key)
    edit_course = Signal(int)  # double-click
    menu = Signal(int, int, object, object)  # row, col, course id or None, global pos
    cancel = Signal()  # Esc while a lesson is armed
    zoom_step = Signal(int)  # Ctrl+wheel: +1 / -1
    ZOOMS = (0.7, 0.8, 0.9, 1.0, 1.15, 1.3, 1.5, 1.75, 2.0)

    def __init__(self):
        super().__init__()
        self.zoom = 1.0  # scales the lesson text and the least height of a period
        self.armed = False  # a to-place lesson was picked: click a green cell (or Enter) to put it there
        self.bad: dict[tuple[int, int], list[str]] = {}
        self.dnd: DragState | None = None  # live drag feedback, None when nothing is being dragged
        self._press = QPoint()
        self._picked = None  # (row, col, course id) last clicked: which lesson of a shared cell is meant
        hl = QApplication.palette().highlight().color()
        pal = self.palette()
        pal.setBrush(QPalette.Highlight, Qt.transparent)  # no solid selection fill over the lesson blocks
        self.setPalette(pal)
        self.setItemDelegate(CellDelegate(self, hl))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setDragEnabled(True)
        self.viewport().setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.verticalHeader().setMinimumSectionSize(54)
        self.verticalHeader().setDefaultAlignment(Qt.AlignCenter)
        self.setMouseTracking(True)

    def set_zoom(self, z: float):
        self.zoom = z
        self.verticalHeader().setMinimumSectionSize(round(54 * z))
        self.horizontalHeader().setMinimumSectionSize(round(60 * z))
        self.viewport().update()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.zoom_step.emit(1 if e.angleDelta().y() > 0 else -1)
            return e.accept()
        super().wheelEvent(e)

    def set_dims(self, days: list[str], terms: list[str]):
        self.setRowCount(len(terms))
        self.setColumnCount(len(days))
        self.setHorizontalHeaderLabels(days)
        self.setVerticalHeaderLabels([f"{i + 1}\n{t}" for i, t in enumerate(terms)])

    def fill(self, cells: dict[tuple[int, int], list[Block]], unavailable: set):
        self.bad, self.dnd, self.armed = {}, None, False
        for t in range(self.rowCount()):
            for d in range(self.columnCount()):
                it = QTableWidgetItem()
                blocks = cells.get((t, d), [])
                it.setData(BLOCKS, blocks)
                if blocks:
                    tip = "\n\n".join(b.tip for b in blocks if b.tip)
                    it.setToolTip(theme.plain(tip) if "<" in tip else tip)
                elif (t, d) in unavailable:
                    it.setToolTip(tr("Not available"))
                if (t, d) in unavailable:
                    it.setBackground(UNAVAILABLE)
                self.setItem(t, d, it)

    def show_drag(self, block: Block, src, bad: dict, opts: dict | None = None):
        """A drag started: from now on every cell paints green (ok) or red (refused, with the reason)."""
        self.bad = bad
        self.armed = False
        opts = opts or {}  # slot -> overview.Option
        self.dnd = DragState(block, src, bad, None, {s: o.rank for s, o in opts.items() if o.rank},
                             {s for s, o in opts.items() if not o.why and o.cost > 0 and not o.rank})
        self.viewport().update()

    def arm(self, block: Block, bad: dict, opts: dict | None = None):
        """Same green/red feedback as a drag, but it stays until the lesson is placed or Esc: click to place."""
        self.show_drag(block, None, bad, opts)
        self.armed = True

    def end_drag(self):
        self.bad, self.dnd, self.armed = {}, None, False
        self.viewport().update()

    def _set_hover(self, slot):
        if self.dnd and self.dnd.hover != slot:
            for s in (self.dnd.hover, slot):
                if s is not None and (i := self.model().index(*s)).isValid():
                    self.viewport().update(self.visualRect(i))
            self.dnd.hover = slot

    def block_at(self, pos: QPoint):
        """-> (row, col, Block|None) under a viewport position; the block is chosen by height in the cell."""
        i = self.indexAt(pos)
        if not i.isValid():
            return None
        blocks = self.item(i.row(), i.column()).data(BLOCKS)
        if not blocks:
            return i.row(), i.column(), None
        r = self.visualRect(i)
        k = min(int((pos.y() - r.top()) / (r.height() / len(blocks))), len(blocks) - 1)
        return i.row(), i.column(), blocks[max(k, 0)]

    def current_block(self) -> Block | None:
        """The lesson Delete acts on: the one clicked, else the first in the selected cell. It is the one outlined."""
        i = self.currentIndex()
        blocks = (self.item(i.row(), i.column()).data(BLOCKS) or []) if i.isValid() else []
        return next((b for b in blocks if (i.row(), i.column(), b.course_id) == self._picked), blocks[0] if blocks else None)

    # --- interaction ---------------------------------------------------------------------------
    def mousePressEvent(self, e):
        self._press = e.position().toPoint()
        if (hit := self.block_at(self._press)) and hit[2]:
            self._picked = hit[0], hit[1], hit[2].course_id
            self.viewport().update()  # another lesson of the same cell: the selection itself does not change
        if self.armed and e.button() == Qt.LeftButton and (slot := self._cell(e)) is not None:
            if slot not in self.bad:
                return self.dropped.emit(self.dnd.block.course_id, None, *slot)
            self.hint.emit(" · ".join(self.bad[slot][:3]))  # refused: say why, then behave as usual (the block there can still be dragged)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.armed and not e.buttons():
            self._set_hover(self._cell(e))
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        if self.armed:
            self._set_hover(None)
        super().leaveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if (hit := self.block_at(e.position().toPoint())) and hit[2]:
            self.edit_course.emit(hit[2].course_id)
        else:
            super().mouseDoubleClickEvent(e)

    def startDrag(self, actions):
        if (hit := self.block_at(self._press)) and hit[2]:
            _start_drag(self, hit[2].course_id, (hit[0], hit[1]), hit[2].title, hit[2].color)

    def keyPressEvent(self, e):
        if self.armed and e.key() == Qt.Key_Escape:
            return self.cancel.emit()
        if self.armed and e.key() in (Qt.Key_1, Qt.Key_2, Qt.Key_3):
            slot = next((s for s, r in self.dnd.ranks.items() if r == e.key() - Qt.Key_0), None)
            return self.dropped.emit(self.dnd.block.course_id, None, *slot) if slot else None
        if self.armed and e.key() in (Qt.Key_Return, Qt.Key_Enter) and (i := self.currentIndex()).isValid():
            if (i.row(), i.column()) not in self.bad:
                return self.dropped.emit(self.dnd.block.course_id, None, i.row(), i.column())
            return self.hint.emit(" · ".join(self.bad[(i.row(), i.column())][:3]))
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and (i := self.currentIndex()).isValid():
            if b := self.current_block():
                self.remove.emit(b.course_id, (i.row(), i.column()))
                return
        super().keyPressEvent(e)

    def _menu(self, pos):
        hit = self.block_at(pos)
        if hit:
            self.setCurrentCell(hit[0], hit[1])
            self.menu.emit(hit[0], hit[1], hit[2].course_id if hit[2] else None, self.viewport().mapToGlobal(pos))

    def _cell(self, e):
        i = self.indexAt(e.position().toPoint())
        return (i.row(), i.column()) if i.isValid() else None

    def dragEnterEvent(self, e):
        slot = self._cell(e)
        self._set_hover(slot if _read(e) else None)
        if not _read(e) or slot is None:
            self.hint.emit("")
            return e.ignore()
        if slot in self.bad:
            self.hint.emit(" · ".join(self.bad[slot][:3]))
            return e.ignore()
        self.hint.emit("")
        e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, e):
        self._set_hover(None)
        self.hint.emit("")
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        slot = self._cell(e)
        self._set_hover(None)
        if _read(e) and slot is not None and slot not in self.bad:
            self.dropped.emit(*_read(e), *slot)
            e.acceptProposedAction()
