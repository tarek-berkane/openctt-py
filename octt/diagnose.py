# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Why can't the rest be placed? Counting arguments that name the culprit (no Qt, no solver).

Each check is a necessary condition: lessons to place must not exceed the free slots of whoever
has to attend them. A failed check is a proof; passing all of them proves nothing (the solver
then reports an unsatisfiable core instead)."""
from dataclasses import dataclass

from octt.i18n import iso, t as tr
from octt.model import Document
from octt.rules.hard import fits_room


def _free(doc: Document, blocked: set, taken: set) -> int:
    return len(doc.terms) * len(doc.days) - len(blocked | taken)


def explain(doc: Document, units) -> list[str]:
    """`units`: objects with .members (courses placed together) and .n (lessons still to place)."""
    out = []
    placed = [(p, doc.courses[p.course_id]) for p in doc.placements]

    for tid, tch in doc.teachers.items():
        need = sum(u.n for u in units if any(c.teacher_id == tid for c in u.members))
        taken = {(p.term, p.day) for p, c in placed if c.teacher_id == tid}
        free = _free(doc, tch.blocked, taken)
        if need > free:
            out.append(tr("{teacher}: {n} lesson(s) to place but only {k} free slot(s)", teacher=iso(tch.name), n=need, k=free))

    for ep in doc.eps.values():
        mine = [u for u in units if any(c.ep_id == ep.id for c in u.members)]
        if not mine:
            continue
        groups = sorted({c.group for u in units for c in u.members if c.ep_id == ep.id and c.group}
                        | {c.group for c in doc.courses.values() if c.ep_id == ep.id and c.group}) or [""]
        block = ep.blocked | doc.epgs[ep.epg_id].blocked
        for g in groups:
            def mine_g(c):
                return c.ep_id == ep.id and (not c.group or c.group == g)

            need = sum(u.n for u in units if any(mine_g(c) for c in u.members))
            taken = {(p.term, p.day) for p, c in placed if mine_g(c)}
            free = _free(doc, block, taken)
            if need > free:
                who = f"{ep.name} {g}".strip()
                out.append(tr("{who}: {n} lesson(s) to place but only {k} free slot(s)", who=iso(who), n=need, k=free))

    # rooms: lessons whose possible rooms are all inside a set F need room-slots of F (Hall's condition, one F per distinct fit set)
    fit = [frozenset(r.id for r in doc.rooms.values() if fits_room(doc, u.members[0].id, r)) for u in units]
    for F in set(fit):
        need = sum(u.n for u, f in zip(units, fit) if f <= F)
        supply = sum(_free(doc, doc.rooms[r].blocked, {(p.term, p.day) for p in doc.placements if p.room_id == r}) for r in F)
        if need and not F:
            out.append(tr("{n} lesson(s) have no room that is allowed and big enough", n=need))
        elif need > supply:
            names = ", ".join(sorted(doc.rooms[r].name for r in F)[:4]) + (", …" if len(F) > 4 else "")
            out.append(tr("{n} lesson(s) can only use the rooms {rooms}, which have {k} free room-slot(s)",
                          n=need, rooms=names, k=supply))
    return out


@dataclass
class Left:
    """A course that still has lessons to place, and what keeps them off the grid."""
    course_id: int
    n: int  # lessons still to place
    free: int  # periods where one would fit as things stand
    why: str  # the biggest obstacles, in words; empty when there are enough free periods
    fix: tuple[str, int]  # what to open to change that: ("teacher" | "ep" | "course", id)


class Reasons:
    """Who is busy or away when, read once from the document; why(course) is then cheap enough to list every course."""

    def __init__(self, doc: Document):
        self.doc = doc
        self.cells = {(t, d) for t in range(len(doc.terms)) for d in range(len(doc.days))}
        self.teacher, self.ep = {}, {}  # teacher id -> slots taught; class id -> [(slot, sub-group)]
        self.rooms = {s: {r.id for r in doc.rooms.values() if s not in r.blocked} for s in self.cells}  # free rooms per slot
        for p in doc.placements:
            c, slot = doc.courses[p.course_id], (p.term, p.day)
            self.teacher.setdefault(c.teacher_id, set()).add(slot)
            self.ep.setdefault(c.ep_id, []).append((slot, c.group))
            self.rooms[slot].discard(p.room_id)

    def why(self, cid: int) -> Left:
        doc, all_ = self.doc, len(self.cells)
        c = doc.courses[cid]
        walls = []  # (slots closed, text with {n} and {m}, what to open)
        for x in (c, *(doc.courses[i] for i in c.hold_together)):
            tch, ep = doc.teachers[x.teacher_id], doc.eps[x.ep_id]
            walls += [
                (tch.blocked & self.cells, tr("{who} is unavailable in {n} of {m} periods"), tch.name, ("teacher", tch.id)),
                (self.teacher.get(tch.id, set()), tr("{who} already teaches in {n} of {m} periods"), tch.name, ("teacher", tch.id)),
                ((ep.blocked | doc.epgs[ep.epg_id].blocked) & self.cells, tr("{who} is unavailable in {n} of {m} periods"), ep.name, ("ep", ep.id)),
                ({s for s, g in self.ep.get(ep.id, ()) if not g or not x.group or g == x.group},
                 tr("{who} already has lessons in {n} of {m} periods"), ep.name, ("ep", ep.id))]
        fit = {r.id for r in doc.rooms.values() if fits_room(doc, cid, r)}
        if fit:
            walls.append(({s for s in self.cells if not self.rooms[s] & fit}, tr("no suitable room is free in {n} of {m} periods"), "", ("course", cid)))
        else:
            seats = sum(x.students for x in (c, *(doc.courses[i] for i in c.hold_together)))
            text = (tr("no room of type {kind} has {seats} seats", kind=iso(c.room_kind), seats=seats) if c.room_kind.strip()
                    else tr("no allowed room has {seats} seats", seats=seats))
            walls.append((self.cells, text, "", ("course", cid)))
        free = len(self.cells - set().union(*(w[0] for w in walls)))
        parts, fix, open_ = [], ("course", cid), set(self.cells)
        while open_ and len(parts) < 3:  # the wall that closes most of what is still open comes first
            slots, text, who, target = max(walls, key=lambda w: len(w[0] & open_))
            if not slots & open_:
                break
            if not parts:
                fix = target
            parts.append(text.format(who=iso(who), n=len(slots), m=all_))
            open_ -= slots
        n = max(doc.unallocated(cid), 0)
        return Left(cid, n, free, "; ".join(dict.fromkeys(parts)) if free < n else "", fix)


def left(doc: Document) -> list[Left]:
    """Every course with lessons still to place, the most missing first."""
    r = Reasons(doc)
    return sorted((r.why(c) for c in doc.courses if doc.unallocated(c) > 0), key=lambda x: -x.n)
