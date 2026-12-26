"""Export templates: placeholders, repeated page block, assets, safety, dialog memory, CLI."""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog

from octt import reports, template
from octt.export import Style, write
from octt.model import Document
from octt.pdf import write_pdf
from octt.ui.report_dialog import ReportDialog
from tests.test_reports import full_demo, pages_in

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parent.parent
META = {"institution": "Lycée Test", "year": "2026"}


def tdir() -> Path:
    return Path(tempfile.mkdtemp())


def tpl_file(text: str, d: Path | None = None, name: str = "t.html") -> str:
    f = (d or tdir()) / name
    f.write_text(text, encoding="utf-8")
    return str(f)


def pages():
    return reports.build(full_demo(), "Class timetables")  # two classes = two pages


def bad(text):
    try:
        template.check(text)
    except template.TemplateError as e:
        return str(e)


def test_check_accepts_working_templates_and_explains_the_broken_ones():
    template.check("{{content}}")
    template.check("a {{ title }} b {{#pages}}{{page_body}}{{/pages}}")
    template.check(template.SAMPLE)
    assert "unknown placeholder {{x}}" in bad("{{content}}{{x}}")
    assert "needs {{content}}" in bad("no placeholders")
    assert "only works between" in bad("{{content}}{{page_body}}")
    assert "cannot be used inside" in bad("{{#pages}}{{content}}{{/pages}}")
    assert "pair" in bad("{{content}}{{#pages}}")
    assert "only once" in bad("{{#pages}}{{/pages}}{{#pages}}{{/pages}}")


def test_html_export_repeats_the_block_per_page_with_numbers_and_escapes_values():
    f, out = tpl_file("<p>{{institution}}|{{year}}|{{page_count}}</p>{{#pages}}<h3>{{page_title}}</h3>{{page_no}}/{{page_count}}{{page_body}}{{/pages}}"), tdir() / "o.html"
    write(pages(), str(out), Style(template=f), {"institution": "A & <B>", "year": "2026"})
    h = out.read_text(encoding="utf-8")
    assert "A &amp; &lt;B&gt;|2026|2" in h and "A & <B>" not in h  # values are text, never markup
    assert "1/2" in h and "2/2" in h and h.count("<h3>") == 2 and h.count("page-break-before") == 1  # the first page has no break
    assert h.startswith("<!doctype html>") and '<meta charset="utf-8">' in h and "<table" in h  # a fragment gets the page shell


def test_a_whole_page_template_keeps_its_own_css_after_ours():
    f = tpl_file("<!doctype html><html><head><title>x</title><style>h1{color:red}</style></head><body><h1>{{institution}}</h1>{{content}}</body></html>")
    out = tdir() / "o.html"
    write(pages(), str(out), Style(template=f), META)
    h = out.read_text(encoding="utf-8")
    assert h.index("border-collapse") < h.index("h1{color:red}") and '<meta charset="utf-8">' in h and h.count("<html") == 1
    assert "Lycée Test" in h and "Grade 5" in h


def test_values_are_not_expanded_a_second_time():
    f, out = tpl_file("{{#pages}}{{page_body}}{{/pages}}[{{institution}}]"), tdir() / "o.html"
    write(pages(), str(out), Style(template=f), {"institution": "{{content}}", "year": ""})
    h = out.read_text(encoding="utf-8")
    assert "[{{content}}]" in h  # a school called "{{content}}" is just a name


def test_relative_images_are_embedded_so_the_export_can_move():
    d = tdir()
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor("#c00"))
    img.save(str(d / "logo.png"))
    (d / "bg.png").write_bytes((d / "logo.png").read_bytes())
    html = ('<img src="logo.png"><img src=\'logo.png\'><img src="https://x/y.png"><img src="data:image/png;base64,AAA">'
            '<img src="missing.png"><div style="background:url(bg.png)"></div>')
    out = template.inline_assets(html, d)
    assert out.count("data:image/png;base64,iVBOR") == 3
    assert 'src="https://x/y.png"' in out and 'src="data:image/png;base64,AAA"' in out and 'src="missing.png"' in out
    (d / "secret.txt").write_text("hunter2")
    (d / "id_rsa").write_text("hunter2")
    leak = template.inline_assets('<img src="secret.txt"><img src="id_rsa"><img src="../../../../etc/passwd">', d)
    assert "base64" not in leak and "hunter2" not in leak  # only images and fonts are ever read


