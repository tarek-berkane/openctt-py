"""The overview: its numbers, its ranking, and placing / removing from it."""
import copy

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from octt import overview
from octt.demo import demo
from octt.model import Document, Ep, Epg, Placement
from octt.rules.place import bad_slots, plan_place
from octt.rules.soft import score, total
from octt.ui import language
from octt.ui.overview import Item
from tests.fake_school import fake_school
from tests.test_window import window


def lines(t):
    return {ln.id: ln for g in t.groups for ln in g.lines}


def test_headings_share_a_faculty_only_when_the_names_do():
    assert overview.heads(["Physics — Year 1", "Physics — Year 2", "Law — Year 1", "Grade 5"]) == {
        "Physics — Year 1": "Physics", "Physics — Year 2": "Physics", "Law — Year 1": "Law — Year 1", "Grade 5": "Grade 5"}
    d = Document(epgs={1: Epg(1, "Law — Y1"), 2: Epg(2, "Law — Y2")}, eps={1: Ep(1, "A", 1), 2: Ep(2, "A", 2)})
    g, = overview.table(d, "class").groups
    assert g.name == "Law" and [ln.name for ln in g.lines] == ["Law — Y1 · A", "Law — Y2 · A"]  # two classes "A" stay distinct


def test_lines_count_lessons_gaps_free_rooms_and_conflicts():
    d = demo()
    d.placements[:] = [Placement(1, 0, 0, 1), Placement(1, 3, 0, 1)]
    t = overview.table(d, "class")
    ln = lines(t)[1]
    assert ln.gaps == {(1, 0), (2, 0)} and (ln.want, ln.left) == (5, 3) and ln.todo == [(1, 1), (2, 2)] and not t.clashes
    assert t.free_rooms[0, 0] == 1 and t.free_rooms[1, 0] == 2
    d.eps[1].blocked.add((1, 0))
    assert lines(overview.table(d, "class"))[1].gaps == {(2, 0)}  # a period nobody can use is not a gap
    d.placements.append(Placement(3, 0, 0, 2))  # Ada in 5A and 5B at once
    t = overview.table(d, "teacher")
    assert lines(t)[1].clash and {(1, 0, 0), (3, 0, 0)} <= t.clashes
    d.teachers[1].name = " "  # unsound data: the hard rules are not run on it
    assert overview.table(d, "class").clashes == set()


def test_options_agree_with_the_real_rules_and_the_real_score():
    d = fake_school(40)
    todo = [c for c in d.courses if d.unallocated(c) > 0]
    held = [c for c in todo if d.courses[c].hold_together]
    base = total(score(d))
    for cid in [*todo[:4], *held[:2]]:
        opts = overview.options(d, cid)
        assert {s for s, o in opts.items() if o.why} == set(bad_slots(d, cid, None))
        assert all(o.letter in "TCR" and bool(o.letter) == bool(o.why) for o in opts.values())
        for (t, day), o in opts.items():
            if not o.why:
                full = copy.copy(d)
                full.placements = d.placements + plan_place(d, cid, t, day)[1]
                assert abs(total(score(full)) - base - o.cost) < 1e-9
        ranked = sorted((o.rank, o.cost) for o in opts.values() if o.rank)
        cheapest = min((o.cost for o in opts.values() if not o.why), default=None)
        assert not ranked or ranked[0] == (1, cheapest) and [c for _, c in ranked] == sorted(c for _, c in ranked)


def test_each_letter_names_what_is_in_the_way():
    d = demo()
    d.placements[:] = [Placement(1, 0, 0, 1)]  # Ada teaches 5A, first period
    assert overview.options(d, 3)[0, 0].letter == "T"
    assert overview.options(d, 2)[0, 0].letter == "C"
    d.rooms[1].blocked.add((2, 2))
    assert overview.options(d, 3)[2, 2].letter == "R"  # the lab is too small for 5B


def spot(w, kind):
    """Viewport position of the first drawn item of that kind in the picked row."""
    g = w.overview.grid
    i = next(i for i, r in enumerate(g.rows) if isinstance(r, overview.Line) and r.id == g.row)
    y = g.head_h + i * g.row_h - g.verticalScrollBar().value()
    it = next(x for x in g.items(g.rows[i]) if x.kind == kind)
    return g._item_rect(it, y).center().toPoint(), it


def click(w, pos):
    QTest.mouseClick(w.overview.grid.viewport(), Qt.LeftButton, Qt.NoModifier, pos)


