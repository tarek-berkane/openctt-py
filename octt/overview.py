# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Overview: every class (or teacher, or room) as one line across the whole week, gathered in groups. No Qt."""
import copy
import re
from collections import Counter
from dataclasses import dataclass, field

from octt import ops, views
from octt.i18n import N_, t as tr
from octt.model import Document, Placement, Slot
from octt.rules.hard import violations
from octt.rules.place import placement_conflicts, plan_place
from octt.rules.soft import score, total


@dataclass
class Line:
    id: int
    name: str
    at: dict[Slot, list[Placement]] = field(default_factory=dict)
    blocked: set[Slot] = field(default_factory=set)
    gaps: set[Slot] = field(default_factory=set)  # empty periods between the first and the last lesson of a day
    todo: list[tuple[int, int]] = field(default_factory=list)  # (course id, lessons still to place)
    want: int = 0
    clash: bool = False
    group: str = ""  # a class's own group in full ("Physics — Year 1"): its heading may show only "Physics"

    @property
    def left(self) -> int:
        return sum(n for _, n in self.todo)


@dataclass
class Group:
    name: str
    lines: list[Line]


@dataclass
class Table:
    groups: list[Group]
    free_rooms: dict[Slot, int]
    clashes: set[tuple[int, int, int]]  # (course id, term, day) of lessons that break a hard rule


@dataclass
class Option:
    """What happens if the lesson goes to one slot."""
    why: str = ""  # not empty = it cannot go there
    letter: str = ""  # who is in the way: T teacher, C class, R room
    cost: float = 0  # change in the penalty of missed preferences (negative = better)
    rank: int = 0  # 1..3 for the best slots
    room: int | None = None


def heads(names: list[str]) -> dict[str, str]:
    """'Physics — Year 1' and 'Physics — Year 2' share the head 'Physics'. A name that shares its head with no other
    keeps its full text. For display only: nothing is stored, so naming groups another way just means more headings."""
    head = {n: re.split(r"\s+[—–-]\s+", n, maxsplit=1)[0] for n in names}
    n = Counter(head.values())
    return {name: h if n[h] > 1 else name for name, h in head.items()}


def _class_groups(doc: Document) -> dict[int, str]:
    by_name = heads([g.name for g in doc.epgs.values()])
    return {e.id: by_name[doc.epgs[e.epg_id].name] for e in doc.eps.values()}


def _groups(doc: Document, kind: str) -> dict[int, str]:
    """entity id -> the heading it is listed under."""
    if kind == "class":
        return _class_groups(doc)
    if kind == "teacher":  # teachers belong to no group: list them where they teach most
        of, hours = _class_groups(doc), {t: Counter() for t in doc.teachers}
        for c in doc.courses.values():
            hours[c.teacher_id][of[c.ep_id]] += c.lessons
        return {t: h.most_common(1)[0][0] if h else tr("No courses") for t, h in hours.items()}
    head = {r.id: re.sub(r"[\s\-_.]*\d.*$", "", r.name) or r.name for r in doc.rooms.values()}  # "Lab 5" -> "Lab"
    n = Counter(head.values())
    return {r: h if n[h] > 1 else tr("Other rooms") for r, h in head.items()}


def _names(doc: Document, kind: str, of: dict[int, str]) -> dict[int, str]:
    """Line labels; a class name used twice under one heading ("A" in two years) gets its own group in front."""
    rows = {"class": doc.eps, "teacher": doc.teachers, "room": doc.rooms}[kind]
    n = Counter((of[i], x.name) for i, x in rows.items())
    return {i: f"{doc.epgs[x.epg_id].name} · {x.name}" if kind == "class" and n[of[i], x.name] > 1 else x.name
            for i, x in rows.items()}


