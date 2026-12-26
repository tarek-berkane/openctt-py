# OpenCTT - course timetabler. Derived from OpenCTT by Ivan Ćurak.
# This program is free software; you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation; either version 2 of
# the License, or (at your option) any later version. See the LICENSE file.
"""Automatic timetabling with OR-Tools CP-SAT (no Qt).

Hard constraints = spec §4 (pruned up front with rules.hard, pairwise conflicts as linear constraints).
Objective = the soft-constraint score of rules.soft, encoded one-sided (a penalty variable is only
forced to 1 when its condition holds; minimisation does the rest). Weights are scaled by SCALE to ints.

Model: one unit per lesson-set that must share slot+room (a course plus its hold-together partners).
x[u,t,d] = unit u has a lesson at (term t, day d). Rooms that no unit can tell apart (same fitting units,
same blocked slots) form a room class; y[u,t,d,c] = ... in a room of class c, and a class only needs a
per-slot head count. Concrete rooms are handed out afterwards (_assign_rooms), which is what keeps a school
with 60 identical classrooms from needing 60 variables per lesson and slot.
Locked placements are never touched; keep=False only discards the unlocked ones.
partial=True: when not everything can be placed, place as many lessons as possible and say what is left (Result.left).
"""
import copy
import os
import random
import threading
import time
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

from octt.diagnose import Left, explain, left as left_over
from octt.i18n import iso, t as tr
from octt.model import Document, Placement
from octt.rules.hard import broken_hold_together, fits_room, violations, wants_kind
from octt.rules.soft import BLOCKS, BLOCKS_DEFAULT, WEIGHTS, defaults, score, total

SCALE = 1000


@dataclass
class Result:
    status: str  # OPTIMAL | FEASIBLE | INFEASIBLE | UNKNOWN | INVALID
    message: str = ""
    placements: list[Placement] = field(default_factory=list)  # lessons to add
    removes: list[Placement] = field(default_factory=list)  # unlocked lessons discarded (keep=False)
    penalty: float | None = None  # soft score of the full resulting timetable
    breakdown: list[tuple[str, float]] = field(default_factory=list)  # (soft constraint key, penalty), biggest first
    left: list[Left] = field(default_factory=list)  # partial=True: courses that did not get all their lessons, and why

    @property
    def ok(self) -> bool:
        return self.status in ("OPTIMAL", "FEASIBLE")


@dataclass
class Unit:
    members: list  # courses placed together
    leader: object
    n: int  # lessons still to place
    slots: dict = field(default_factory=dict)  # (t, d) -> room classes with a free room there


def _units(doc: Document, partial: bool = False):
    bad = [c for c in doc.courses.values() if broken_hold_together(doc, c)]
    if bad:
        return None, "\n".join(tr("{name}: bad hold-together list", name=c.name) for c in bad)
    units, seen = [], set()
    for c in sorted(doc.courses.values(), key=lambda c: c.id):
        if c.id in seen or doc.unallocated(c.id) <= 0:
            continue
        members = [c] + [doc.courses[i] for i in c.hold_together
                         if i not in seen and doc.unallocated(i) > 0]
        seen.update(m.id for m in members)
        lefts = {doc.unallocated(m.id) for m in members}
        if len(lefts) > 1 and not partial:  # partial: what they still have in common; the odd lessons are left over
            names = ", ".join(f"{m.name} ({doc.unallocated(m.id)})" for m in members)
            return None, tr("Hold-together courses need the same number of lessons left: {names}", names=names)
        units.append(Unit(members, c, min(lefts)))
    return units, ""


