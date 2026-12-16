"""Plain-language bill summaries built from fixed sentence templates (no AI, no paid service).

Every sentence is filled only with facts from the official record already in the
database: the bill's title and summary, sponsors, the laws its title names, its
place in the process, and officially announced hearings and floor calendars.
Nothing is guessed: a part we cannot fill from the record is left out.
"""

from __future__ import annotations

import re
from datetime import date

from ndwatch.explain import about_line, kind_name
from ndwatch.timeutil import local_date, utcnow

_CHAMBER_TITLE = {"House": "Rep.", "Senate": "Sen."}


def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _day(d: date) -> str:
    return f"{d:%A}, {d:%B} {d.day}, {d.year}"


def _person(name: str) -> str:
    """'Rep. Tveit, Bill' -> 'Rep. Bill Tveit'."""
    m = re.match(r"^((?:Rep|Sen)\.\s+)?([^,]+),\s*(.+)$", name.strip())
    return f"{m.group(1) or ''}{m.group(3)} {m.group(2)}" if m else name.strip()


def _sponsor_phrase(sponsors: list[dict]) -> str:
    if not sponsors:
        return ""
    primary = [s for s in sponsors if s.get("primary")] or sponsors[:1]
    p = primary[0]
    name = (p.get("name") or "").strip()
    if (p.get("type") or "").lower() == "committee":
        who = name if name.lower().startswith("the ") else f"the {name}"
        if "committee" not in who.lower():
            who += " committee"
    else:
        who = _person(name)
        detail = [x for x in [p.get("party"), f"District {p['district']}" if p.get("district") else None] if x]
        if detail:
            who += f" ({', '.join(detail)})"
    others = len(sponsors) - 1
    if others > 0:
        who += f" and {others} other sponsor{'s' if others != 1 else ''}"
    return who


def _law_phrase(law: list[dict], enacted: bool) -> str:
    groups: dict[str, list[dict]] = {}
    for x in law:
        groups.setdefault(x["action"], []).append(x)

    def named(xs: list[dict]) -> str:
        shown = [f"{x['label']} ({x['name']})" if x.get("name") else x["label"] for x in xs[:2]]
        more = len(xs) - len(shown)
        return _join(shown + ([f"{more} more"] if more > 0 else []))

    # (would ..., does ...)
    verbs = {"change": ("change", "changes"), "add": ("add new law to", "adds new law to"),
             "repeal": ("repeal", "repeals"), "suspend": ("suspend", "suspends")}
    parts = []
    for action, (future, past) in verbs.items():
        xs = groups.get(action)
        if not xs:
            continue
        verb = past if enacted else future
        if action == "change":
            n = len(xs)
            parts.append(f"{verb} {'an existing law' if n == 1 else f'{n} existing laws'}: {named(xs)}")
        else:
            parts.append(f"{verb} {named(xs)}")
    if not parts:
        return ""
    # Parts can contain commas, so separate them with semicolons.
    text = parts[0] if len(parts) == 1 else "; ".join(parts[:-1]) + f"; and {parts[-1]}"
    return f"As passed, it {text}." if enacted else f"If passed, it would {text}."


def _extras(changes: list[str], enacted: bool) -> str:
    joined = " ".join(changes).lower()
    flags = [(future, past) for key, future, past in [
        ("penalty", "set a penalty for breaking its rules", "sets a penalty for breaking its rules"),
        ("appropriation", "spend state money", "spends state money"),
        ("study", "call for a study", "calls for a study"),
    ] if key in joined]
    if not flags:
        return ""
    if enacted:
        return f"It also {_join([p for _, p in flags])}."
    return f"It would also {_join([f for f, _ in flags])}."


def _status_sentence(d: dict, today: date) -> str:
    path = d["path"]
    outcome = d.get("outcome")
    dated = [a["date"] for a in d.get("actions") or [] if a.get("date")]
    last = max(dated) if dated else None
    when = f". Its last official action was on {_day(local_date(last))}" if last else ""
    if outcome == "became_law":
        return f"It became law{when}."
    if outcome == "vetoed":
        return f"The Governor vetoed it{when}."
    if outcome == "failed":
        return f"It did not pass{when}."
    if outcome == "withdrawn":
        return f"Its sponsor withdrew it{when}."
    if outcome == "adopted":
        if path.constitutional:
            return "Both chambers approved it, so it goes to the voters at a statewide election."
        return f"It was adopted{when}."
    if not d.get("session_current"):
        return f"It did not finish the process; its last official step was “{d.get('last_action') or 'not listed'}”{when}."
    floor = [f for f in d.get("floor", []) if f.get("date") and f["date"] >= today]
    if floor:
        f = floor[-1]
        what = "for a final vote" if f["final"] else f"under “{f['order']}”"
        return (f"Right now it is at this step: {path.stage_label.lower()}. It is on the {f['chamber']} floor "
                f"calendar for {_day(f['date'])}, {what}.")
    upcoming = [h for h in d.get("hearings", []) if h.get("upcoming") and not h.get("removed")]
    if upcoming:
        h = upcoming[0]
        kind = "a public hearing" if h["public"] else "a committee meeting"
        where = f" in the {h['committee']}" if h.get("committee") else ""
        return (f"Right now it is at this step: {path.stage_label.lower()}. {kind.capitalize()} is scheduled for "
                f"{_day(local_date(h['when']))}{where}.")
    return f"Right now it is at this step: {path.stage_label.lower()}. No next step has been officially announced."


def plain_summary(d: dict, changes: list[str] | None = None, today: date | None = None,
                  include_subject: bool = True) -> list[str]:
    """A short plain-language summary as a list of sentences, from a `bill_detail` dict.

    `include_subject=False` leaves out "It deals with ...", for pages that already show
    the official subject as a heading."""
    today = today or local_date(utcnow())
    enacted = d.get("outcome") == "became_law"
    words = kind_name(d.get("kind")).split()
    kind = " ".join(w if w in ("House", "Senate") else w.lower() for w in words)
    origin = {"H": "House", "S": "Senate"}.get((d.get("name") or " ")[0])
    sentence = f"{d['name']} is a {kind}"
    if origin in ("House", "Senate") and not kind.startswith(origin):
        sentence += f" introduced in the {origin}"
    if d.get("session_name"):
        sentence += f" during the {d['session_name']}"
    who = _sponsor_phrase(d.get("sponsors") or [])
    if who:
        sentence += f" by {who}"
    out = [sentence + "."]
    about = about_line(d.get("summary"), d.get("title"))
    if include_subject and not about.startswith("The official record"):
        out.append(re.sub(r"^This (bill|is a)", lambda m: "It" if m.group(1) == "bill" else "It is a", about))
    is_resolution = "R" in (d.get("kind") or "")[1:] and not d["path"].constitutional
    law = _law_phrase(d.get("law") or [], enacted)
    if law:
        out.append(law)
    elif is_resolution:
        out.append("As a resolution, it states the Legislature's position or makes a request; it does not change state law.")
    extra = _extras(changes or [], enacted)
    if extra:
        out.append(extra)
    out.append(_status_sentence(d, today))
    return out
