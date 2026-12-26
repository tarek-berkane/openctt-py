"""Not a test: `python -m tests.fake_school [OUT] [--n 100] [--seed 7]` writes a fake university with N of every
entity (groups, classes, teachers, rooms, courses) that exercises every model feature: blocked slots, room
restrictions, per-teacher/per-class limit overrides, lab sub-groups, hold-together joint lectures, explicit lesson
blocks, Arabic/French/English names, soft-constraint overrides, and a valid partial timetable with locked lessons."""
import argparse
import random

from octt import io
from octt.model import Course, Document, Ep, Epg, Room, Teacher
from octt.ops import audit, make_terms
from octt.rules.place import plan_place

PROGRAMS = [  # (name, code, subjects)
    ("Computer Science", "CS", ["Algorithms", "Databases", "Networks", "Operating Systems", "Programming"]),
    ("Mathematics", "MA", ["Analysis", "Algebra", "Probability", "Topology", "Numerical Methods"]),
    ("Physics", "PH", ["Mechanics", "Electromagnetism", "Quantum Physics", "Optics", "Thermodynamics"]),
    ("Chemistry", "CH", ["Organic Chemistry", "Inorganic Chemistry", "Physical Chemistry", "Biochemistry"]),
    ("Biology", "BI", ["Genetics", "Cell Biology", "Ecology", "Microbiology", "Physiology"]),
    ("Civil Engineering", "CE", ["Statics", "Materials", "Structures", "Hydraulics", "Surveying"]),
    ("Electrical Engineering", "EE", ["Circuits", "Signals", "Electronics", "Power Systems", "Control"]),
    ("Mechanical Engineering", "ME", ["Dynamics", "Fluid Mechanics", "CAD", "Machine Design", "Heat Transfer"]),
    ("Economics", "EC", ["Microeconomics", "Macroeconomics", "Econometrics", "Public Finance"]),
    ("Management", "MG", ["Accounting", "Marketing", "Finance", "Strategy", "HR Management"]),
    ("Law", "LW", ["Civil Law", "Criminal Law", "Constitutional Law", "Commercial Law"]),
    ("Medicine", "MD", ["Anatomy", "Histology", "Pharmacology", "Pathology", "Semiology"]),
    ("Pharmacy", "PY", ["Galenics", "Toxicology", "Pharmacognosy", "Analytical Chemistry"]),
    ("Architecture", "AR", ["Design Studio", "History of Architecture", "Urbanism", "Construction"]),
    ("Arabic Literature", "AL", ["الأدب الجاهلي", "النحو", "البلاغة", "النقد الأدبي"]),
    ("French Studies", "FR", ["Littérature française", "Linguistique", "Phonétique", "Traduction"]),
    ("English Studies", "EN", ["British Literature", "Linguistics", "Translation", "Academic Writing"]),
    ("History", "HI", ["Ancient History", "Medieval History", "Modern History", "Historiography"]),
    ("Geography", "GE", ["Physical Geography", "Cartography", "GIS", "Demography"]),
    ("Psychology", "PS", ["Cognitive Psychology", "Developmental Psychology", "Statistics", "Psychopathology"]),
    ("Sociology", "SO", ["Social Theory", "Research Methods", "Urban Sociology", "Statistics"]),
    ("Philosophy", "PL", ["Logic", "Ethics", "Epistemology", "Philosophy of Science"]),
    ("Agronomy", "AG", ["Soil Science", "Plant Biology", "Agricultural Economics", "Irrigation"]),
    ("Sports Science", "SP", ["Athletics", "Team Sports", "Sports Physiology", "Coaching"]),
    ("Fine Arts", "FA", ["Drawing", "Painting", "Art History", "Sculpture"]),
]
LAB_SUBJECTS = {"Programming", "Databases", "Networks", "Organic Chemistry", "Cell Biology", "Microbiology",
                "Electronics", "Circuits", "CAD", "Optics", "Histology", "Galenics", "GIS"}
GYM_SUBJECTS = {"Athletics", "Team Sports"}
FIRST = ["Amina", "Karim", "Yacine", "Nadia", "Sofiane", "Leïla", "Mehdi", "Samira", "Rachid", "Hind", "Omar",
         "Fatima", "Bilal", "Imane", "Walid", "Zineb", "Hélène", "François", "Émilie", "Jérôme", "Céline", "Benoît",
         "Margaux", "Théo", "Chloé", "Olivier", "James", "Emily", "Michael", "Sarah", "David", "Laura", "Daniel",
         "Hannah", "Robert", "Grace"]
