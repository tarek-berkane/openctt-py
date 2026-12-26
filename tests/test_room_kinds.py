"""Room types: a course asks for a type, and nobody gets a gym by accident."""
import copy
import tempfile

from octt import io, ops
from octt.demo import demo
from octt.model import Placement, Room
from octt.paste import paste
from octt.rules.hard import candidate_rooms, fits_room
from octt.solver import solve


def gym_school():
    d = demo()
    d.placements = []
    d.rooms = {1: Room(1, "Gym 1", 30, kind="Gym"), 2: Room(2, "R1", 60), 3: Room(3, "R2", 80)}
    return d


def test_a_course_gets_the_type_it_asks_for():
    d = gym_school()
    d.courses[1].room_kind = " gym "  # case and spaces do not matter
    assert candidate_rooms(d, 1, 0, 0) == [1]
    d.courses[1].room_kind = "Lab"
    assert candidate_rooms(d, 1, 0, 0) == []


def test_without_a_type_special_rooms_come_last():
    d = gym_school()
    assert candidate_rooms(d, 1, 0, 0) == [2, 3, 1]  # the gym is the smallest, but nobody asked for it
    d.courses[1].allowed_rooms = {1, 2}
    assert candidate_rooms(d, 1, 0, 0) == [1, 2]  # named by hand: then it is wanted


def test_the_solver_uses_a_special_room_only_when_it_must():
    d = gym_school()
    d.courses[3].room_kind = "Gym"
    out = copy.deepcopy(d)
    out.placements = solve(d, time_limit=5).placements
    assert len(out.placements) == 8 and ops.audit(out) == []
    assert all((p.room_id == 1) == (p.course_id == 3) for p in out.placements)
    del d.rooms[2], d.rooms[3]  # only the gym is left: better there than nowhere
    assert len(solve(d, time_limit=5).placements) == 8


def test_a_lesson_elsewhere_that_day_is_no_reason_to_use_a_special_room():
    d = gym_school()
    d.days = ["Mon"]
    d.courses = {1: d.courses[1]}
    d.rooms = {1: Room(1, "Gym 1", 30, kind="Gym"), 2: Room(2, "R1", 60), 4: Room(4, "Lab", 40, kind="Lab")}
    d.placements = [Placement(1, 0, 0, 4, locked=True)]
    r = solve(d, time_limit=5)
    assert len(r.placements) == 2 and all(p.room_id in (2, 4) for p in r.placements)  # with its neighbour, or ordinary: never the gym


def test_setting_a_type_on_many_moves_lessons_that_no_longer_suit():
    d = gym_school()
    d.placements = [Placement(1, 0, 0, 2), Placement(3, 1, 0, 2), Placement(3, 2, 0, 2, locked=True)]
    assert ops.set_kind(d, "course", [1, 3], "Gym") == (1, 0, ["Math"])  # 3 has a locked lesson in R1: left as it was
    assert d.placements[0].room_id == 1 and d.courses[1].room_kind == "Gym" and d.courses[3].room_kind == ""
    d.placements.append(Placement(2, 0, 1, 1))
    assert ops.set_kind(d, "course", [2], "Lab") == (0, 1, [])  # no lab at all: it comes off
    assert ops.set_kind(d, "room", [1], "Lab")[1] == 1 and ops.audit(d) == []  # the gym became a lab: Math has no gym left


def test_partners_held_together_move_together():
    d = gym_school()
    d.courses[1].hold_together, d.courses[3].hold_together = [3], [1]
    d.placements = [Placement(1, 0, 0, 2), Placement(3, 0, 0, 2)]
    d.rooms[1].capacity = 100
    assert ops.set_kind(d, "course", [1], "Gym") == (2, 0, []) and {p.room_id for p in d.placements} == {1} and ops.audit(d) == []


def test_types_are_saved_and_older_files_still_open():
    d = gym_school()
    d.courses[1].room_kind = "Gym"
    f = tempfile.mkdtemp() + "/x.json"
    io.save(d, f)
    assert io.load(f) == d
    old = io.load("examples/example_school.json")
    assert all(r.kind == "" for r in old.rooms.values()) and all(c.room_kind == "" for c in old.courses.values())
    assert fits_room(old, next(iter(old.courses)), max(old.rooms.values(), key=lambda r: r.capacity))


def test_paste_takes_the_type_as_a_last_column():
    d = demo()
    assert all(r.added for r in paste(d, "room", "Gym 1\t60\tGym\nR9\t30"))
    assert [r.kind for r in list(d.rooms.values())[-2:]] == ["Gym", ""]
    assert paste(d, "course", "Sport\t5A\tAda Lovelace\t2\t20\t\tGym")[0].added and list(d.courses.values())[-1].room_kind == "Gym"


def test_manager_sets_the_type_of_the_selected_rows_and_undo_restores_it():
    from tests.test_window import window
    w = window(gym_school())
    w.manage("room")
    p = w.manager.pages["room"]
    p.table.selectAll()
    assert p.kind_btn.isVisible() and len(p.selected()) == 3 and not w.manager.pages["teacher"].kind_btn.isVisibleTo(w.manager)
    p.apply_type(p.selected(), "Hall")
    assert ops.kinds(w.doc) == ["Hall"]
    w.undo.undo()
    assert ops.kinds(w.doc) == ["Gym"]
    w.manage("course", 1)
    ed = w.manager.pages["course"].editor
    ed.room_kind.setCurrentText("Gym")
    assert ed.result().room_kind == "Gym" and w.manager.pages["course"].dirty()


if __name__ == "__main__":
    import os
    import sys
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.stdout.flush()
    os._exit(0)
