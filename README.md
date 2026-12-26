# OpenCTT

A desktop course timetabler for schools and universities, rewritten in Python/PySide6 from the C# original (Ivan Ćurak, GPL v2+; see [OPENCTT_SPEC.md](OPENCTT_SPEC.md)).

Define teachers, rooms, classes and courses; place lessons by drag-and-drop with live hard-constraint highlighting, or let the solver (OR-Tools CP-SAT) fill the grid while minimising weighted soft-constraint penalties. Export reports as PDF, HTML or XLSX. UI languages: English, French, Arabic.

## Quick start

```bash
make setup                     # creates .venv, installs PySide6 + ortools
make run                       # start the GUI
make open FILE=my.json         # open a file (.json, or an original .octt XML)
make dev                       # demo timetable, auto-restarts on source change (needs inotifywait)
make install                   # symlink `octt` into ~/.local/bin
```

Try it on `examples/example_school.json`.

## When not everything fits

The solver places every lesson it can and lists the rest under **Not placed**, each with its reason (a teacher unavailable all week, no room big enough…) and a button that opens the teacher, class or course to change.

**Room types**: give a room a type (Lab, Gym, Lecture hall… any word) and a course the type it needs. A course without a type gets an ordinary room, and a special one only when no ordinary room is free and big enough. To set many at once: **Data ▸ Manage data**, select the rows, *Set room type…*.

## Overview

**View ▸ Overview** (F7) shows every class, teacher or room of the week on one screen, one per line. Pick a class to see where its next lesson fits (1, 2, 3 = best places), click a day to read the lessons of that day, double-click a line to open its full timetable. Colour marks what needs attention (conflicts, gaps), not subjects. Groups named `Physics — Year 1` and `Physics — Year 2` are gathered under `Physics`. Drag a lesson along its row to move it. To see only some rows, Ctrl+click them (or a heading, for all its rows) and press **Only selected**; hidden rows still keep their teachers and rooms busy.

## Crash recovery

Unsaved changes are copied to `~/.local/share/OpenCTT/recovery/` about a second after each edit (and when the system shuts down or the app is sent SIGTERM). Saving or closing normally deletes the copy. After a crash, kill or power loss the next start offers to recover it. The undo history is not kept, and a file changed on disk since the copy was made is flagged before you overwrite it.

## Export templates

In the Export dialog (PDF and HTML) pick your own `.html` template, or press **Create sample…** for one to start from. It is plain HTML with placeholders: `{{content}}` (all pages) or a `{{#pages}} … {{/pages}}` block repeated per page, with `{{page_title}} {{page_body}} {{page_no}}`, and `{{institution}} {{year}} {{date}} {{title}} {{page_count}}` anywhere. Nothing is executed. Relative images (a logo) are looked up next to the template and embedded in HTML output. The PDF uses Qt's rich-text subset of CSS, so no flexbox or grid there. The choice is remembered; `octt export … --template FILE` does the same from the terminal. Excel export ignores templates.

## Command line

`octt <command> FILE` (or `python -m octt ...`) runs without a window:

| Command | Does |
|---|---|
| `info` | counts, problems, soft penalty |
| `check` | list hard-constraint problems; exit 1 if any |
| `solve [-o OUT] [--scratch] [--time 20] [--partial]` | solve and save; `--scratch` discards unlocked lessons first; `--partial` saves what fits, lists the rest and exits with 1 |
| `convert FILE OUT` | any supported file → JSON |
| `export FILE OUT [--kind class\|teacher\|room\|master] [--entity ID] [--lang en\|fr\|ar]` | report; format from the OUT extension (`.pdf` `.html` `.xlsx`) |
| `set FILE [KEY=N \| w.KEY=N]` | change soft-constraint limits/weights; no pairs lists them |

Locked placements are never moved by the solver.

## Layout

```
octt/model/    document model        octt/rules/   hard + soft constraints
octt/solver.py CP-SAT solver         octt/ops.py   edit operations, audit
octt/ui/       Qt windows/dialogs    octt/reports.py, pdf.py, export.py
octt/locales/  fr, ar strings        tests/        plain-function tests
```

## Development

```bash
make test    # all tests, headless (QT_QPA_PLATFORM=offscreen), no pytest needed
make i18n    # missing / unused / broken translations
make build   # single executable via Nuitka -> dist/octt (needs gcc + patchelf)
```

## License

GPL v2 or later, inherited from the original OpenCTT. Bundled fonts: Inter (OFL), Cairo.
