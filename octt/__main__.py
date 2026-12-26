# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
import os
import sys
from pathlib import Path

from octt import cli

if sys.argv[1:2] and sys.argv[1] in cli.COMMANDS:  # terminal mode: no window
    sys.exit(cli.run(sys.argv[1:]))

import signal

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from octt import recovery
from octt.demo import demo
from octt.ui import language, theme
from octt.ui.main_window import MainWindow

app = QApplication(sys.argv)
app.setApplicationName("OpenCTT")
app.setWindowIcon(QIcon(str(Path(__file__).parent / "icons" / "octt.png")))  # octt.svg is the source
prefs = QSettings("OpenCTT", "OpenCTT")
language.apply(prefs.value("language") or language.system_language())  # saved choice, else the OS language
theme.apply()
app.styleHints().colorSchemeChanged.connect(lambda *_: theme.apply())  # the desktop switched between light and dark
args = [a for a in sys.argv[1:] if not a.startswith("--")]
rdir = recovery.default_dir()
windows = [MainWindow(settings=prefs, recovery_dir=rdir)]
w = windows[0]
w.show()
recovered = False
for o in recovery.orphans(rdir):  # work of sessions that were killed, crashed or cut off by a shutdown
    win = w if not recovered else MainWindow(settings=prefs, recovery_dir=rdir)  # each further copy gets its own window
    if win.offer_recovery(o):
        if win is not w:
            windows.append(win)
            win.show()
        recovered = True
if recovered:
    pass
elif "--demo" in sys.argv:
    w.load(demo())
elif args:
    w.open(args[0])
elif w.recent() and os.path.exists(w.recent()[0]):
    w.open(w.recent()[0])  # pick up where you left off


def flush(*_):
    for win in windows:
        win.flush_recovery()


app.commitDataRequest.connect(flush)  # the desktop session is ending
for sig in (signal.SIGTERM, signal.SIGHUP):  # `kill`, a closing terminal, systemd stopping the session
    signal.signal(sig, lambda *_: (flush(), prefs.sync(), app.exit(0)))
tick = QTimer(interval=300, timeout=lambda: None)  # lets Python run its signal handlers while Qt's loop sleeps
tick.start()
sys.exit(app.exec())
