"""Side-panel filter and click-to-place (the keyboard/mouse alternative to dragging)."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from octt.demo import demo
from octt.ui.main_window import LEFT, NAME
from tests.test_window import cell_pos, pick_class, window


def shown(w):
    out = []
    for lst in (w.teachers, w.rooms):
        out += [lst.item(i).data(mw_name()) for i in range(lst.count()) if not lst.item(i).isHidden()]
    return out


def mw_name():
    return NAME


def tree_shown(w):
    out, stack = [], [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
    while stack:
        n = stack.pop()
        if not n.isHidden():
            out.append(n.data(0, mw_name()))
            stack += [n.child(i) for i in range(n.childCount())]
    return out


def test_filter_narrows_teachers_rooms_and_tree_and_clears():
    w = window(demo())
    all_t = shown(w)
    w.filter.setText("ada")
    assert shown(w) == [n for n in all_t if "ada" in n.lower()] and len(shown(w)) < len(all_t)
    w.filter.setText("5b")
    assert any("5B" in n for n in tree_shown(w)) and not any("5A" in n for n in tree_shown(w))
    w.filter.clear()
    assert shown(w) == all_t and all(not w.tree.topLevelItem(i).isHidden() for i in range(w.tree.topLevelItemCount()))


def test_only_with_lessons_to_place_hides_finished_items_but_not_rooms():
    w = window(demo())
    n_rooms = w.rooms.count()
    w.only_left.setChecked(True)
    assert all(not w.rooms.item(i).isHidden() for i in range(n_rooms))
    assert all(w.teachers.item(i).isHidden() == (w.teachers.item(i).data(LEFT) <= 0) for i in range(w.teachers.count()))
    w.only_left.setChecked(False)
    assert not any(w.teachers.item(i).isHidden() for i in range(w.teachers.count()))


def test_picking_a_lesson_arms_the_grid_and_a_click_places_it():
    w = window(demo())
    pick_class(w, 2)
    assert not w.grid.armed
    w.todo.setCurrentRow(0)
    cid = w.todo.item(0).data(Qt.UserRole)
    assert w.grid.armed and w.grid.dnd.block.course_id == cid
    good = next((r, c) for r in range(w.grid.rowCount()) for c in range(w.grid.columnCount()) if (r, c) not in w.grid.bad)
    before = len(w.doc.placements)
    QTest.mouseClick(w.grid.viewport(), Qt.LeftButton, Qt.NoModifier, cell_pos(w.grid, *good).toPoint())
    assert len(w.doc.placements) == before + 1
    assert w.doc.placements[-1].course_id == cid and (w.doc.placements[-1].term, w.doc.placements[-1].day) == good
    if w.doc.unallocated(cid) > 0:  # a course with more lessons stays armed for the next one
        assert w.grid.armed and w.grid.dnd.block.course_id == cid
    w.undo.undo()
    assert len(w.doc.placements) == before and not w.grid.armed


def test_clicking_a_refused_cell_explains_and_places_nothing_and_esc_disarms():
    w = window(demo())
    pick_class(w, 2)
    w.todo.setCurrentRow(0)
    bad = next(iter(w.grid.bad))
    seen = []
    w.grid.hint.connect(seen.append)
    before = len(w.doc.placements)
    QTest.mouseClick(w.grid.viewport(), Qt.LeftButton, Qt.NoModifier, cell_pos(w.grid, *bad).toPoint())
    assert len(w.doc.placements) == before and seen and seen[-1]
    w.grid.setFocus()
    QTest.keyClick(w.grid, Qt.Key_Escape)
    assert not w.grid.armed and w.todo.currentRow() == -1


def test_locked_schedule_does_not_arm():
    w = window(demo())
    pick_class(w, 2)
    w.todo.setCurrentRow(0)
    assert w.grid.armed
    w.lock_act.trigger()  # locking disarms
    assert not w.grid.armed
    w.todo.setCurrentRow(1)
    assert not w.grid.armed


def test_help_lists_the_real_shortcuts_and_settings_explain_each_row():
    from octt.ui.dialogs import SETTINGS_HELP, SETTINGS_ROWS
    assert set(SETTINGS_HELP) == set(SETTINGS_ROWS)  # every setting says in words what it does
    w = window(demo())
    keys = dict(w.shortcuts())
    assert keys["Solve automatically"] == "F5" and keys["Find free time"].endswith("F") and "Ctrl" in keys["Filter the side panel"]
    assert any("About OpenCTT" in a.text() for a in w.menuBar().actions()[-1].menu().actions())


def test_problems_panel_lists_unplaced_then_penalties_and_a_click_opens_the_timetable():
    from PySide6.QtCore import QCoreApplication
    w = window(demo())
    w.problems.show()
    rows = w.problems.rows
    assert rows and rows[0].issue == "Not placed" and w.problems.table.rowCount() == len(rows)
    target = next(r for r in rows if r.view and r.view != w.view)
    jumped = []
    w.problems.jump.connect(jumped.append)
    w.problems._go(rows.index(target))
    assert jumped == [target.view]
    w.show_view(target.view)
    assert w.view == target.view
    # placing everything leaves no "Not placed" rows, and an unchanged list is not rebuilt
    from octt import solver
    res = solver.solve_many(w.doc, True, 1, 5)[0]
    w.undo.push(mw_edit(w, res))
    assert all(r.issue != "Not placed" for r in w.problems.rows)


def test_status_bar_counts_match_the_lists_they_open():
    from octt.model import Document, Placement
    w = window(demo())
    btn = w.status_btns
    assert btn["place"].text() == "1/8 placed" and btn["conflict"].text() == "0 conflict(s)"
    btn["place"].click()
    assert w.problems.isVisible() and w.problems.kind == "place" and "(7)" in w.problems.bar.tabText(1)
    assert w.problems.shown and all(r.kind == "place" for r in w.problems.shown)
    assert sum(w.doc.unallocated(c) for c in w.doc.courses) == 7
    btn["conflict"].click()  # another count: switches the list, does not close the panel
    assert w.problems.isVisible() and not w.problems.shown and w.problems.empty.isVisible()
    btn["conflict"].click()
    assert not w.problems.isVisible()
    # a file edited by hand: one teacher in two classes at once was never shown before
    w.doc.placements.append(Placement(3, 0, 0, 2))
    w.placements_changed()
    n = int(btn["conflict"].text().split()[0])
    btn["conflict"].click()
    assert n == len(w.problems.shown) == 2 and all(r.issue == "Conflict" and r.view for r in w.problems.shown)
    assert any("already teaching" in r.detail for r in w.problems.shown)
    assert window(Document()).status_btns["place"].text() == "No lessons yet"  # not "0 ✓"


def test_finishing_the_timetable_reads_as_progress():
    from octt import solver
    from octt.ui.solve_dialog import SolveDialog
    w = window(demo())
    dlg = SolveDialog(w, w.doc)
    dlg._found(solver.solve_many(w.doc, True, 1, 5)[0])
    assert "8 of 8 lessons placed" in dlg.effect.text() and "→" not in dlg.effect.text()
    w.undo.push(mw_edit(w, dlg.result))
    assert w.status_btns["place"].text() == "8/8 placed ✓"
    again = SolveDialog(w, w.doc)  # nothing left to place: now before and after do compare
    again._found(solver.solve_many(w.doc, False, 1, 5)[0])
    assert "→" in again.effect.text()


def test_the_pick_a_green_cell_hint_goes_away_with_the_picked_lesson():
    w = window(demo())
    pick_class(w, 2)
    msg = w.statusBar().currentMessage
    w.todo.setCurrentRow(0)
    assert "green cell" in msg()
    w.todo.setCurrentRow(-1)
    assert not w.grid.armed and msg() == ""
    w.todo.setCurrentRow(0)
    pick_class(w, 1)  # another timetable disarms too
    assert not w.grid.armed and msg() == ""
    w.todo.setCurrentRow(0)
    w.statusBar().showMessage("Saved x")
    w.todo.setCurrentRow(-1)
    assert msg() == "Saved x"  # someone else's message is left alone


def test_delete_takes_off_the_clicked_lesson_of_a_shared_cell():
    from PySide6.QtCore import QPoint
    from octt.model import Course, Placement
    for clicked in (0, 1):
        d = demo()
        d.courses[4] = Course(4, "Art", 1, 1, lessons=1, students=10, group="B")
        d.placements[:] = [Placement(2, 0, 0, 2), Placement(4, 0, 0, 1)]
        w = window(d)
        pick_class(w, 1)
        r = w.grid.visualRect(w.grid.model().index(0, 0))
        pos = QPoint(r.center().x(), r.top() + 8 if clicked == 0 else r.bottom() - 8)
        want = w.grid.block_at(pos)[2].course_id
        QTest.mouseClick(w.grid.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        assert w.grid.current_block().course_id == want
        QTest.keyClick(w.grid, Qt.Key_Delete)
        assert [p.course_id for p in d.placements] == [({2, 4} - {want}).pop()]


def test_muted_text_is_readable_in_light_and_dark():
    from PySide6.QtGui import QColor, QPalette
    from octt.ui import theme
    for bg, base, fg in (("#3d3d3d", "#3d3d3d", "#dfdfdf"), ("#efefef", "#ffffff", "#000000"), ("#202020", "#101010", "#ffffff")):
        pal = QPalette()
        for role, c in ((QPalette.Window, bg), (QPalette.Base, base), (QPalette.WindowText, fg)):
            pal.setColor(role, QColor(c))
        c = theme.muted_color(pal)
        assert min(theme.contrast(c, QColor(bg)), theme.contrast(c, QColor(base))) >= 4.5 and c != QColor(fg)


def mw_edit(w, res):
    from octt.commands import PlacementEdit
    return PlacementEdit(w.doc, list(res.removes), res.placements, "x", w.placements_changed)


def test_filter_is_cleared_when_jumping_to_a_hidden_timetable():
    w = window(demo())
    w.filter.setText("zzz-nothing")
    w.show_view(("teacher", 1))
    assert w.filter.text() == "" and not w.teachers.item(0).isHidden()


def test_solve_effect_counts_new_removed_and_unchanged_and_applies_as_one_undo_step():
    from octt import solver
    from octt.ui.solve_dialog import effect
    w = window(demo())
    d = w.doc
    placed = len(d.placements)
    res = solver.solve_many(d, True, 1, 5)[0]
    assert effect(d, res) == (len(res.placements), 0, placed)  # keeping lessons: only additions
    scratch = solver.solve_many(d, False, 1, 5)[0]
    new, gone, kept = effect(d, scratch)
    assert new - gone == sum(d.unallocated(c) for c in d.courses) and kept + gone == placed  # re-placed in the same slot = kept
    depth = w.undo.count()
    w.undo.push(mw_edit(w, res))
    assert w.undo.count() == depth + 1 and not any(w.doc.unallocated(c) for c in w.doc.courses)
    w.undo.undo()  # one step takes the whole solution back
    assert len(w.doc.placements) == placed


def test_zoom_steps_persist_and_scale_the_grid_text():
    w = window(demo())
    base_min = w.grid.verticalHeader().minimumSectionSize()
    w.zoom_by(1)
    assert w.grid.zoom > 1 and w.grid.verticalHeader().minimumSectionSize() > base_min
    assert float(w.prefs.value("zoom")) == w.grid.zoom
    for _ in range(20):
        w.zoom_by(1)
    assert w.grid.zoom == w.grid.ZOOMS[-1]  # clamped
    w.grid.zoom_step.emit(-1)
    assert w.grid.zoom < w.grid.ZOOMS[-1]
    w.set_zoom(1.0)
    assert w.grid.zoom == 1.0
    w2 = window(demo())  # same prefs file would restore it; here a fresh one starts at 100%
    assert w2.grid.zoom == 1.0
    w.set_zoom(1.5)
    w.restore_geometry()
    assert w.grid.zoom == 1.5


def test_toolbar_has_find_free_time_and_view_menu_has_zoom_and_problems():
    w = window(demo())
    assert w.toolbar.widgetForAction(next(a for a in w._actions if "free time" in a.text())) is not None
    menus = {a.text().replace("&", ""): a.menu() for a in w.menuBar().actions()}
    view = [a.text().replace("&", "") for a in menus["View"].actions()]
    assert "Zoom in" in view and any("Problems" in v for v in view)


def test_error_colour_follows_the_theme_and_valid_cells_carry_a_tick():
    from PySide6.QtGui import QColor, QPalette
    from octt.ui import theme
    app = QApplication.instance()
    old = app.palette()
    try:
        pal = QPalette(old)
        pal.setColor(QPalette.Window, QColor("#202020"))
        app.setPalette(pal)
        assert theme.is_dark() and theme.contrast(QColor(theme.error_color()), QColor("#4b4b4b")) >= 4.5
        pal.setColor(QPalette.Window, QColor("#f0f0f0"))
        app.setPalette(pal)
        assert not theme.is_dark() and theme.error_color() == "#b00020"
    finally:
        app.setPalette(old)
    w = window(demo())
    pick_class(w, 2)
    w.todo.setCurrentRow(0)
    ok = next((r, c) for r in range(w.grid.rowCount()) for c in range(w.grid.columnCount()) if (r, c) not in w.grid.bad)
    w.grid.viewport().repaint()
    img = w.grid.viewport().grab().toImage()
    r = w.grid.visualRect(w.grid.model().index(*ok))
    white = sum(1 for dx in range(-18, -4) for dy in range(4, 20)
                if (c := img.pixelColor(r.right() + dx, r.top() + dy)).red() > 235 and c.green() > 235 and c.blue() > 235)
    assert white >= 4  # the white tick strokes in the corner


def kinds_of(w):
    from octt.ui.main_window import KIND
    return [w.tree.topLevelItem(i).data(0, KIND) for i in range(w.tree.topLevelItemCount())]


def test_tree_gathers_years_sorts_names_and_puts_empty_groups_aside():
    from octt.model import Document, Ep, Epg, Room, Teacher
    from octt.ui.main_window import HEAD
    d = Document(epgs={1: Epg(1, "Physics — Year 2"), 2: Epg(2, "Physics — Year 1"), 3: Epg(3, "Law"), 4: Epg(4, "Empty")},
                 eps={1: Ep(1, "P2", 1), 2: Ep(2, "P1", 2), 3: Ep(3, "L10", 3), 4: Ep(4, "L9", 3)},
                 teachers={1: Teacher(1, "Zoé"), 2: Teacher(2, "Élise"), 3: Teacher(3, "Fred")},
                 rooms={1: Room(1, "Room 10", 9), 2: Room(2, "Room 9", 9)})
    w = window(d)
    assert kinds_of(w) == [("epg", 3), (HEAD, "Physics"), (HEAD, "")]
    law, physics, empty = (w.tree.topLevelItem(i) for i in range(3))
    assert [law.child(i).text(0) for i in range(2)] == ["L9", "L10"]
    assert [physics.child(i).text(0) for i in range(2)] == ["Year 1", "Year 2"] and physics.child(0).toolTip(0) == "Physics — Year 1"
    assert empty.text(0) == "Groups without classes (1)" and not empty.isExpanded() and physics.isExpanded()
    assert [w.teachers.item(i).text() for i in range(3)] == ["Élise", "Fred", "Zoé"] and w.rooms.item(0).text().startswith("Room 9")
    w.tree.setCurrentItem(physics)  # a heading is nothing to edit or delete
    assert w._current() is None and w._group_id() is None
    w.tree.setCurrentItem(empty.child(0))
    assert w._group_id() == 4


def test_editing_keeps_folded_branches_folded_and_big_files_start_folded():
    from octt import ops
    from tests.fake_school import fake_school
    w = window(demo())
    top = w.tree.topLevelItem(0)
    assert top.isExpanded()
    top.setExpanded(False)
    assert w.apply("x", lambda d: ops.add_ep(d, 1, "5C"))
    assert not w.tree.topLevelItem(0).isExpanded()
    w = window(fake_school(60))
    assert sum(w.tree.topLevelItem(i).isExpanded() for i in range(w.tree.topLevelItemCount())) <= 1  # only the one on screen
    w.show_view(("class", 40))
    assert w.view == ("class", 40) and w.tree.currentItem().parent().isExpanded()


def test_banner_buttons_do_what_the_banner_says():
    w = window()
    shown_btns = lambda: [b.text() for b in w.hint_btns if b.isVisible()]
    assert shown_btns() == ["Add group…", "Paste from a spreadsheet…", "Open an example"]
    w.hint_btns[2].click()
    assert w.doc.courses and shown_btns() == ["Solve automatically…"]


def test_picked_lesson_shows_ranked_cells_and_number_keys_place_it():
    w = window(demo())
    w.todo.pick(1)
    st = w.grid.dnd
    assert w.grid.armed and sorted(st.ranks.values()) == [1, 2, 3] and not set(st.ranks) & set(st.bad)
    best = next(s for s, r in st.ranks.items() if r == 1)
    w.grid.grab()
    QTest.keyClick(w.grid, Qt.Key_1)
    assert (w.doc.placements[-1].term, w.doc.placements[-1].day) == best


def test_missed_preferences_are_one_line_per_rule_until_opened():
    from octt.model import Placement
    from octt.ui.problems import PREF, RULE
    d = demo()
    d.params["student_start"] = 1
    d.placements[:] = [Placement(1, 1, 0, 1), Placement(1, 1, 1, 1), Placement(3, 1, 2, 1)]
    w = window(d)
    w.problems.show_kind(PREF)
    p = w.problems
    n = sum(r.key == "student_start" for r in p.rows)
    i = next(i for i, r in enumerate(p.shown) if r.key == "student_start")
    assert n == 3 and p.shown[i].kind == RULE and "3 case" in p.shown[i].who and p.shown[i].cost == "3"
    p._go(i)
    assert [r.kind for r in p.shown[i + 1:i + 4]] == [PREF] * 3
    p._go(i)
    assert len(p.shown) < n + 1


def test_stacked_lessons_show_their_class():
    from octt.model import Course, Placement
    d = demo()
    d.courses[1].hold_together, d.courses[3].hold_together = [3], [1]
    d.placements[:] = [Placement(1, 0, 0, 1), Placement(3, 0, 0, 1)]
    w = window(d)
    w.show_view(("teacher", 1))
    before = w.grid.grab().toImage()
    d.eps[1].name = "ZZZZ"
    w.refresh()
    assert w.grid.grab().toImage() != before  # the class name is drawn even though two lessons share the cell


if __name__ == "__main__":
    import os
    import sys
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
