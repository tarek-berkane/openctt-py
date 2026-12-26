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
from urllib.parse import unquote

from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QTextDocument

from octt.reports import Page, to_html
from octt.ui.language import text_font

DPI, MARGIN_MM = 300, 12
SVG, XLINK = "http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"
RASTER = {b"\x89PNG\r\n": "PNG", b"\xff\xd8\xff": "JPG", b"GIF8": "GIF", b"BM": "BMP", b"RIFF": "WEBP"}  # formats that cannot name other files


def _raster(data: bytes) -> QImage:
    """The picture, read as the format its first bytes announce and as no other; a null image if it is not one."""
    img = QImage()
    fmt = next((f for start, f in RASTER.items() if data.startswith(start)), None)
    if fmt:
        img.loadFromData(data, fmt)
    return img


def _svg(data: bytes) -> QImage:
    """An SVG can name other files and Qt opens them. So pictures inside it are decoded here and written back as new PNG
    data: Qt never sees an address it could read differently from us. What does not decode is taken out."""
    img = QImage()
    try:
        root = ET.fromstring(data)  # also drops a doctype and any stylesheet reference
    except (ET.ParseError, ValueError, LookupError):
        return img
    if root.tag != f"{{{SVG}}}svg":
        return img
    for parent in list(root.iter()):
        for el in list(parent):
            if not isinstance(el.tag, str) or el.tag.rpartition("}")[2] != "image":
                continue
            refs = [k for k in el.attrib if k.rpartition("}")[2] == "href"]
            inner = _raster(_data(el.attrib[refs[0]])) if len(refs) == 1 else QImage()
            if inner.isNull():
                parent.remove(el)
                continue
            del el.attrib[refs[0]]
            png = QBuffer()
            png.open(QIODevice.WriteOnly)
            inner.save(png, "PNG")
            el.set(f"{{{XLINK}}}href", "data:image/png;base64," + base64.b64encode(bytes(png.data())).decode())
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", XLINK)
    img.loadFromData(ET.tostring(root), "SVG")
    return img


def _data(uri: str) -> bytes:
    """What a base64 data: picture holds; nothing for any other reference."""
    m = re.fullmatch(r"data:image/[a-z0-9.+-]+;base64,([a-z0-9+/=\s]*)", unquote(uri.strip()), re.I)
    try:
        return base64.b64decode("".join(m[1].split()), validate=True) if m else b""
    except (binascii.Error, ValueError):
        return b""


class ClosedDocument(QTextDocument):
    """Draws only what is inside its own HTML. Export embeds the files a template may use as data: beforehand; whatever is
    still a path was refused there, and must not be opened here either."""

    def loadResource(self, kind, url):
        if kind != QTextDocument.ImageResource.value:
            return ""  # no style sheets or pages from elsewhere
        data = _data(url.toString(QUrl.FullyEncoded))  # never through super(): it draws an SVG with the files it names, and keeps it
        img = _raster(data)
        if img.isNull():
            img = _svg(data)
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