def test_place_from_the_overview_and_undo():
    w = window(demo())
    w.overview_act.trigger()
    g = w.overview.grid
    assert w.in_overview and g.kind == "class" and g.row == 1 and g.armed == 1  # starts where the timetable was
    pos, it = spot(w, "best")
    assert it.text == "1" or it.text in "23"
    click(w, pos)
    assert (w.doc.placements[-1].course_id, (w.doc.placements[-1].term, w.doc.placements[-1].day)) == (1, it.slot)
    assert w.status_btns["place"].text() == "2/8 placed" and g.armed == 1  # one more to go: stays picked
    QTest.keyClick(g, Qt.Key_1)
    assert len(w.doc.placements) == 3 and g.armed is None  # that was the last one
    w.undo.undo()
    w.undo.undo()
    assert len(w.doc.placements) == 1 and lines(g.table)[1].left == 4


def test_taking_a_lesson_off_shows_where_else_it_fits():
    w = window(demo())
    w.overview_act.trigger()
    g = w.overview.grid
    pos, it = spot(w, "same")  # Math, whose teacher is the one being placed
    click(w, pos)
    assert g.lesson == (1, 0, 0) and g.armed is None and not w.overview.off.isHidden() and "Ada Lovelace" in w.overview.text.text()
    QTest.keyClick(g, Qt.Key_Delete)
    assert w.doc.placements == [] and g.lesson is None and g.armed == 1 and g.opts


def test_lock_forbids_changes_in_the_overview():
    w = window(demo())
    w.overview_act.trigger()
    w.lock_act.trigger()
    g = w.overview.grid
    assert g.armed is None and not g.opts and "locked" in w.overview.hint.text()
    g.pick_lesson((1, 0, 0), 1)
    assert w.overview.off.isHidden()
    QTest.keyClick(g, Qt.Key_Delete)
    assert len(w.doc.placements) == 1
    w.lock_act.trigger()
    g.pick_line(1)
    assert g.armed == 1


def test_a_room_open_behind_the_overview_does_not_force_that_room():
    w = window(demo())
    w.show_view(("room", 1))
    w.overview_act.trigger()
    w.overview.grid.show_kind("class", 1)
    w.overview.grid.arm(2)  # CS, 10 students: the smallest fitting room is the lab
    pos, _ = spot(w, "best")
    click(w, pos)
    assert w.doc.placements[-1].course_id == 2 and w.doc.placements[-1].room_id == 2


def test_filters_folding_day_view_and_going_back():
    w = window(fake_school(40))
    w.overview_act.trigger()
    p, g = w.overview, w.overview.grid
    p.collapse.click()
    assert g.rows and all(isinstance(r, overview.Group) for r in g.rows)
    p.expand.click()
    assert sum(isinstance(r, overview.Line) for r in g.rows) == 40
    p.filters.buttons()[1].click()
    assert all(r.left for r in g.rows if isinstance(r, overview.Line)) and len(g.rows) < 80
    p.kinds.buttons()[2].click()  # rooms have nothing to place: the filter goes back to All
    assert g.kind == "room" and g.filter == "all" and not p.filters.buttons()[1].isEnabled()
    p.kinds.buttons()[0].click()
    p.query.setText("zzz")
    assert not g.rows
    p.query.clear()
    x0, tw = g._track()
    click(w, QPoint(int(x0 + tw * 0.5), 5))
    assert g.day == 2 and g._cols() == len(w.doc.terms) and p.day.currentIndex() == 3
    p.grab()  # paints the text of the day view
    p.day.setCurrentIndex(0)
    p.day.activated.emit(0)
    assert g.day is None
    ln = next(r for r in g.rows if isinstance(r, overview.Group)).lines[0]
    g.pick_line(ln.id, reveal=True)
    p.full.click()
    assert not w.in_overview and not w.overview_act.isChecked() and w.view == ("class", ln.id)


def ctrl_click(w, row):
    g = w.overview.grid
    y = g.head_h + g.rows.index(row) * g.row_h - g.verticalScrollBar().value() + g.row_h // 2
    x = g.viewport().width() - 40 if g.isRightToLeft() else 40
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.ControlModifier, QPoint(x, y))


def shown(g):
    return {r.id for r in g.rows if isinstance(r, overview.Line)}


