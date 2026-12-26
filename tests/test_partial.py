"""Solving when not everything fits: the rest is placed, and what is left is explained."""
import copy

from octt import cli, io, ops
from octt.demo import demo
from octt.diagnose import Reasons, left
from octt.model import Course, Document, Ep, Epg, Placement, Room, Teacher
from octt.solver import solve, solve_many


def every(d):
    return {(t, x) for t in range(len(d.terms)) for x in range(len(d.days))}


def partial(d, **k):
    r = solve_many(d, True, 1, 5, partial=True, **k)[0]
    out = copy.deepcopy(d)
    out.placements += r.placements
    return r, out


def test_one_impossible_teacher_does_not_stop_the_others():
    d = demo()
    d.placements = []
    d.teachers[2].blocked = every(d)
    assert not solve(d, time_limit=5).ok  # without partial nothing changes
    r, out = partial(d)
    assert r.ok and [x.course_id for x in r.left] == [2] and r.left[0].fix == ("teacher", 2)
    assert d.teachers[2].name in r.left[0].why and "unavailable" in r.left[0].why and r.left[0].free == 0
    assert all(out.unallocated(c) == 0 for c in (1, 3)) and ops.audit(out) == []


def test_as_many_lessons_as_possible_are_placed():
    d = Document(days=["Mon", "Tue"], terms=["1", "2"])  # 4 periods, one teacher, 6 lessons
    d.epgs[1], d.eps[1], d.eps[2] = Epg(1, "G"), Ep(1, "A", 1), Ep(2, "B", 1)
    d.teachers[1], d.rooms[1] = Teacher(1, "T"), Room(1, "R", 30)
    d.courses[1], d.courses[2] = Course(1, "X", 1, 1, 3, 5), Course(2, "Y", 2, 1, 3, 5)
    r, out = partial(d)
    assert len(r.placements) == 4 and sum(x.n for x in r.left) == 2 and ops.audit(out) == [] and "T" in r.message


def test_the_solver_beats_a_start_that_leaves_too_much_out():
    """Two rooms, a chain of clashes: whatever the first guess, the most lessons possible end up placed."""
    d = Document(days=["Mon"], terms=["1", "2"])
    d.epgs[1] = Epg(1, "G")
    for i in (1, 2, 3):
        d.eps[i], d.teachers[i] = Ep(i, f"C{i}", 1), Teacher(i, f"T{i}")
    d.rooms[1] = Room(1, "R", 30)
    d.courses[1] = Course(1, "X", 1, 1, 1, 5)
    d.courses[2] = Course(2, "Y", 2, 2, 1, 5)
    d.courses[3] = Course(3, "Z", 3, 3, 1, 5)
    d.teachers[1].blocked, d.teachers[2].blocked = {(0, 0)}, {(1, 0)}
    r, out = partial(d)
    assert len(r.placements) == 2 and [x.n for x in r.left] == [1] and ops.audit(out) == []


def test_uneven_hold_together_courses_place_what_they_share():
    d = demo()
    d.placements = [Placement(1, 0, 0, 1)]
    d.rooms[1].capacity = 60
    d.courses[1].hold_together, d.courses[3].hold_together = [3], [1]  # 2 against 3 left
    assert solve(d, time_limit=5).status == "INVALID"
    r, out = partial(d)
    assert r.ok and out.unallocated(1) == 0 and [(x.course_id, x.n) for x in r.left] == [(3, 1)] and ops.audit(out) == []


def test_nothing_fits_at_all():
    d = demo()
    d.placements = []
    for t in d.teachers.values():
        t.blocked = every(d)
    r = solve_many(d, True, 3, 5, partial=True)
    assert len(r) == 1 and r[0].ok and r[0].placements == [] and sum(x.n for x in r[0].left) == 8


def test_complete_timetables_are_unchanged_by_partial():
    d = demo()
    a, b = solve(d, time_limit=5), partial(d)[0]
    assert a.penalty == b.penalty and b.left == [] and len(a.placements) == len(b.placements)