LAST = ["Benali", "Haddad", "Mansouri", "Boudiaf", "Khelifi", "Saidi", "Belkacem", "Zerrouki", "Brahimi", "Toumi",
        "Lefèvre", "Moreau", "Dubois", "Girard", "Rousseau", "Mercier", "Faure", "Lambert", "Smith", "Johnson",
        "Brown", "Taylor", "Wilson", "Clarke", "Evans", "Walker"]
ARABIC = ["أحمد بن يوسف", "مريم العلوي", "خالد منصور", "سارة حداد", "يوسف قاسمي", "ليلى بوزيد", "عمر الفاسي",
          "نور الهدى سعدي", "إبراهيم زروقي", "هدى بلقاسم", "سليم تومي", "رانية خليفي"]


def fake_school(n: int = 100, seed: int = 7) -> Document:
    rnd = random.Random(seed)
    d = Document(institution="Université Fictive des Sciences — جامعة تجريبية", year="2026/27",
                 days=["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday"],
                 terms=make_terms("08:00", 8, 50, 10))
    nt, nd = len(d.terms), len(d.days)

    def slots(k):
        return {(rnd.randrange(nt), rnd.randrange(nd)) for _ in range(k)}

    def afternoon(day):
        return {(t, day) for t in range(nt // 2, nt)}

    # groups: program x year (25 x 4 = 100 at the default size)
    progs = {}
    for i in range(1, n + 1):
        name, code, subjects = PROGRAMS[(i - 1) % len(PROGRAMS)]
        year = (i - 1) // len(PROGRAMS) + 1
        d.epgs[i] = Epg(i, f"{name} — Year {year}")
        progs[i] = (code, year, subjects)
        if year == 4 and rnd.random() < 0.5:  # final-year internships: one afternoon off
            d.epgs[i].blocked = afternoon(rnd.randrange(nd))

    # classes: spread over the groups unevenly, so some groups have several sections and some none
    sizes, sections = {}, {}
    for i in range(1, n + 1):
        g = rnd.randint(1, n) if rnd.random() < 0.4 else i
        code, year, _ = progs[g]
        sections[g] = sections.get(g, 0) + 1
        d.eps[i] = Ep(i, f"{code}{year}-{'ABCDEFGHIJ'[sections[g] - 1]}", g)
        sizes[i] = rnd.randint(18, 60)
        if rnd.random() < 0.08:
            d.eps[i].blocked = slots(rnd.randint(1, 3))
        if rnd.random() < 0.10:
            d.eps[i].limits = rnd.choice([{"student_daily": 5}, {"student_start": 2}, {"student_gaps": 1},
                                          {"student_continuous": 4, "student_days": 4}])

    # rooms
    kinds = ([("Amphi", 120, 300)] * 8 + [("Gym", 60, 80)] * 4 + [("Lab", 16, 30)] * 12
             + [("Computer lab", 20, 32)] * 6 + [("Studio", 20, 30)] * 4)
    kinds += [("Room", 30, 65)] * max(0, n - len(kinds))
    counter, labs, gyms = {}, set(), set()
    for i, (kind, lo, hi) in enumerate(kinds[:n], 1):
        counter[kind] = counter.get(kind, 0) + 1
        name = f"{kind} {counter[kind]}" if kind != "Room" else f"{'ABC'[counter[kind] % 3]}{100 + counter[kind]}"
        d.rooms[i] = Room(i, name, rnd.randint(lo, hi), kind={"Room": "", "Amphi": "Lecture hall"}.get(kind, kind))
        if kind in ("Lab", "Computer lab"):
            labs.add(i)
        if kind == "Gym":
            gyms.add(i)
        if rnd.random() < 0.05:  # maintenance
            d.rooms[i].blocked = afternoon(rnd.randrange(nd))

    # teachers: unique names, some Arabic script
    names = [f"{f} {l}" for f in FIRST for l in LAST]
    rnd.shuffle(names)
    names = ARABIC[:max(1, n // 10)] + names
    for i in range(1, n + 1):
        t = d.teachers[i] = Teacher(i, names[i - 1])
        r = rnd.random()
        if r < 0.10:  # part-timer: whole day off
            day = rnd.randrange(nd)
            t.blocked = {(x, day) for x in range(nt)}
        elif r < 0.20:
            t.blocked = slots(rnd.randint(1, 4))
        if rnd.random() < 0.10:
            t.limits = rnd.choice([{"teacher_daily": 3}, {"teacher_days": 3}, {"teacher_continuous": 2},
                                   {"teacher_daily": 6, "teacher_continuous": 3}])
    pe = rnd.sample(sorted(d.teachers), max(1, n // 25))  # sports teachers only work in gyms
    for t in pe:
        d.teachers[t].allowed_rooms = set(gyms) or None

    # courses
    load = dict.fromkeys(d.teachers, 0)
    others = [t for t in d.teachers if t not in pe]

    def teacher(subject, lessons):
        pool = pe if subject in GYM_SUBJECTS and gyms else others
        t = min(pool, key=lambda k: (load[k] + rnd.random() * 3))
        load[t] += lessons
        return t

    used, cid = set(), 0

    def add(ep, subject, lessons, students, **kw):
        nonlocal cid
        cid += 1
        c = d.courses[cid] = Course(cid, subject, ep, kw.pop("teacher", None) or teacher(subject, lessons),
                                    lessons=lessons, students=students, **kw)
        used.add((ep, subject))
        return c

    def subject_for(ep):
        free = [s for s in progs[d.eps[ep].epg_id][2] if (ep, s) not in used]
        return rnd.choice(free) if free else None

    by_group = {}
    for e in d.eps.values():
        by_group.setdefault(e.epg_id, []).append(e.id)
    amphis = {r.id for r in d.rooms.values() if r.name.startswith("Amphi")}

    # joint lectures: two sections of one group, same teacher, one amphitheatre
    for g, eps in by_group.items():
        if cid >= n * 0.16 or len(eps) < 2 or not amphis:
            continue
        a, b = eps[:2]
        s = subject_for(a)
        if not s or (b, s) in used:
            continue
        ls = rnd.choice((2, 3))
        x = add(a, s, ls, sizes[a])
        y = add(b, s, ls, sizes[b], teacher=x.teacher_id)
        x.hold_together, y.hold_together = [y.id], [x.id]

    # lab halves: the class splits into A and B, which may run in parallel
    lab_eps = [e for e in d.eps if any(s in LAB_SUBJECTS for s in progs[d.eps[e].epg_id][2])]
    rnd.shuffle(lab_eps)
    for e in lab_eps:
        if cid >= n * 0.30 or not labs:
            break
        s = next((s for s in progs[d.eps[e].epg_id][2] if s in LAB_SUBJECTS and (e, s) not in used), None)
        if not s:
            continue
        for grp in "AB":
            add(e, s, 2, sizes[e] // 2, group=grp, allowed_rooms=set(labs), blocks=[2, 1, 1])

    # ordinary courses, every class first, then extra subjects at random
    order = list(d.eps)
    while cid < n:
        e = order.pop(0) if order else rnd.choice(list(d.eps))
        s = subject_for(e)
        if not s:
            continue
        ls = rnd.choices((1, 2, 3, 4, 5), (1, 3, 4, 3, 1))[0]
        kw = {}
        if s in GYM_SUBJECTS and gyms:
            kw["room_kind"] = "Gym"
        elif rnd.random() < 0.08 and ls >= 2:
            kw["blocks"] = [2, 1, ls // 2]  # double periods
        add(e, s, ls, min(sizes[e], 300), **kw)

    d.params = {"student_gaps": 2, "teacher_daily": 5}
    d.weights = {"student_gaps": 2.0, "teacher_continuous": 1.5, "course_blocks": 0.5}

    # a partial timetable: about a third of the lessons placed, a third of those locked
    lessons = [c.id for c in d.courses.values() for _ in range(c.lessons)]
    rnd.shuffle(lessons)
    for c in lessons[:len(lessons) // 3]:
        if d.unallocated(c) <= 0:
            continue  # a hold-together partner already placed it
        for _ in range(20):
            t, dy = rnd.randrange(nt), rnd.randrange(nd)
            _, new, errs = plan_place(d, c, t, dy)
            if not errs:
                lock = rnd.random() < 0.33
                for p in new:
                    p.locked = lock
                d.placements += new
                break
    return d


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="examples/fake_university_100.json")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    doc = fake_school(a.n, a.seed)
    if problems := audit(doc):
        raise SystemExit("generated an invalid document:\n" + "\n".join(problems[:20]))
    io.save(doc, a.out)
    print(f"{a.out}: {len(doc.epgs)} groups, {len(doc.eps)} classes, {len(doc.teachers)} teachers, "
          f"{len(doc.rooms)} rooms, {len(doc.courses)} courses, "
          f"{sum(c.lessons for c in doc.courses.values())} lessons, {len(doc.placements)} placed "
          f"({sum(p.locked for p in doc.placements)} locked)")