def test_only_the_selected_rows_show_and_the_choice_survives_leaving():
    w = window(fake_school(40))
    w.overview_act.trigger()
    p, g = w.overview, w.overview.grid
    p.expand.click()
    assert not p.only.isEnabled() and p.foot.isHidden()
    before, rows = g.row, [r for r in g.rows if isinstance(r, overview.Line)][:3]
    for r in rows:
        ctrl_click(w, next(x for x in g.rows if isinstance(x, overview.Line) and x.id == r.id))
    want = {r.id for r in rows}
    assert g.chosen["class"] == want and g.row == before and len(shown(g)) == 40  # ticking neither picks nor hides
    assert "3" in p.note.text() and "40" not in p.note.text()
    p.collapse.click()
    p.only.click()
    assert shown(g) == want and "3 of 40 shown" in p.note.text()
    p.grab()
    p.kinds.buttons()[1].click()  # teachers have their own selection
    assert not p.only.isChecked() and not p.only.isEnabled() and g.shown == g.total
    p.kinds.buttons()[0].click()
    assert p.only.isChecked() and shown(g) == want
    outside = next(i for i in w.doc.eps if i not in want)
    w.show_view(("class", outside))
    w.overview_act.trigger()
    assert shown(g) == want and g.row != outside  # what opens the overview may be hidden: then it is not picked either
    w.show_view(("class", rows[1].id))
    w.overview_act.trigger()
    assert shown(g) == want and g.row == rows[1].id
    p.clear.click()
    p.expand.click()
    assert not p.only.isChecked() and len(shown(g)) == 40 and p.foot.isHidden()


def test_a_heading_selects_its_rows_and_unticking_the_last_one_shows_all_again():
    w = window(fake_school(40))
    w.overview_act.trigger()
    p, g = w.overview, w.overview.grid
    p.collapse.click()
    head = g.rows[0]
    ctrl_click(w, head)
    assert g.chosen["class"] == {ln.id for ln in head.lines} and shown(g) == set()  # it ticks, it does not unfold
    assert g.ticked(g.rows[0]) == "all" and g.ticked(g.rows[1]) == ""
    ctrl_click(w, g.rows[0])
    assert not g.chosen["class"]
    big = next(r for r in g.rows if len(r.lines) > 1)
    g.choose(big.lines[0])
    assert g.ticked(big) == "part" and g.ticked(big.lines[0]) == "all" and g.ticked(big.lines[1]) == ""
    g.clear_chosen()
    p.expand.click()
    g.cursor = 1
    QTest.keyClick(g, Qt.Key_Space, Qt.ControlModifier)
    assert w.in_overview and g.chosen["class"] == {g.rows[1].id}
    p.only.click()
    ctrl_click(w, g.rows[1])
    assert g.shown == 40 and not g.only["class"]


def test_ctrl_click_never_places_and_a_hidden_row_cannot_be_edited_by_keys():
    d = demo()
    d.eps[2] = Ep(2, "Other", d.eps[1].epg_id)
    w = window(d)
    w.overview_act.trigger()
    g, n = w.overview.grid, len(d.placements)
    pos, _ = spot(w, "best")
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.ControlModifier, pos)
    assert len(d.placements) == n and g.chosen["class"] == {1} and g.armed == 1
    w.overview.clear.click()
    g.choose(lines(g.table)[2])
    w.overview.only.click()
    assert shown(g) == {2} and g.row is None and g.armed is None
    QTest.keyClick(g, Qt.Key_1)
    assert len(d.placements) == n
    g.choose(lines(g.table)[2])  # back to everything
    g.pick_lesson((1, 0, 0), 1)
    g.choose(lines(g.table)[1])
    assert g.lesson == (1, 0, 0)  # ticking keeps the picked lesson
    w.overview.only.click()
    assert g.lesson == (1, 0, 0) and shown(g) == {1}


def test_a_selection_is_dropped_with_the_deleted_row_and_with_the_document():
    w = window(fake_school(40))
    w.overview_act.trigger()
    g = w.overview.grid
    a, b = list(w.doc.eps)[:2]
    g.chosen["class"] = {a, b, 99999}
    g.show_only(True)
    g.reload()
    assert g.chosen["class"] == {a, b} and shown(g) == {a, b}
    w.load(fake_school(40))  # the same ids, but another timetable
    assert not g.chosen["class"] and g.shown == 40 and not w.overview.only.isChecked()