def _ordinary_rooms(work: Document, add: list[Placement], busy) -> None:
    """The model sees rooms as interchangeable, so a lecture may land in a gym. When the course asked for no type of room
    and an ordinary room is free in all its periods of that day, move it there (all together: one room per block)."""
    taken = {k: set(v) for k, v in busy.items()}
    for p in add:
        taken.setdefault((p.term, p.day), set()).add(p.room_id)
    before = {}  # the rooms a course already has that day: a lesson next to one of them stays with it
    for p in work.placements:
        before.setdefault((p.course_id, p.day), set()).add(p.room_id)
    blocks = {}
    for p in add:
        blocks.setdefault((p.day, min((p.course_id, *work.courses[p.course_id].hold_together))), []).append(p)
    for (day, cid), ps in blocks.items():
        if not any(work.rooms[p.room_id].kind.strip() for p in ps) or wants_kind(work, cid) or \
                any(p.room_id in before.get((cid, day), ()) for p in ps):
            continue
        slots = {(p.term, p.day) for p in ps}
        room = next((r for r in sorted(work.rooms.values(), key=lambda r: (r.capacity, r.id))
                     if not r.kind.strip() and fits_room(work, cid, r) and not slots & r.blocked
                     and all(r.id not in taken[s] for s in slots)), None)
        if room:
            for p in ps:
                taken[p.term, p.day].discard(p.room_id)
            for p in ps:
                p.room_id = room.id
                taken[p.term, p.day].add(room.id)


def _assign_rooms(work: Document, units, chosen, classes, busy) -> list[Placement]:
    """chosen = [(unit index, t, d, class)]. Any free room of the class works; prefer one the course already
    uses that day (the soft 'one room per block' rule), else the smallest."""
    taken = {k: set(v) for k, v in busy.items()}
    day_rooms = {}
    for p in work.placements:
        day_rooms.setdefault((p.course_id, p.day), set()).add(p.room_id)
    out = []
    for i, t, d, c in sorted(chosen, key=lambda z: (z[2], z[1])):
        u = units[i]
        free = [r for r in classes[c] if r not in taken.setdefault((t, d), set())]
        liked = set().union(*(day_rooms.get((m.id, d), set()) for m in u.members))
        r = next((r for r in free if r in liked), free[0])
        taken[t, d].add(r)
        for m in u.members:
            day_rooms.setdefault((m.id, d), set()).add(r)
            out.append(Placement(m.id, t, d, r))
    _ordinary_rooms(work, out, busy)
    return out


class _Board:
    """New lessons put on the grid one by one (unit, slot), checked against each other. Used by _greedy."""

    def __init__(self, units, free, fixed):
        self.units, self.room_left = units, dict(free)
        self.at = {}  # slot -> {unit index: room class}
        self.who = [({c.teacher_id for c in u.members}, [(c.ep_id, c.group) for c in u.members]) for u in units]
        self.left = [u.n for u in units]
        # where each unit's courses, and its classes, already have lessons (placed before this solve)
        self.own = [{s for s, cs in fixed.items() if any(c.id == m.id for c in cs for m in u.members)} for u in units]
        self.cls = [{s for s, cs in fixed.items() if any(c.ep_id == m.ep_id for c in cs for m in u.members)} for u in units]

    def clash(self, i: int, j: int) -> bool:
        (ti, ei), (tj, ej) = self.who[i], self.who[j]
        return bool(ti & tj) or any(a == b and (not g or not h or g == h) for a, g in ei for b, h in ej)

    def room(self, i: int, s) -> int | None:
        return next((c for c in self.units[i].slots[s] if self.room_left[(*s, c)] > 0), None)  # classes go from small to large

    def fits(self, i: int, s) -> bool:
        here = self.at.get(s, {})
        return i not in here and self.room(i, s) is not None and not any(self.clash(i, j) for j in here)

    def put(self, i: int, s) -> None:
        c = self.room(i, s)
        self.at.setdefault(s, {})[i] = c
        self.room_left[(*s, c)] -= 1
        self.left[i] -= 1

    def lift(self, i: int, s) -> None:
        self.room_left[(*s, self.at[s].pop(i))] += 1
        self.left[i] += 1

    def best(self, i: int, but=None):
        """The slot that keeps the course's and the class's lessons side by side, early in the day; None if none is open."""
        def cost(s):
            t, d = s
            sides = [(t - 1, d), (t + 1, d)]
            near = [self.at.get(z, {}) for z in sides]
            day = any(z[1] == d for z in self.own[i]) or any(i in v for (_, dd), v in self.at.items() if dd == d)
            return (0 if any(i in v for v in near) or self.own[i] & set(sides) else 2 if day else 1,
                    not self.cls[i] & set(sides) and not any(a == b for v in near for j in v for a, _ in self.who[i][1] for b, _ in self.who[j][1]), t)
        return min((s for s in self.units[i].slots if s != but and self.fits(i, s)), key=cost, default=None)

    def make_room(self, i: int) -> bool:
        """Put one more lesson of `i` by moving a single other lesson out of its way."""
        for s in self.units[i].slots:
            here = self.at.get(s, {})
            if i in here:
                continue
            block = [j for j in here if self.clash(i, j)]
            if not block and self.room(i, s) is None:
                block = [j for j, c in here.items() if c in self.units[i].slots[s]]  # any one of them frees a room
            elif len(block) != 1:
                continue
            for j in block:
                self.lift(j, s)
                if self.fits(i, s):
                    self.put(i, s)
                    if (to := self.best(j, but=s)) is not None:
                        self.put(j, to)
                        return True
                    self.lift(i, s)
                self.put(j, s)
        return False


