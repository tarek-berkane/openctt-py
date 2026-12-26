# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
from pathlib import Path

from PySide6.QtCore import Qt, QSettings
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFontComboBox, QPushButton, QSpinBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QVBoxLayout, QWidget)

from octt import reports, template
from octt.i18n import t as tr
from octt.model import Document
from octt.export import FORMATS, Style, write
from octt.ui import theme


class ReportDialog(QDialog):
    """Pick a report (and optionally one class / teacher / room), then save it as PDF, HTML or Excel."""

    def __init__(self, parent, doc: Document, ep_id: int | None = None, settings: QSettings | None = None):
        """settings: where the chosen template is remembered (None = not remembered)."""
        super().__init__(parent)
        self.prefs = settings
        self.setWindowTitle(tr("Export report"))
        self.doc, self.ep_id, self.saved = doc, ep_id, None
        self.kind, self.entity = QComboBox(), QComboBox()
        for key in reports.REPORTS:  # shown translated, identified by the English key
            self.kind.addItem(tr(key), key)
        self.font_, self.size = QFontComboBox(), QSpinBox(minimum=0, maximum=40, specialValueText=tr("Default"), suffix=" " + tr("pt"))
        self.font_.setCurrentIndex(-1)  # nothing chosen = the bundled default font
        self.header, self.colors, self.borders = QPushButton(), QCheckBox(tr("Course colours")), QCheckBox(tr("Table lines"))
        self.colors.setChecked(True)
        self.borders.setChecked(True)
        self._header("#e8e8e8")
        self.header.clicked.connect(lambda: self._header(QColorDialog.getColor(QColor(self.header.text()), self).name()))
        self.tpl = QLineEdit(readOnly=True, placeholderText=tr("Built-in look"))
        pick, clear, sample = QPushButton(tr("Choose…")), QPushButton(tr("Clear")), QPushButton(tr("Create sample…"))
        pick.clicked.connect(lambda: self.set_template(QFileDialog.getOpenFileName(
            self, tr("Choose a template"), str(Path(self.tpl.text()).parent) if self.tpl.text() else "", tr("HTML template (*.html *.htm)"))[0]))
        clear.clicked.connect(lambda: self.set_template(""))
        sample.clicked.connect(self.create_sample)
        sample.setToolTip(tr("Save a ready-made template to start from: it explains the placeholders"))
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        for w_ in (self.tpl, pick, clear, sample):
            rl.addWidget(w_, 1 if w_ is self.tpl else 0)
        self.msg = QLabel(textFormat=Qt.PlainText)
        theme.mark(self.msg)
        form = QFormLayout()
        form.addRow(tr("Report"), self.kind)
        form.addRow(tr("Only"), self.entity)
        form.addRow(tr("Font"), self.font_)
        form.addRow(tr("Font size"), self.size)
        form.addRow(tr("Header colour"), self.header)
        form.addRow(tr("Template (PDF and HTML)"), row)
        form.addRow(self.colors)
        form.addRow(self.borders)
        self.open_after = QCheckBox(tr("Open the file after saving"))  # the quickest preview there is: the real result
        self.open_after.setChecked(True)
        form.addRow(self.open_after)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Close)
        box.accepted.connect(self.export)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.msg)
        lay.addWidget(box)
        self.kind.currentIndexChanged.connect(lambda _: self._fill(self.kind.currentData()))
        self._fill(self.kind.currentData())

        if self.prefs and (saved := self.prefs.value("export_template", "")):
            if Path(saved).is_file():
                self.tpl.setText(saved)
            else:
                self.prefs.remove("export_template")  # the file is gone: back to the built-in look

    def set_template(self, path: str) -> bool:
        """Use (and remember) a template file; "" clears it. False, with the reason shown, when it cannot work."""
        if path:
            try:
                template.load(path)
            except template.TemplateError as e:
                self.msg.setText(str(e))
                return False
        self.msg.clear()
        self.tpl.setText(path)
        if self.prefs:
            self.prefs.setValue("export_template", path) if path else self.prefs.remove("export_template")
        return True

    def create_sample(self):
        path = QFileDialog.getSaveFileName(self, tr("Save sample template"), "template.html", tr("HTML template (*.html *.htm)"))[0]
        if path:
            try:
                Path(path).write_text(template.SAMPLE, encoding="utf-8")
            except OSError as e:
                return self.msg.setText(str(e))
            self.set_template(path)

    def _fill(self, kind: str):
        what = reports.REPORTS[kind][1]
        rows = {"eps": [(e.id, e.name) for e in self.doc.eps.values()],
                "teachers": [(t.id, t.name) for t in self.doc.teachers.values()],
                "rooms": [(r.id, r.name) for r in self.doc.rooms.values()]}.get(what, [])
        self.entity.clear()
        self.entity.setEnabled(bool(what))
        self.entity.addItem(tr("All") if what else "—", None)
        for id_, name in rows:
            self.entity.addItem(name, id_)
        if what == "eps" and self.ep_id is not None:  # default to the class on screen
            self.entity.setCurrentIndex(max(self.entity.findData(self.ep_id), 0))

    def _header(self, c: str):
        if QColor(c).isValid() and c != "#000000":  # a cancelled colour dialog returns black
            self.header.setText(c)
            self.header.setStyleSheet(f"background: {c}")

    def style(self) -> Style:
        font = self.font_.currentFont().family() if self.font_.currentIndex() >= 0 else ""
        return Style(font, self.size.value(), self.header.text(), self.colors.isChecked(), self.borders.isChecked(),
                     self.tpl.text())

    def export(self, path: str | None = None):
        pages = reports.build(self.doc, self.kind.currentData(), self.entity.currentData())
        if not pages:
            self.msg.setText(tr("Nothing to print."))
            return
        path = path or QFileDialog.getSaveFileName(self, tr("Save report"), "timetable.pdf", FORMATS)[0]
        if path:
            try:
                write(pages, path, self.style(), {"institution": self.doc.institution, "year": self.doc.year})
            except (template.TemplateError, OSError) as e:  # a template edited since it was chosen, or an unwritable place
                return self.msg.setText(str(e))
            self.saved = path
            self.accept()
