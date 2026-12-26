# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""The few colours the windows set by hand, in one place (everything else follows the palette)."""
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

AMBER, AMBER_DARK, AMBER_INK = "#f59e0b", "#b45309", "#1c1917"  # the "schedule is locked" colour; ink is dark on amber in any theme


def is_dark() -> bool:
    return QApplication.palette().window().color().lightness() < 128


def error_color() -> str:
    """Red that stays readable on the current background (#b00020 vanishes on a dark theme)."""
    return "#ffa8a8" if is_dark() else "#b00020"


def contrast(a: QColor, b: QColor) -> float:
    """WCAG contrast ratio, 1 to 21; normal text needs 4.5."""
    def lum(c):
        rgb = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c.redF(), c.greenF(), c.blueF()))
        return sum(k * v for k, v in zip((0.2126, 0.7152, 0.0722), rgb))
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def muted_color(pal: QPalette, ratio: float = 5.0) -> QColor:
    """The quietest mix of text and background that is still readable on both the window and the lists."""
    fg, bg = pal.color(QPalette.WindowText), pal.color(QPalette.Window)
    for i in range(30, 100, 2):
        c = QColor.fromRgbF(*(b + (f - b) * i / 100 for f, b in zip(fg.getRgbF()[:3], bg.getRgbF()[:3])))
        if min(contrast(c, bg), contrast(c, pal.color(QPalette.Base))) >= ratio:
            return c
    return fg


def apply():
    """Desktop themes often make help and placeholder text too faint (2.4:1 on a dark Mint). Only that role is set:
    every other colour keeps following the desktop."""
    app = QApplication.instance()
    pal = QPalette()
    pal.setColor(QPalette.PlaceholderText, muted_color(app.palette()))
    app.setPalette(pal)


def hint_css() -> str:
    """The "what to do next" banner: pale yellow on a light theme, a dark olive on a dark one."""
    bg, ink, edge = ("#45401f", "#f3e9bd", "#6b6433") if is_dark() else ("#fff8d6", "#1c1917", "#d9cf9a")
    return (f"#hint {{ background:{bg}; border:1px solid {edge}; border-radius:4px; }}"
            f"#hint QLabel {{ color:{ink}; background:transparent; border:0; }}")


def plain(text: str) -> str:
    """Tooltip markup that shows `text` as it is: a name from a file must never be read as HTML."""
    return f"<p style='white-space: pre'>{escape(text)}</p>"


def error_css() -> str:
    return f"color: {error_color()}"


def mark(label: QLabel, bad: bool = True):
    """Show a validation message in the error colour (bad) or the normal text colour."""
    label.setStyleSheet(error_css() if bad else "")


LOCK_BANNER = f"background:{AMBER}; color:{AMBER_INK}; font-weight:bold; padding:6px; border-radius:4px;"
LOCK_GRID = f"QTableWidget {{ border: 3px solid {AMBER}; }}"
LOCK_BUTTON = (f"QToolButton {{ background:{AMBER}; color:{AMBER_INK}; font-weight:bold; border:1px solid {AMBER_DARK};"
               " border-radius:5px; padding:3px 8px; }")


def select_row(table, row: int):
    """QTableView.selectRow, but reliable: Qt looks for a column under a pixel, and in a right-to-left table that was
    just filled there is none yet, so it selects nothing (after solving in Arabic, Apply stayed off)."""
    table.setCurrentIndex(table.model().index(row, 0))


def error_box(parent, title: str, text: str):
    """QMessageBox.critical for a text with a path or a name in it: shown as it is, never read as HTML."""
    box = QMessageBox(QMessageBox.Critical, title, text, QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.exec()
