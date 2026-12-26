# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""HTML pages -> PDF through Qt's text engine (no extra dependency).

QTextDocument.print_ ends up with ~20 mm of unexplained extra margin on QPdfWriter, so pages are
painted by hand: the document is laid out in device pixels and each page is a clipped drawContents().
"""
import base64
import binascii
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote_to_bytes

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QTextDocument

from octt.reports import Page, to_html
from octt.ui.language import text_font

DPI, MARGIN_MM = 300, 12
SVG, XLINK = "http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"
RASTER = (b"\x89PNG\r\n", b"\xff\xd8\xff", b"GIF8", b"BM", b"RIFF")  # picture formats that cannot point at other files


def _own_picture(data: bytes) -> bytes | None:
    """The picture as it may be drawn, None if it may not. An SVG can name other files and Qt opens them: those parts go."""
    if data.startswith(RASTER):
        return data
    try:
        root = ET.fromstring(data)  # also drops a doctype and any stylesheet reference
    except (ET.ParseError, ValueError, LookupError):
        return None
    for parent in list(root.iter()):
        for el in list(parent):
            if isinstance(el.tag, str) and el.tag.rpartition("}")[2] == "image" and not all(
                    _data(v).startswith(RASTER) for k, v in el.attrib.items() if k.rpartition("}")[2] == "href"):
                parent.remove(el)
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", XLINK)
    return ET.tostring(root)


def _data(uri: str) -> bytes:
    """What a data: URI holds; nothing for any other reference."""
    m = re.match(r"\s*data:([^,]*),(.*)", uri, re.S | re.I)
    if not m:
        return b""
    try:
        data = unquote_to_bytes(m[2])
        return base64.b64decode(data) if m[1].lower().endswith(";base64") else data
    except (binascii.Error, ValueError):
        return b""


class ClosedDocument(QTextDocument):
    """Draws only what is inside its own HTML. Export embeds the files a template may use as data: beforehand; whatever is
    still a path was refused there, and must not be opened here either."""

    def loadResource(self, kind, url):
        if kind != QTextDocument.ImageResource.value:
            return ""  # no style sheets or pages from elsewhere
        img = QImage()  # never through super(): it draws an SVG, files it names included, and keeps the result
        if own := _own_picture(_data(url.toString(QUrl.FullyEncoded))):
            img.loadFromData(own)
        if img.isNull():
            img = QImage(1, 1, QImage.Format_ARGB32)  # not "nothing": then Qt would open the path itself
            img.fill(0)
        return img


def write_pdf(pages: list[Page], path: str, st=None, meta: dict | None = None) -> None:
    """All pages share one orientation (taken from the first); every report kind is uniform."""
    if not pages:
        raise ValueError("nothing to print")
    from octt.export import Style, compose, restyle  # late: export imports this module lazily
    st = st or Style()
    w = QPdfWriter(path)
    w.setResolution(DPI)
    w.setPageLayout(QPageLayout(QPageSize(QPageSize.A4),
                                QPageLayout.Landscape if pages[0].landscape else QPageLayout.Portrait,
                                QMarginsF(*[MARGIN_MM] * 4), QPageLayout.Millimeter))
    area = w.pageLayout().paintRectPixels(DPI)
    W, H = float(area.width()), float(area.height())
    doc = ClosedDocument()
    doc.documentLayout().setPaintDevice(w)  # lay out in device pixels, fonts at 300 dpi
    font = text_font(st.size or 8)
    if st.font:
        font.setFamily(st.font)
    doc.setDefaultFont(font)
    doc.setPageSize(QSizeF(W, H))
    made = compose(pages, st, meta)  # the user's template, if any (raises TemplateError when it is wrong)
    doc.setHtml(made[0] if made else restyle("".join(to_html(p, i == 0) for i, p in enumerate(pages)), st))
    painter = QPainter(w)
    n = doc.pageCount()
    for i in range(n):
        if i:
            w.newPage()
        painter.save()
        painter.translate(0, -i * H)
        doc.drawContents(painter, QRectF(0, i * H, W, H))
        painter.restore()
        painter.setFont(text_font(7))
        painter.drawText(QRectF(0, H + 20, W, 80), Qt.AlignRight, f"{i + 1} / {n}")
    painter.end()