def test_reasons_name_the_biggest_wall_first():
    d = demo()
    d.placements = []
    d.courses[1].students = 9999
    x = Reasons(d).why(1)
    assert "9999" in x.why and x.fix == ("course", 1) and x.free == 0
    d.courses[1].students = 5
    d.teachers[1].blocked = every(d) - {(0, 0)}
    x = Reasons(d).why(1)
    assert x.free == 1 and "unavailable" in x.why and x.fix == ("teacher", 1)
    d.teachers[1].blocked = set()
    assert Reasons(d).why(1).why == "" and [y.course_id for y in left(d)][0] in (1, 3)


def test_cli_partial_saves_what_fits_and_fails_loudly():
    import contextlib
    import io as sio
    import tempfile
    d = demo()
    d.teachers[2].blocked = every(d)
    f = tempfile.mkdtemp() + "/x.json"
    io.save(d, f)
    err = sio.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(sio.StringIO()):
        assert cli.run(["solve", f, "--time", "5"]) == 1 and len(io.load(f).placements) == 1  # as before: file untouched
        assert cli.run(["solve", f, "--time", "5", "--partial"]) == 1
    assert len(io.load(f).placements) == 6 and "not placed: CS" in err.getvalue()


def test_dialog_lists_what_is_left_and_opens_the_culprit():
    from octt.ui.solve_dialog import SolveDialog
    from tests.test_window import patch, window
    from octt.ui.dialogs import EditDialog
    d = demo()
    d.teachers[2].blocked = every(d)
    w = window(d)
    dlg = SolveDialog(w, w.doc)
    dlg._done(solve_many(w.doc, True, 1, 5, partial=True))
    assert dlg.tabs.currentWidget() is dlg.left_page and dlg.left_table.rowCount() == 1 and "could not be placed" in dlg.status.text()
    assert dlg.apply.isEnabled() and w.doc.teachers[2].name in dlg.fix_btn.text()

    def free_them(box):
        box.entity = copy.deepcopy(w.doc.teachers[2])
        box.entity.blocked = set()
        return 1

    undo = patch(EditDialog, "exec", free_them)
    try:
        dlg.fix_btn.click()
    finally:
        undo()
    assert w.doc.teachers[2].blocked == set() and dlg.doc.teachers[2].blocked == set()
    assert not dlg.results and not dlg.apply.isEnabled() and "again" in dlg.status.text()
    dlg._done(solve_many(dlg.doc, True, 1, 5, partial=True))
    assert not dlg.tabs.isTabVisible(dlg.tabs.indexOf(dlg.left_page)) and dlg.apply.isEnabled()


def test_the_first_timetable_is_picked_in_arabic_too():
    from octt.ui import language
    from octt.ui.solve_dialog import SolveDialog
    from tests.test_window import window
    d = demo()
    d.teachers[2].blocked = every(d)
    w = window(d)
    try:
        w.set_language("ar")
        dlg = SolveDialog(w, w.doc)
        dlg._done(solve_many(w.doc, True, 1, 5, partial=True))
        assert dlg.apply.isEnabled() and dlg.tabs.currentWidget() is dlg.left_page and dlg.fix_btn.isEnabled()
    finally:
        language.apply("en")


def test_applying_an_incomplete_timetable_opens_the_list_with_reasons():
    from octt.ui.solve_dialog import SolveDialog
    from tests.test_window import patch, window
    d = demo()
    d.teachers[2].blocked = every(d)
    w = window(d)

    def run(dlg):
        dlg._done(solve_many(dlg.doc, True, 1, 5, partial=True))
        return 1

    undo = patch(SolveDialog, "exec", run)
    try:
        w.solve()
    finally:
        undo()
    assert w.problems.isVisible() and w.problems.kind == "place" and "unavailable" in w.problems.shown[0].detail
    assert w.status_btns["place"].text() == "6/8 placed"


if __name__ == "__main__":
    import os
    import sys
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