def test_the_filter_finds_the_year_a_shared_heading_leaves_out():
    d = demo()
    d.epgs[1].name = "Physics — Year 1"
    d.epgs[2] = Epg(2, "Physics — Year 2")
    d.eps[1].name = "A"
    d.eps[2] = Ep(2, "B", 2)
    w = window(d)
    w.overview_act.trigger()
    w.overview.query.setText("year 2")
    assert w.overview.grid.rows[0].name == "Physics" and shown(w.overview.grid) == {2}


def test_edit_acts_on_what_the_overview_shows_not_on_the_hidden_side_panel():
    w = window(demo())
    assert w._current() == ("ep", 1)
    w.overview_act.trigger()
    w.overview.grid.show_kind("teacher", 2)
    assert w._current() == ("teacher", 2)
    w.overview.grid.pick_lesson((1, 0, 0), 1)
    assert w._current() == ("course", 1)
    w.overview.grid.arm(None)
    w.overview.grid.row = None
    assert w._current() is None
    assert not w._zoom_acts[0].isEnabled()


def test_sub_groups_share_a_cell_and_a_free_half_can_be_picked():
    from octt.model import Course
    d = demo()
    d.courses[4] = Course(4, "Art", 1, 1, lessons=1, students=10, group="B")
    d.placements[:] = [Placement(2, 0, 0, 2)]  # CS, group A
    w = window(d)
    w.overview_act.trigger()
    g = w.overview.grid
    g.arm(4)
    here = [it for it in g.items(lines(g.table)[1]) if it.col == 0]
    assert [it.lanes for it in here] == [2, 2] and here[0].lesson == (2, 0, 0) and here[1].slot == (0, 0)
    row = next(i for i, r in enumerate(g.rows) if isinstance(r, overview.Line) and r.id == 1)
    click(w, g._item_rect(here[1], g.head_h + row * g.row_h).center().toPoint())
    assert Placement(4, 0, 0, 1) in d.placements


def test_arabic_mirrors_the_week_and_survives_a_language_switch_and_a_new_document():
    w = window(demo())
    w.overview_act.trigger()
    g = w.overview.grid
    try:
        w.set_language("ar")
        assert g.isRightToLeft() and g._r(0, 0, 10, 10).right() == g.viewport().width()
        pos, it = spot(w, "best")
        assert g.item_at(pos)[1].slot == it.slot and g.col_at(pos) == it.col
        w.overview.grab()
        assert w.overview.text.text().startswith("\u200f")  # the Latin group name must not turn the Arabic counts around
        assert w.in_overview and w.overview_act.isChecked()
        w.load(Document())
        w.overview.grab()
        assert g.rows == [] and g.row is None
    finally:
        language.apply("en")


def test_names_from_a_file_are_never_read_as_html():
    from octt.ui.theme import plain
    d = demo()
    d.eps[1].name = "<img src='/etc/x.png'>"
    w = window(d)
    w.overview_act.trigger()
    w.overview.grid.pick_line(1, reveal=True)
    assert w.overview.title.text() == d.eps[1].name
    assert w.overview.title.textFormat() == w.overview.text.textFormat() == Qt.PlainText
    assert "<img" not in plain(d.eps[1].name) and "&lt;img" in plain(d.eps[1].name)


def test_no_label_or_side_panel_tip_reads_a_name_as_html():
    from PySide6.QtWidgets import QLabel
    from octt.ui.manage import ManageDialog
    from octt.ui.solve_dialog import SolveDialog
    from octt.ui.freetime_dialog import FreeTimeDialog
    evil = '<img src="file:///x.png">'
    d = demo()
    for table in (d.epgs, d.eps, d.teachers, d.rooms, d.courses):
        for x in table.values():
            x.name = evil + str(x.id)
    d.institution = evil
    w = window(d)
    for i in range(w.tree.topLevelItemCount()):
        assert "<img" not in w.tree.topLevelItem(i).toolTip(0)
    w.manage("course")
    from PySide6.QtCore import Qt as Q
    dialogs = [w, w.manager, SolveDialog(w, d), FreeTimeDialog(w)]
    for dlg in dialogs:
        for attr in ("err", "status", "effect", "summary", "together", "title_lbl", "summary_lbl", "banner"):
            if isinstance(lbl := getattr(dlg, attr, None), QLabel):
                assert lbl.textFormat() == Q.PlainText, (type(dlg).__name__, attr)
        for lbl in dlg.findChildren(QLabel):
            assert evil not in lbl.text() or lbl.textFormat() == Q.PlainText, (type(dlg).__name__, lbl.text())
    for page in w.manager.pages.values():
        assert page.err.textFormat() == Q.PlainText


