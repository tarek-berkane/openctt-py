# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Export templates: your own HTML around the timetables (logo, letterhead, footer, CSS). No Qt.

A template is an ordinary .html file (a fragment or a whole page) with placeholders in double braces. Nothing is
evaluated: a placeholder is replaced by text, so a template from someone else cannot run anything.

  {{content}}                      all pages, each with its own title, one after the other
  {{#pages}} ... {{/pages}}        instead: this block once per page, so a header/footer repeats on every page
      inside it: {{page_title}} {{page_subtitle}} {{page_body}} {{page_no}}
  anywhere: {{title}} {{institution}} {{year}} {{date}} {{page_count}} {{lang}} {{dir}}

Images and fonts given as relative paths are looked up next to the template file and embedded in HTML output
(other file types are never read)."""
import base64
import mimetypes
import re
from dataclasses import dataclass
from html import escape
from pathlib import Path, PureWindowsPath

from octt.i18n import t as tr

DOC_KEYS = ("title", "institution", "year", "date", "page_count", "lang", "dir")
PAGE_KEYS = ("page_title", "page_subtitle", "page_body", "page_no")
BLOCK = re.compile(r"\{\{#pages\}\}(.*?)\{\{/pages\}\}", re.S)
TOKEN = re.compile(r"\{\{\s*([#/]?\w+)\s*\}\}")
MAX_ASSET = 5_000_000  # bytes; a larger image would bloat every exported file

SAMPLE = """<!doctype html>
<html dir="{{dir}}">
<head>
<meta charset="utf-8">
<title>{{title}}</title>
<style>
  /* Your own look. The PDF uses Qt's rich-text subset (no flexbox/grid); HTML export accepts everything. */
  body { color: #222; }
  h1 { font-size: 16pt; margin: 0; }
  .sub { color: #666; }
  .foot { color: #888; font-size: 8pt; margin-top: 8pt; }
</style>
</head>
<body>
{{#pages}}
  <!-- repeated for every page: a logo next to the title, then the timetable -->
  <table width="100%"><tr>
    <td width="60"><!-- <img src="logo.png" width="48"> --></td>
    <td><h1>{{institution}}</h1><div class="sub">{{year}}</div></td>
  </tr></table>
  <h2>{{page_title}}</h2>
  <p>{{page_subtitle}}</p>
  {{page_body}}
  <p class="foot">{{institution}} · {{date}} · {{page_no}} / {{page_count}}</p>
{{/pages}}
</body>
</html>
"""


class TemplateError(ValueError):
    pass


@dataclass
class Template:
    text: str
    base: Path  # relative images are looked up here

    @property
    def is_page(self) -> bool:
        return "<html" in self.text.lower() or "<body" in self.text.lower()


def check(text: str) -> None:
    """Raise TemplateError (translated) when the template cannot work."""
    OPEN, CLOSE = "{{#pages}}", "{{/pages}}"
    if text.count(OPEN) > 1 or text.count(CLOSE) > 1:
        raise TemplateError(tr("Template: {tag} may appear only once", tag=OPEN))
    if text.count(OPEN) != text.count(CLOSE) or text.find(OPEN) > text.find(CLOSE):
        raise TemplateError(tr("Template: {a} and {b} must come as a pair", a=OPEN, b=CLOSE))
    m = BLOCK.search(text)
    inside, outside = (m.group(1), text[:m.start()] + text[m.end():]) if m else ("", text)
    names_in, names_out = TOKEN.findall(inside), TOKEN.findall(outside)
    for t in names_out:
        if t in PAGE_KEYS:
            raise TemplateError(tr("Template: {tag} only works between {a} and {b}", tag="{{%s}}" % t, a=OPEN, b=CLOSE))
    if "content" in names_in:
        raise TemplateError(tr("Template: {tag} cannot be used inside {a}", tag="{{content}}", a=OPEN))
    for t in names_in + names_out:
        if t not in (*DOC_KEYS, *PAGE_KEYS, "content"):
            raise TemplateError(tr("Template: unknown placeholder {tag}", tag="{{%s}}" % t))
    if not m and "content" not in names_out:
        raise TemplateError(tr("Template needs {a} (or a {b} … {c} block): that is where the timetables go",
                               a="{{content}}", b=OPEN, c=CLOSE))


def load(path: str | Path) -> Template:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise TemplateError(tr("Cannot read the template: {why}", why=str(e))) from e
    check(text)
    return Template(text, p.parent)


def render(tpl: Template, pages: list, bodies: list[str], content: str, meta: dict) -> str:
    """pages: reports.Page list; bodies: their (restyled) HTML bodies; content: the default all-pages HTML.
    meta: institution, year, date, lang, dir (plain text; escaped here)."""
    doc = {k: escape(str(v)) for k, v in meta.items()}
    doc["title"] = pages[0].title  # titles are HTML-safe already
    doc["page_count"] = str(len(pages))

    def fill(text: str, values: dict) -> str:
        return TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text)

    m = BLOCK.search(tpl.text)
    whole = {**doc, "content": content}
    if not m:
        return fill(tpl.text, whole)
    out = []
    for i, (p, body) in enumerate(zip(pages, bodies), 1):
        part = fill(m.group(1), {**doc, "page_title": p.title, "page_subtitle": p.subtitle, "page_body": body, "page_no": str(i)})
        out.append(part if i == 1 else f"<div style='page-break-before: always'>{part}</div>")
    # each piece is filled once, and filled text is never scanned again: a name like "{{content}}" stays a name
    return fill(tpl.text[:m.start()], whole) + "".join(out) + fill(tpl.text[m.end():], whole)


_SRC = re.compile(r"""(\bsrc\s*=\s*)(["'])([^"']+)\2|(url\(\s*)(["']?)([^)"']+)\5(\s*\))""", re.I)


def inline_assets(html: str, base: Path) -> str:
    """Replace relative image/url() references by data: URIs, so the exported file does not depend on the template folder.
    Only files inside that folder are read. Call it on the template's own text, before any name is filled in."""
    root = base.resolve()

    def sub(m: re.Match) -> str:
        ref = m.group(3) or m.group(6)
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|#|//)", ref, re.I):
            return m.group(0)  # data:, http:, anchors, ...
        if ref.startswith(("/", "\\")) or PureWindowsPath(ref).drive:
            return m.group(0)  # absolute or network path: not even looked at
        try:
            f = (root / ref).resolve()
        except (OSError, ValueError):
            return m.group(0)
        if not f.is_relative_to(root):  # ../ or a link out of the template's folder
            return m.group(0)
        mime = mimetypes.guess_type(f.name)[0] or ""
        if not mime.startswith(("image/", "font/")):  # a template must not be able to pull a key file or a password list into the export
            return m.group(0)
        try:
            if not f.is_file() or f.stat().st_size > MAX_ASSET:
                return m.group(0)
            data = base64.b64encode(f.read_bytes()).decode()
        except OSError:
            return m.group(0)
        uri = f"data:{mime};base64,{data}"
        return f"{m.group(1)}{m.group(2)}{uri}{m.group(2)}" if m.group(3) else f"url({m.group(5)}{uri}{m.group(5)})"

    return _SRC.sub(sub, html)