def test_pdf_uses_the_template_logo_and_per_page_footer():
    d = tdir()
    img = QImage(40, 40, QImage.Format_RGB32)
    img.fill(QColor("#c00"))
    img.save(str(d / "logo.png"))
    f = tpl_file(template.SAMPLE.replace("<!-- <img", "<img").replace('width="48"> -->', 'width="48">'), d)
    out = str(tdir() / "o.pdf")
    write(pages(), out, Style(template=f), META)
    raw = Path(out).read_bytes()
    assert raw[:5] == b"%PDF-" and pages_in(out) == 2  # one report page per PDF page: the block's breaks work
    assert len(re.findall(rb"/Subtype\s*/Image", raw)) >= 1
    plain = str(tdir() / "p.pdf")
    write(pages(), plain, Style(), META)
    assert pages_in(plain) == 2


def test_a_missing_or_broken_template_is_an_error_not_a_silent_fallback():
    for style in (Style(template=str(tdir() / "nope.html")), Style(template=tpl_file("no placeholders"))):
        for ext in ("html", "pdf"):
            try:
                write(pages(), str(tdir() / f"o.{ext}"), style, META)
            except template.TemplateError:
                continue
            raise AssertionError("expected TemplateError")


def test_excel_ignores_the_template():
    out = str(tdir() / "o.xlsx")
    write(pages(), out, Style(template=tpl_file("no placeholders")), META)  # would be an error for pdf/html
    assert Path(out).read_bytes()[:2] == b"PK"


def settings():
    return QSettings(str(tdir() / "p.ini"), QSettings.IniFormat)


def test_dialog_validates_remembers_and_forgets_a_vanished_template():
    d, prefs = full_demo(), settings()
    good = tpl_file("{{content}}")
    dlg = ReportDialog(None, d, settings=prefs)
    assert not dlg.set_template(tpl_file("{{nope}}")) and "unknown placeholder" in dlg.msg.text() and dlg.tpl.text() == ""
    assert dlg.set_template(good) and dlg.msg.text() == "" and dlg.style().template == good
    assert ReportDialog(None, d, settings=prefs).tpl.text() == good  # remembered
    dlg.set_template("")
    assert ReportDialog(None, d, settings=prefs).tpl.text() == ""  # cleared
    prefs.setValue("export_template", str(tdir() / "gone.html"))
    assert ReportDialog(None, d, settings=prefs).tpl.text() == "" and not prefs.value("export_template")


def test_dialog_exports_with_the_template_and_reports_a_template_that_broke_since():
    d = full_demo()
    d.institution, d.year = "Lycée Test", "2026"
    f = tpl_file("<b>{{institution}}</b>{{content}}")
    dlg = ReportDialog(None, d)
    dlg.kind.setCurrentText("Class timetables")
    dlg.set_template(f)
    out = str(tdir() / "o.html")
    dlg.export(out)
    assert dlg.saved == out and "<b>Lycée Test</b>" in Path(out).read_text(encoding="utf-8")
    Path(f).write_text("now broken")  # edited after it was chosen
    dlg2 = ReportDialog(None, d)
    dlg2.kind.setCurrentText("Class timetables")
    dlg2.tpl.setText(f)
    dlg2.export(str(tdir() / "x.html"))
    assert dlg2.saved is None and "needs {{content}}" in dlg2.msg.text()


def test_create_sample_writes_a_template_that_passes_and_selects_it():
    dlg = ReportDialog(None, Document(), settings=settings())
    target = str(tdir() / "mine.html")
    old = QFileDialog.getSaveFileName
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
    try:
        dlg.create_sample()
    finally:
        QFileDialog.getSaveFileName = old
    assert dlg.tpl.text() == target and Path(target).read_text(encoding="utf-8") == template.SAMPLE


def test_cli_export_takes_a_template_and_fails_cleanly_on_a_bad_one():
    from octt import io
    d = tdir()
    doc = full_demo()
    doc.institution = "Lycée Test"
    io.save(doc, d / "t.json")
    ok, bad_ = tpl_file("<i>{{institution}}</i>{{content}}", d), tpl_file("{{zzz}}", d, "bad.html")
    run = lambda tpl: subprocess.run([sys.executable, "-m", "octt", "export", str(d / "t.json"), str(d / "o.html"), "--template", tpl],
                                     capture_output=True, text=True, cwd=ROOT)
    p = run(ok)
    assert p.returncode == 0, p.stderr[-400:]
    assert "<i>Lycée Test</i>" in (d / "o.html").read_text(encoding="utf-8")
    p = run(bad_)
    assert p.returncode != 0 and "unknown placeholder" in p.stderr


def test_only_files_of_the_template_folder_are_embedded():
    d = tdir()
    (d / "tpl").mkdir()
    for f in (d / "private.png", d / "tpl" / "logo.png"):
        img = QImage(4, 4, QImage.Format_RGB32)
        img.fill(QColor("#0c0"))
        img.save(str(f))
    (d / "tpl" / "link.png").symlink_to(d / "private.png")
    for ref in ("../private.png", str(d / "private.png"), "link.png", "C:\\x\\y.png", "\\\\host\\share\\y.png"):
        assert "base64" not in template.inline_assets(f'<img src="{ref}">', d / "tpl"), ref
    assert "base64" in template.inline_assets('<img src="logo.png">', d / "tpl")