def _greedy(units, free, fixed, bound: int, seconds: float, stop) -> tuple[list, int]:
    """A timetable by hand: the tightest courses first, with small repairs, from several orders until no more than `bound`
    lessons are left out or the time is up. -> ([(unit, t, d, room class)], lessons left out)."""
    rnd, end, best = random.Random(0), time.monotonic() + seconds, None
    slack = [len(u.slots) - u.n for u in units]
    hard = [0.0] * len(units)  # units left out in earlier rounds go first in the next
    while True:
        b = _Board(units, free, fixed)
        for i in sorted(range(len(units)), key=lambda i: slack[i] - hard[i] + (rnd.random() * 4 if best else 0)):
            while b.left[i] > 0:
                if (s := b.best(i)) is not None:
                    b.put(i, s)
                elif not b.make_room(i):
                    hard[i] += 5
                    break
        gone = sum(n * len(u.members) for n, u in zip(b.left, units))
        if best is None or gone < best[1]:
            best = [(i, *s, c) for s, v in b.at.items() for i, c in v.items()], gone
        if best[1] <= bound or time.monotonic() > end or (stop is not None and stop.is_set()):
            return best


def _least_left(units) -> int:
    """A number of lessons that certainly cannot be placed: courses with too few slots, or whose teacher has too few."""
    by_teacher = {}
    for u in units:
        by_teacher.setdefault(u.leader.teacher_id, []).append(u)
    out = 0
    for tid, us in by_teacher.items():
        alone = sum(max(0, u.n - len(u.slots)) * len(u.members) for u in us)
        slots = set().union(*(u.slots for u in us))  # one lesson at a time
        out += max(alone, (sum(u.n for u in us) - len(slots)) * min(len(u.members) for u in us))
    return out


def solve(doc: Document, keep: bool = True, time_limit: float = 30.0, params: dict | None = None,
          weights: dict | None = None, stop: threading.Event | None = None, progress=None) -> Result:
    return solve_many(doc, keep, 1, time_limit, params, weights, stop, progress)[0]