def table(doc: Document, kind: str) -> Table:
    clashes = set() if ops.data_problems(doc) else {(p.course_id, p.term, p.day) for p, _ in placement_conflicts(doc)}
    of = _groups(doc, kind)
    lines = {i: Line(i, name, blocked=views.blocked(doc, (kind, i))) for i, name in _names(doc, kind, of).items()}
    if kind == "class":
        for i, ln in lines.items():
            ln.group = doc.epgs[doc.eps[i].epg_id].name
    key = {"class": lambda c: c.ep_id, "teacher": lambda c: c.teacher_id}.get(kind)
    placed = Counter()
    for p in doc.placements:
        placed[p.course_id] += 1
        ln = lines[key(doc.courses[p.course_id]) if key else p.room_id]
        ln.at.setdefault((p.term, p.day), []).append(p)
        ln.clash |= (p.course_id, p.term, p.day) in clashes
    if key:
        for c in doc.courses.values():
            ln = lines[key(c)]
            ln.want += c.lessons
            if (n := c.lessons - placed[c.id]) > 0:
                ln.todo.append((c.id, n))
        for ln in lines.values():
            for d in range(len(doc.days)):
                on = [t for t in range(len(doc.terms)) if (t, d) in ln.at]
                ln.gaps |= {(t, d) for t in range(on[0], on[-1]) if (t, d) not in ln.at} - ln.blocked if on else set()
    groups: dict[str, list[Line]] = {}
    for i, ln in lines.items():
        groups.setdefault(of[i], []).append(ln)
    used = {(p.room_id, p.term, p.day) for p in doc.placements}
    free = {(t, d): sum((t, d) not in r.blocked and (r.id, t, d) not in used for r in doc.rooms.values())
            for t in range(len(doc.terms)) for d in range(len(doc.days))}
    by = views.sort_key
    return Table([Group(g, sorted(ls, key=lambda x: by(x.name))) for g, ls in sorted(groups.items(), key=lambda kv: by(kv[0]))], free, clashes)


def _in_the_way(doc: Document, cid: int, slot: Slot) -> str:
    """The letter for a refused slot. Rooms last: they are what is left when the people are all free."""
    group = [doc.courses[cid], *(doc.courses[i] for i in doc.courses[cid].hold_together)]
    here = [doc.courses[p.course_id] for p in doc.placements if (p.term, p.day) == slot]
    if any(slot in doc.teachers[c.teacher_id].blocked or any(o.teacher_id == c.teacher_id for o in here) for c in group):
        return N_("T")
    return N_("C") if violations(doc, cid, *slot, rooms=False) else N_("R")


def options(doc: Document, cid: int, src: Slot | None = None, only: int | None = None) -> dict[Slot, Option]:
    """Every slot for one more lesson of the course (or for the one now at `src`): why not, or what it does to the preferences;
    the best three ranked. `only` = the one room it may use (a room's own timetable)."""
    mine = [doc.courses[cid], *(doc.courses[i] for i in doc.courses[cid].hold_together)]
    teachers, eps = {c.teacher_id for c in mine}, {c.ep_id for c in mine}
    near = copy.copy(doc)  # only these people's preferences can change: scoring them alone gives the same difference, faster
    near.teachers = {i: doc.teachers[i] for i in teachers}
    near.eps = {i: doc.eps[i] for i in eps}
    near.courses = {c.id: c for c in doc.courses.values() if c.teacher_id in teachers or c.ep_id in eps}
    near.placements = here = [p for p in doc.placements if p.course_id in near.courses]
    base, out = total(score(near)), {}
    for t in range(len(doc.terms)):
        for d in range(len(doc.days)):
            if (t, d) == src:
                continue
            lifted, add, errors = plan_place(doc, cid, t, d, src, only)
            if errors:
                out[t, d] = Option(why=errors[0], letter=_in_the_way(doc, cid, (t, d)))
            else:
                near.placements = [p for p in here if p not in lifted] + add if lifted else here + add
                out[t, d] = Option(cost=total(score(near)) - base, room=add[0].room_id)
    fits = sorted((o.cost, d, t) for (t, d), o in out.items() if not o.why)
    for i, (cost, d, t) in enumerate(fits[:3]):
        if cost <= max(0, fits[0][0]):  # never call a slot "best" when it makes things worse than the first one does
            out[t, d].rank = i + 1
    return out