def test_a_name_in_the_timetable_cannot_pull_in_a_file():
    d = tdir()
    img = QImage(4, 4, QImage.Format_RGB32)
    img.fill(QColor("#0c0"))
    img.save(str(d / "logo.png"))
    out = tdir() / "o.html"
    write(pages(), str(out), Style(template=tpl_file("{{institution}}{{content}}", d)), {"institution": "url(logo.png)", "year": ""})
    h = out.read_text(encoding="utf-8")
    assert "url(logo.png)" in h and "base64" not in h


def test_exported_pages_forbid_scripts_before_anything_the_template_says():
    for text in ("<script>x</script>{{content}}", "<!-- a --><script>x</script><!-- b --><!DOCTYPE html><html><body>{{content}}</body></html>",
                 "<!--><script>x</script>--><!DOCTYPE html><html><body>{{content}}</body></html>",
                 "<!-- c --><!DOCTYPE html><script>x</script><html><head></head><body>{{content}}</body></html>",
                 "<html><head><script>x</script></head><body>{{content}}</body></html>"):
        out = tdir() / "o.html"
        write(pages(), str(out), Style(template=tpl_file(text)), META)
        h = out.read_text(encoding="utf-8")
        assert h.startswith("<!doctype html><meta") and h.index("script-src 'none'") < h.index("<script>")


def drawn_in_pdf(ref: str, base: Path) -> bool:
    """Export a template with this picture to PDF; is anything red on the page?"""
    from PySide6.QtCore import QSize
    from PySide6.QtPdf import QPdfDocument
    out = tdir() / "o.pdf"
    write_pdf(pages(), str(out), Style(template=tpl_file(f'<img src="{ref}" width="400" height="400">{{{{content}}}}', base)), META)
    doc = QPdfDocument()
    doc.load(str(out))
    img = doc.render(0, QSize(300, 420))
    at = (img.pixelColor(x, y) for x in range(0, 300, 3) for y in range(0, 420, 3))
    return any(c.alpha() > 200 and c.red() > 200 and c.green() < 60 and c.blue() < 60 for c in at)  # pictures are compressed: not exact


def test_pdf_draws_the_templates_own_pictures_and_never_opens_others():
    import base64
    d = tdir()
    (d / "tpl").mkdir()
    red = QImage(60, 60, QImage.Format_RGB32)
    red.fill(QColor("#ff0000"))
    for f in (d / "secret.png", d / "tpl" / "logo.png"):
        red.save(str(f))
    svg = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="60" height="60">%s</svg>'
    pic = '<image width="60" height="60" xlink:href="%s"/>'
    own = "data:image/png;base64," + base64.b64encode((d / "secret.png").read_bytes()).decode()
    (d / "tpl" / "shape.svg").write_text(svg % '<rect width="60" height="60" fill="#ff0000"/>')
    (d / "tpl" / "holds.svg").write_text(svg % pic % own)
    (d / "tpl" / "names.svg").write_text(svg % pic % (d / "secret.png"))
    names = base64.b64encode((d / "tpl" / "names.svg").read_bytes()).decode()
    # the same address read in two ways: a harmless start for a checker, an SVG that names a file for Qt
    tricks = ["data:,BMbase64," + names, "data:image/png,GIF8;base64," + names, "data:image/png;base64,Qk0=base64," + names,
              "data:image/svg+xml;base64," + names]
    for i, uri in enumerate(tricks):
        (d / "tpl" / f"trick{i}.svg").write_text(svg % pic % uri)
    (d / "tpl" / "two.svg").write_text(svg % (f'<image width="60" height="60" href="{own}" xlink:href="{d / "secret.png"}"/>'))
    for i in range(len(tricks)):
        assert not drawn_in_pdf(f"trick{i}.svg", d / "tpl"), tricks[i][:40]
    from octt import pdf  # whatever this Qt makes of them, it must not be handed such addresses
    for uri in tricks:
        assert pdf._raster(pdf._data(uri)).isNull(), uri[:40]
    for ext in ("jpg", "bmp", "webp"):
        assert red.save(str(d / "tpl" / f"logo.{ext}"), quality=95)
        assert drawn_in_pdf(f"logo.{ext}", d / "tpl"), ext
    for ref in ("logo.png", "shape.svg", "holds.svg", own):
        assert drawn_in_pdf(ref, d / "tpl"), ref[:60]
    for ref in (str(d / "secret.png"), f"file://{d}/secret.png", "../secret.png", "names.svg", "data:image/svg+xml;base64," + names,
                "data:image/png;base64," + names):
        assert not drawn_in_pdf(ref, d / "tpl"), ref[:60]


if __name__ == "__main__":
    import os
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