def drag(w, start, end, drop=True):
    v = w.overview.grid.viewport()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, start)
    for p in (start + QPoint(QApplication.startDragDistance() + 1, 0), end):  # the first move only starts the drag
        QApplication.sendEvent(v, QMouseEvent(QEvent.MouseMove, QPointF(p), v.mapToGlobal(QPointF(p)), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    if drop:
        QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, end)


def cell(w, slot):
    g = w.overview.grid
    i = next(i for i, r in enumerate(g.rows) if isinstance(r, overview.Line) and r.id == g.row)
    return g._item_rect(Item("x", g._col(slot)), g.head_h + i * g.row_h - g.verticalScrollBar().value()).center().toPoint()


def test_drag_moves_a_lesson_along_its_row_in_one_undo_step():
    w = window(demo())
    w.overview_act.trigger()
    g = w.overview.grid
    g.pick_line(1, reveal=True)
    drag(w, cell(w, (0, 0)), cell(w, (3, 2)))
    assert [(p.course_id, p.term, p.day) for p in w.doc.placements] == [(1, 3, 2)] and g.lesson == (1, 3, 2) and g.drag is None
    w.undo.undo()
    assert [(p.term, p.day) for p in w.doc.placements] == [(0, 0)]


def test_drag_shows_the_best_places_and_refuses_the_rest():
    d = demo()
    d.teachers[1].blocked.add((3, 2))
    w = window(d)
    w.overview_act.trigger()
    g = w.overview.grid
    g.pick_line(1, reveal=True)
    drag(w, cell(w, (0, 0)), cell(w, (3, 2)), drop=False)
    kinds = {it.kind for it in g.items(lines(g.table)[1])}
    assert g.drag == (1, 0, 0) and {"best", "no"} <= kinds and "unavailable" in w.statusBar().currentMessage()
    w.overview.grab()
    QTest.mouseRelease(g.viewport(), Qt.LeftButton, Qt.NoModifier, cell(w, (3, 2)))
    assert [(p.term, p.day) for p in d.placements] == [(0, 0)] and g.drag is None
    drag(w, cell(w, (0, 0)), cell(w, (2, 3)), drop=False)
    QTest.keyClick(g, Qt.Key_Escape)
    QTest.mouseRelease(g.viewport(), Qt.LeftButton, Qt.NoModifier, cell(w, (2, 3)))
    assert [(p.term, p.day) for p in d.placements] == [(0, 0)] and w.undo.count() == 0


def test_a_locked_lesson_or_schedule_cannot_be_dragged():
    w = window(demo())
    w.doc.placements[0].locked = True
    w.overview_act.trigger()
    g = w.overview.grid
    g.pick_line(1, reveal=True)
    drag(w, cell(w, (0, 0)), cell(w, (3, 2)))
    assert w.doc.placements[0].term == 0 and "unlock" in w.statusBar().currentMessage() and "Locked" in w.overview.text.text()
    w.doc.placements[0].locked = False
    w.lock_act.trigger()
    drag(w, cell(w, (0, 0)), cell(w, (3, 2)))
    assert w.doc.placements[0].term == 0


def test_drag_in_the_rooms_view_keeps_the_room():
    d = demo()
    d.placements[:] = [Placement(2, 0, 0, 1)]  # CS would fit the smaller lab too
    w = window(d)
    w.overview_act.trigger()
    w.overview.grid.show_kind("room", 1)
    drag(w, cell(w, (0, 0)), cell(w, (2, 1)))
    assert d.placements == [Placement(2, 2, 1, 1)]


def test_options_for_a_move_compare_with_leaving_the_lesson_where_it_is():
    d = fake_school(40)
    p = next(p for p in d.placements if not p.locked)
    base = total(score(d))
    for (t, day), o in overview.options(d, p.course_id, (p.term, p.day)).items():
        gone, new, errs = plan_place(d, p.course_id, t, day, (p.term, p.day))
        assert bool(errs) == bool(o.why)
        if not errs:
            full = copy.copy(d)
            full.placements = [q for q in d.placements if q not in gone] + new
            assert abs(total(score(full)) - base - o.cost) < 1e-9


if __name__ == "__main__":
    import os
    import sys
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
