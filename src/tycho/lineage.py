"""Lines of descent drawn from a gazetteer.

A map spec can ask for one line of a family:

    lineage:
      from: carl-philipp-emanuel-bach  # the youngest person on the line
      follow: father             # father | mother | surname (parent sharing the start's surname)
      generations: 10
      others: secondary          # secondary | none: the line's other recorded places

Tycho walks up the parent links the genealogy tool exported (the optional
``people``/``links`` blocks of ``genealogy-place-mentions/1``), takes each
person's birth or baptism place (else their earliest dated place) as their
anchor, and draws the line as schematic moves from each ancestor's anchor to
the next generation's. A move's line style follows the parent-child link's
grade, so an inferred link never looks like a documented one.
"""
from __future__ import annotations

from .spec import Journey, Place

GRADE_STATUS = {"documented": "documented", "probable": "reported", "inferred": "reported"}
BIRTHLIKE = ("birth", "baptism")


def _parents(links: list[dict]) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for r in links:
        out.setdefault(r["child"], []).append((r["parent"], r.get("grade") or "candidate"))
    return out


def walk(start: str, people: dict, links: list[dict], follow: str = "father", generations: int = 12):
    """[(person, grade of the link to their child below)] from start upward."""
    parents = _parents(links)
    surname = (people.get(start) or {}).get("surname", "").lower()
    chain: list[tuple[str, str | None]] = [(start, None)]
    cur = start
    for _ in range(generations - 1):
        cands = parents.get(cur) or []
        pick = None
        for pid, grade in cands:
            p = people.get(pid) or {}
            if follow == "father" and p.get("sex") == "M":
                pick = (pid, grade)
            elif follow == "mother" and p.get("sex") == "F":
                pick = (pid, grade)
            elif follow == "surname" and surname and p.get("surname", "").lower() == surname:
                pick = (pid, grade)
            if pick:
                break
        if pick is None or pick[0] in {c for c, _ in chain}:
            break
        chain.append(pick)
        cur = pick[0]
    return chain


def _anchor(person: str, places: list[Place]):
    """(place, year, event) for a person: birth/baptism first, else earliest dated."""
    best = None
    for p in places:
        for m in p.meta.get("mention_index") or []:
            if m["person"] != person:
                continue
            key = (0 if m["event"] in BIRTHLIKE else 1, m.get("year") or 9999)
            if best is None or key < best[0]:
                best = (key, p, m.get("year"), m["event"])
    return (best[1], best[2], best[3]) if best else (None, None, None)


def apply(cfg: dict, places: list[Place], lineage: dict) -> tuple[list[Place], list[Journey], list[dict]]:
    people, links = lineage.get("people") or {}, lineage.get("links") or []
    if not links:
        raise ValueError("lineage: the gazetteer has no parent links (re-export mentions with a tool that writes "
                         "the optional people/links blocks)")
    start = cfg["from"]
    if start not in people:
        raise ValueError(f"lineage: {start!r} is not in the exported people (living people are never exported)")
    chain = walk(start, people, links, cfg.get("follow", "father"), int(cfg.get("generations", 12)))
    chain = list(reversed(chain))  # eldest first
    rows, anchors = [], []
    for i, (pid, _) in enumerate(chain):
        place, year, event = _anchor(pid, places)
        # The grade shown on a move is that of the link between this person and the next generation down.
        grade_down = chain[i][1]  # walk() stores on each parent the grade of its link to the child below
        name = (people.get(pid) or {}).get("name", pid)
        rows.append({"person": pid, "name": name, "place": place.name if place else None, "year": year,
                     "event": event, "link_to_child": grade_down})
        if place is not None:
            anchors.append((place, pid, name, year, event, i))
    if not anchors:
        raise ValueError(f"lineage from {start!r}: no one on the line has a located place")

    keep: dict[str, Place] = {}
    notes: dict[str, list[str]] = {}
    for place, pid, name, year, event, i in anchors:
        keep[place.id] = place
        place.role = "focus"
        tag = {"birth": "b.", "baptism": "bp."}.get(event, "")
        # Generation number along the line (1 = eldest), so the order reads without the arcs.
        notes.setdefault(place.id, []).append(f"{i + 1}. {name}" + (f", {tag} {year}" if year and tag else
                                                                    (f", {year}" if year else "")))
    for pid_, n in notes.items():
        keep[pid_].note = "; ".join(n)  # the renderer sets one person per line when it is long
    if cfg.get("others", "secondary") == "secondary":
        line = {pid for pid, _ in chain}
        for p in places:
            if p.id not in keep and line & set(p.meta.get("person_ids") or []):
                p.role, p.note = "secondary", ""
                keep[p.id] = p

    order = ["documented", "probable", "inferred", "compiled-only", "candidate"]
    journeys = []
    for (a, *_, ia), (b, *__, ib) in zip(anchors, anchors[1:]):
        if a.id == b.id:
            continue
        # Weakest link between the two anchored generations (people without a place are skipped over).
        grades = [chain[k][1] or "candidate" for k in range(ia, ib)]
        weakest = max(grades, key=lambda g: order.index(g) if g in order else len(order))
        journeys.append(Journey(src=a.id, dst=b.id, status=GRADE_STATUS.get(weakest, "candidate")))
    return list(keep.values()), journeys, rows