def solve_many(doc: Document, keep: bool = True, count: int = 1, time_limit: float = 30.0, params: dict | None = None,
               weights: dict | None = None, stop: threading.Event | None = None, progress=None, found=None,
               spread: float = 0.1, partial: bool = False) -> list[Result]:
    """Up to `count` different timetables, best-first as found: each later one must move at least `spread`
    (a fraction) of the new lessons to another slot compared with every earlier one.
    keep=True: placed lessons stay and only the unallocated ones are solved; False: unlocked lessons are discarded.
    `time_limit` is per solution. `progress(penalty)` fires on every improvement, `found(result)` per finished solution
    (both from the solver thread). Failure is always a single non-ok Result.
    partial=True: a course that cannot get all its lessons does not stop the others; see Result.left."""
    P, W = {**defaults(doc), **doc.params, **(params or {})}, {**WEIGHTS, **doc.weights, **(weights or {})}
    work = copy.deepcopy(doc)
    removes = [] if keep else [p for p in work.placements if not p.locked]
    if not keep:
        work.placements = [p for p in work.placements if p.locked]
    units, err = _units(work, partial)
    if units is None:
        return [Result("INVALID", err)]
    if not units:
        res = Result("OPTIMAL", tr("Nothing to place."), [], removes, total(score(work, P, W)), left=left_over(work) if partial else [])
        return [res]
    T, D = len(work.terms), len(work.days)
    cells = [(t, d) for t in range(T) for d in range(D)]

    # --- room classes: rooms no unit can tell apart --------------------------------------------
    sigs = {}
    for r in sorted(work.rooms.values(), key=lambda r: (r.capacity, r.id)):
        fit = tuple(i for i, u in enumerate(units) if fits_room(work, u.leader.id, r))
        sigs.setdefault((fit, frozenset(r.blocked)), []).append(r.id)
    classes = list(sigs.values())
    class_fits = [set(k[0]) for k in sigs]
    class_blocked = [k[1] for k in sigs]
    class_of = {r: c for c, rs in enumerate(classes) for r in rs}
    busy = {}  # (t, d) -> rooms taken by placed lessons
    here = {}  # (t, d) -> courses placed there
    for p in work.placements:
        busy.setdefault((p.term, p.day), set()).add(p.room_id)
        here.setdefault((p.term, p.day), []).append(work.courses[p.course_id])
    free = {(t, d, c): sum(r not in busy.get((t, d), ()) for r in rs)
            for c, rs in enumerate(classes) for t, d in cells if (t, d) not in class_blocked[c]}

    # --- hard constraints that only depend on already placed lessons: prune the variables ------
    stuck = []
    for i, u in enumerate(units):
        why = {}
        for t, d in cells:
            bad = violations(work, u.leader.id, t, d, here.get((t, d), []), rooms=False)
            cs = [c for c in range(len(classes)) if i in class_fits[c] and free.get((t, d, c), 0) > 0]
            if not bad and not cs:
                bad = [tr("no free room fits")]
            if not bad:
                u.slots[t, d] = cs
            for b in bad:
                why[b] = why.get(b, 0) + 1
        if len(u.slots) < u.n:
            top = ", ".join(w for w, _ in sorted(why.items(), key=lambda kv: -kv[1])[:2])
            stuck.append(tr("{course}: {n} lesson(s) but only {slots} possible slot(s)",
                           course=iso(f"{u.leader.name} {u.leader.group}".strip()), n=u.n, slots=len(u.slots))
                         + (f" — {top}" if top else ""))
    if stuck and not partial:
        return [Result("INFEASIBLE", tr("Not enough possible slots:") + "\n" + "\n".join(stuck))]
    short = explain(work, units)
    if short and not partial:
        return [Result("INFEASIBLE", tr("Not enough capacity:") + "\n" + "\n".join(short))]

    m = cp_model.CpModel()
    x, y, wanted = {}, {}, {}
    on = []  # one assumption literal per unit, so an infeasible model can name a culprit set
    miss = []  # lessons of the unit that stay unplaced: 0 unless partial, and then only as few as possible
    for i, u in enumerate(units):
        for (t, d), cs in u.slots.items():
            x[i, t, d] = m.NewBoolVar(f"x{i}_{t}_{d}")
            if len(cs) == 1:
                y[i, t, d, cs[0]] = x[i, t, d]
            else:
                for c in cs:
                    y[i, t, d, c] = m.NewBoolVar(f"y{i}_{t}_{d}_{c}")
                m.Add(sum(y[i, t, d, c] for c in cs) == x[i, t, d])
            for c in cs:
                wanted.setdefault((t, d, c), []).append(y[i, t, d, c])
        a = m.NewBoolVar(f"on{i}")
        on.append(a)
        miss.append(m.NewIntVar(0, u.n, f"miss{i}"))
        m.Add(sum(x[i, t, d] for t, d in u.slots) + miss[i] == u.n)
        m.Add(miss[i] == 0).OnlyEnforceIf(a)
    m.AddAssumptions(on)

    # --- pairwise hard constraints between new lessons ------------------------------------------
    for (t, d, c), vs in wanted.items():
        if len(vs) > free[t, d, c]:
            m.Add(sum(vs) <= free[t, d, c])
    for tid in work.teachers:
        mine = {i for i, u in enumerate(units) if any(c.teacher_id == tid for c in u.members)}
        for t, d in cells:
            m.AddAtMostOne(x[i, t, d] for i in mine if (i, t, d) in x)
    ep_groups = {}  # ep -> sorted group names of all its courses (None-view if it has none)
    for ep in work.eps.values():
        ep_groups[ep.id] = sorted({c.group for c in work.courses.values() if c.ep_id == ep.id and c.group})
        whole = {i for i, u in enumerate(units) if any(c.ep_id == ep.id and not c.group for c in u.members)}
        for t, d in cells:
            w = [x[i, t, d] for i in whole if (i, t, d) in x]
            m.AddAtMostOne(w)
            for g in ep_groups[ep.id]:
                gu = {i for i, u in enumerate(units) if any(c.ep_id == ep.id and c.group == g for c in u.members)}
                m.AddAtMostOne(w + [x[i, t, d] for i in gu if (i, t, d) in x])

    # --- soft constraints -> objective ------------------------------------------------------------
    def add_soft(all_placed: bool):
        cost = []

        def pen(key):  # a penalty variable that minimisation keeps at 0 unless forced
            v = m.NewBoolVar(key)
            if W[key]:
                cost.append(round(W[key] * SCALE) * v)
            return v

        def occ_var(expr_terms, fixed):  # BoolVar == sum of the new-lesson vars (+1 if a placed lesson is there)
            o = m.NewBoolVar("occ")
            m.Add(o == sum(expr_terms) + (1 if fixed else 0))
            return o

        def load(who, occ, P):
            """days / hours daily / hours in a row for one teacher or student view. Returns day-used vars."""
            used = []
            for d in range(D):
                u = m.NewBoolVar("used")
                m.AddMaxEquality(u, [occ[t, d] for t in range(T)])
                used.append(u)
                v = pen(f"{who}_daily")
                m.Add(sum(occ[t, d] for t in range(T)) <= P[f"{who}_daily"]).OnlyEnforceIf(v.Not())
            v = pen(f"{who}_days")
            m.Add(sum(used) <= P[f"{who}_days"]).OnlyEnforceIf(v.Not())
            n = P[f"{who}_continuous"]
            v = pen(f"{who}_continuous")
            for d in range(D):
                for s in range(T - n):
                    m.Add(sum(occ[t, d] for t in range(s, s + n + 1)) <= n).OnlyEnforceIf(v.Not())
            return used

        placed = [(p, work.courses[p.course_id]) for p in work.placements]
        for tid in work.teachers:
            mine = {i for i, u in enumerate(units) if any(c.teacher_id == tid for c in u.members)}
            if mine:
                fixed = {(p.term, p.day) for p, c in placed if c.teacher_id == tid}
                load("teacher", {(t, d): occ_var([x[i, t, d] for i in mine if (i, t, d) in x], (t, d) in fixed)
                                 for t, d in cells}, {**P, **work.teachers[tid].limits})

        for ep in work.eps.values():
            Pe = {**P, **ep.limits}
            for g in ep_groups[ep.id] or [None]:
                mine = {i for i, u in enumerate(units)
                        if any(c.ep_id == ep.id and (not c.group or c.group == g) for c in u.members)}
                if not mine:
                    continue
                fixed = {(p.term, p.day) for p, c in placed if c.ep_id == ep.id and (not c.group or c.group == g)}
                occ = {(t, d): occ_var([x[i, t, d] for i in mine if (i, t, d) in x], (t, d) in fixed) for t, d in cells}
                used = load("student", occ, Pe)
                for d in range(D):
                    for a in range(T):
                        for b in range(a + 2, min(a + 2 + Pe["student_gaps"], T)):  # gap of b-a-1 in 1..student_gaps
                            v = pen("student_gaps")
                            between = sum(1 - occ[k, d] for k in range(a + 1, b))
                            m.Add(v >= occ[a, d] + occ[b, d] + between - (b - a))
                    v = pen("student_start")  # the day has lessons, but none by the latest first period
                    m.Add(v >= used[d] - sum(occ[t, d] for t in range(min(Pe["student_start"], T))))

        for i, u in enumerate(units):
            for c in u.members:
                if c.lessons < 2:
                    continue
                size, lo, hi = c.blocks or BLOCKS.get(c.lessons, BLOCKS_DEFAULT)
                mine_fixed = [p for p, cc in placed if cc.id == c.id]
                fixed = {(p.term, p.day) for p in mine_fixed}
                occ = {(t, d): occ_var([x[i, t, d]] if (i, t, d) in x else [], (t, d) in fixed) for t, d in cells}
                ok = [pen("course_blocks").Not()]
                if not all_placed:  # the rule only judges a course that got all its lessons
                    full = m.NewBoolVar("full")
                    m.Add(miss[i] >= 1).OnlyEnforceIf(full.Not())
                    ok.append(full)
                used = []
                for d in range(D):
                    ud = m.NewBoolVar("cused")
                    m.AddMaxEquality(ud, [occ[t, d] for t in range(T)])
                    used.append(ud)
                    m.Add(sum(occ[t, d] for t in range(T)) >= size * ud).OnlyEnforceIf(ok)
                    for a in range(T):
                        for b in range(a + 2, T):
                            for k in range(a + 1, b):  # no hole inside a day's lessons
                                m.Add(occ[a, d] + occ[b, d] - occ[k, d] <= 1).OnlyEnforceIf(ok)
                    z = {}  # room classes used that day (rooms inside a class are chosen to match later)
                    for (ii, t, dd, cl), v in y.items():
                        if ii == i and dd == d:
                            z.setdefault(cl, m.NewBoolVar("z"))
                            m.Add(z[cl] >= v)
                    for p in mine_fixed:
                        if p.day == d:
                            z.setdefault(class_of[p.room_id], m.NewBoolVar("z"))
                            m.Add(z[class_of[p.room_id]] == 1)
                    m.Add(sum(z.values()) <= 1).OnlyEnforceIf(ok)
                m.Add(sum(used) >= lo).OnlyEnforceIf(ok)
                m.Add(sum(used) <= hi).OnlyEnforceIf(ok)
        m.Minimize(sum(cost))

    # --- solve --------------------------------------------------------------------------------------
    def run(first_only=False, cb=None):
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = time_limit
        solver.parameters.num_workers = min(8, os.cpu_count() or 1)
        solver.parameters.stop_after_first_solution = first_only
        solver.parameters.log_search_progress = bool(os.environ.get("OCTT_LOG"))
        done, watcher = threading.Event(), None
        if stop is not None:
            def watch():
                while not done.is_set():
                    if stop.wait(0.05):
                        solver.StopSearch()
                        return
            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
        status = solver.Solve(m, cb)
        done.set()
        if watcher:
            watcher.join()  # never leave it running into interpreter shutdown
        return solver, solver.StatusName(status)

    def read(solver):
        return [(i, t, d, next(c for c in cs if solver.Value(y[i, t, d, c])))
                for i, u in enumerate(units) for (t, d), cs in u.slots.items() if solver.Value(x[i, t, d])]

    # phase 1: any timetable that satisfies the hard rules. On big schools the optimiser cannot find one
    # on its own within a sensible time, but it improves quickly once it is handed this as a hint. Building one
    # by hand takes milliseconds; only when that leaves lessons out is the solver asked.
    bound = _least_left(units)
    first, gone_first = _greedy(units, free, here, bound, min(3.0, time_limit / 4), stop)
    strict = not (stuck or short)  # (else counting has already shown that a complete timetable is impossible)
    if strict and gone_first:
        solver, name = run(first_only=True)
        strict = name in ("OPTIMAL", "FEASIBLE")
        if strict:
            first = read(solver)
        if not strict and not partial:
            if name != "INFEASIBLE":
                return [Result(name, tr("No solution found in the time limit."))]
            core = set(solver.SufficientAssumptionsForInfeasibility())
            lines = [f"{c.name} {c.group}".strip() + f" ({work.teachers[c.teacher_id].name}, {work.eps[c.ep_id].name})"
                     for u, a in zip(units, on) if a.Index() in core for c in u.members]
            msg = tr("No complete timetable satisfies the hard constraints.")
            if lines:
                msg += "\n" + tr("These lessons cannot all be placed together; one of them has to change:") + "\n" \
                       + "\n".join(lines[:12]) + ("\n" + tr("… and {n} more", n=len(lines) - 12) if len(lines) > 12 else "")
            return [Result(name, msg)]
    m.ClearAssumptions()  # assumptions pin CP-SAT to one thread; the optimisation wants all of them
    if strict:
        m.AddBoolAnd(on)
    else:  # leave out as few lessons as possible, then never more than that
        gone = sum(len(u.members) * v for u, v in zip(units, miss))
        if gone_first > bound:  # maybe not the best possible: let the solver try
            m.Minimize(gone)
            for i, t, d, _ in first:
                m.AddHint(x[i, t, d], 1)
            solver, name = run()
            if name in ("OPTIMAL", "FEASIBLE") and round(solver.ObjectiveValue()) < gone_first:
                first, gone_first = read(solver), round(solver.ObjectiveValue())
            m.ClearHints()
        m.Add(gone <= gone_first)
    add_soft(strict)
    for i, t, d, c in first:
        m.AddHint(x[i, t, d], 1)

    # phase 2: optimise; later rounds must differ from every earlier timetable
    results = []

    class Cb(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            if progress:
                progress(self.ObjectiveValue() / SCALE)

    for k in range(count):
        if k:
            m.ClearHints()
            if stop is not None and stop.is_set():
                break
            solver, name = run(cb=Cb())
            if name not in ("OPTIMAL", "FEASIBLE"):
                break  # no further different timetable (or out of time): keep what we have
        else:
            solver, name = run(cb=Cb())
        chosen = read(solver) if name in ("OPTIMAL", "FEASIBLE") else first  # stopped before beating the phase-1 timetable
        name = name if name in ("OPTIMAL", "FEASIBLE") else "FEASIBLE"
        add = _assign_rooms(work, units, chosen, classes, busy)
        final = copy.deepcopy(work)
        final.placements += add
        pens = score(final, P, W)
        by_key = {}
        for q in pens:
            by_key[q.key] = by_key.get(q.key, 0) + q.amount
        res = Result(name, "\n".join(short), add, removes, total(pens), sorted(by_key.items(), key=lambda kv: -kv[1]),
                     left_over(final) if partial else [])
        results.append(res)
        if found:
            found(res)
        mine = [x[i, t, d] for i, t, d, _ in chosen]
        if not mine:
            break  # nothing could be placed: there is no second timetable to look for
        m.Add(sum(mine) <= len(mine) - min(len(mine), max(1, round(len(mine) * spread))))
    return results
