"""North Dakota Century Code: which existing laws a bill would change.

Bill titles name the Century Code sections and chapters they amend, add to, or repeal
("to amend and reenact section 15.1-06-21 of the North Dakota Century Code"). We read
those citations from the official title and look up their official names in the
Legislature's Century Code file (`/api/data/century_code.json`, about 70 MB).

To keep the free database small and its data transfer low:
- the big file is downloaded on GitHub's runner at most once a week (or once a day
  when a newly tracked bill cites a section whose current wording we have not stored);
- only names and links are stored for every title, chapter and section (written again
  only when the official file's "last_updated" changes);
- the current wording (a short excerpt) is stored only for sections cited by tracked bills.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select

from ndwatch.config import BASE_URL
from ndwatch.db.schema import Bill, CenturyCode, SourceFact
from ndwatch.timeutil import utcnow

log = logging.getLogger("ndwatch.century_code")

CENTURY_CODE_URL = f"{BASE_URL}/api/data/century_code.json"
REFRESH = timedelta(days=7)
RETRY = timedelta(days=1)
EXCERPT_CHARS = 700

_ACTION_RE = re.compile(r"\bto\s+(amend and reenact|create and enact|repeal|suspend)\b", re.I)
_CITE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?(?![\d.-])")
_TITLE_RE = re.compile(r"\bnew chapters? to title\s+(\d+(?:\.\d+)?)\b", re.I)

ACTIONS = {
    "amend and reenact": ("change", "Changes"),
    "create and enact": ("add", "Adds new law to"),
    "repeal": ("repeal", "Repeals"),
    "suspend": ("suspend", "Suspends"),
}


@dataclass(frozen=True)
class Citation:
    action: str  # change | add | repeal | suspend
    verb: str  # plain words for the action
    kind: str  # title | chapter | section
    key: str  # "15.1-06-21", "43-41", "t:15"
    title_num: str
    chapter_key: str | None  # "15.1-06" for a section or chapter

    @property
    def label(self) -> str:
        if self.kind == "section":
            return f"Section {self.key}"
        if self.kind == "chapter":
            return f"Chapter {self.key}"
        return f"Title {self.title_num}"

    @property
    def url(self) -> str | None:
        """The official Century Code PDF (one per chapter)."""
        if not self.chapter_key:
            return None
        t, c = self.chapter_key.split("-", 1)
        return f"{BASE_URL}/cencode/t{t.replace('.', '-')}c{c.replace('.', '-')}.pdf"


def cited_law(title: str | None) -> list[Citation]:
    """Century Code sections, chapters and titles named in an official bill title, with
    what the bill does to each. Facts come only from the title."""
    if not title:
        return []
    t = re.sub(r"\s+", " ", title)
    marks = list(_ACTION_RE.finditer(t))
    out: list[Citation] = []
    for i, m in enumerate(marks):
        segment = t[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(t)]
        segment = re.split(r"\brelating to\b", segment, maxsplit=1, flags=re.I)[0]
        action, verb = ACTIONS[m.group(1).lower()]
        for c in _CITE_RE.finditer(segment):
            tn, ch, sec = c.group(1), c.group(2), c.group(3)
            chapter = f"{tn}-{ch}"
            if sec:
                out.append(Citation(action, verb, "section", f"{chapter}-{sec}", tn, chapter))
            else:
                out.append(Citation(action, verb, "chapter", chapter, tn, chapter))
        for c in _TITLE_RE.finditer(segment):
            out.append(Citation(action, verb, "title", f"t:{c.group(1)}", c.group(1), None))
    seen: set[tuple[str, str]] = set()
    result = []
    for c in out:
        if (c.action, c.key) not in seen:
            seen.add((c.action, c.key))
            result.append(c)
    return result


def lookup_keys(cites: list[Citation]) -> set[str]:
    """Rows to read for these citations: each one, its chapter, and its title."""
    keys: set[str] = set()
    for c in cites:
        keys.add(c.key)
        if c.chapter_key:
            keys.add(c.chapter_key)
        keys.add(f"t:{c.title_num}")
    return keys


# ------------------------------------------------------------------ official file


def code_rows(data: dict) -> list[dict]:
    """Flatten the official file into rows (names and links only, no text)."""
    rows: list[dict] = []
    for tnum, t in (data.get("titles") or {}).items():
        tnum = str(t.get("title_num") or tnum)
        rows.append({"id": f"t:{tnum}", "kind": "title", "name": (t.get("title_name") or "")[:300],
                     "url": None, "repealed": False})
        for cnum, c in (t.get("chapters") or {}).items():
            cid = c.get("id") or f"{tnum}-{c.get('chapter_num') or cnum}"
            url = c.get("source_url")
            rows.append({"id": cid[:40], "kind": "chapter", "name": (c.get("chapter_title") or "")[:300],
                         "url": url, "repealed": bool(c.get("repealed"))})
            for snum, s in (c.get("sections") or {}).items():
                sid = s.get("id") or f"{cid}-{s.get('section_num') or snum}"
                name = re.sub(r"\s+", " ", s.get("title") or "").strip()
                rows.append({"id": sid[:40], "kind": "section", "name": name[:300], "url": url,
                             "repealed": name.lower().startswith(("repealed", "superseded"))})
    return rows


def section_texts(data: dict, keys: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in (data.get("titles") or {}).values():
        for c in (t.get("chapters") or {}).values():
            for s in (c.get("sections") or {}).values():
                if s.get("id") in keys:
                    text = re.sub(r"\s+", " ", s.get("text") or "").strip()
                    # The file runs numbered subsections together ("1.A board"); add the space back.
                    out[s["id"]] = re.sub(r"(?<![\d.])(\d{1,2}|[a-z])\.(?=[A-Z])", r"\1. ", text)
    return out


def excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + " …"


# ------------------------------------------------------------------ monitor step


def refresh_century_code(factory, fetcher, report, now: datetime | None = None) -> None:
    from ndwatch.db.schema import SourceCheck, source_key
    from ndwatch.monitor import _record_check, _relevant_uids, set_fact  # avoid an import cycle

    now = now or utcnow()
    with factory() as db:
        tracked = _relevant_uids(db)
        titles = list(db.scalars(select(Bill.title).where(Bill.uid.in_(tracked)))) if tracked else []
        cites = [c for t in titles for c in cited_law(t)]
        sections = {c.key for c in cites if c.kind == "section"}
        have = db.execute(select(CenturyCode.id, CenturyCode.excerpt).where(CenturyCode.id.in_(sections))).all() if sections else []
        need_text = {i for i, ex in have if ex is None}
        empty = not db.scalar(select(func.count()).select_from(CenturyCode))
        checks = db.scalars(select(SourceCheck).where(SourceCheck.source == source_key("century_code"))
                            .order_by(SourceCheck.checked_at.desc()).limit(10)).all()
        last_try = checks[0].checked_at if checks else None
        last_ok = next((c.checked_at for c in checks if c.ok), None)
    due = (empty or last_ok is None or now - last_ok >= REFRESH
           or (need_text and (last_try is None or now - last_try >= RETRY)))
    if not due:
        return

    f = fetcher.get(CENTURY_CODE_URL)
    try:
        data = json.loads(f.content) if f.ok else None
        error = None if f.ok else f.error
    except ValueError as exc:
        data, error = None, f"not valid JSON: {exc}"
    with factory() as db:
        _record_check(db, report.run_id, "century_code", f, error)
        db.commit()
    if data is None:
        if f.status != 404:
            report.errors.append(f"Century Code file unavailable: {error}")
        return

    with factory() as db:
        stamp = str(data.get("last_updated") or "")
        prev = db.get(SourceFact, "century_code_last_updated")
        rewritten = 0
        if empty or prev is None or prev.value != stamp:
            rows = code_rows(data)
            db.execute(delete(CenturyCode))
            for i in range(0, len(rows), 2000):
                db.execute(CenturyCode.__table__.insert(), rows[i: i + 2000])
            rewritten = len(rows)
            need_text = sections  # the wording may have changed: store it again
        texts = section_texts(data, need_text)
        for sid, text in texts.items():
            row = db.get(CenturyCode, sid)
            if row is not None:
                row.excerpt = excerpt(text)
        set_fact(db, "century_code_last_updated", stamp, CENTURY_CODE_URL, now)
        db.commit()
    report.notes.append(
        f"Century Code (updated {stamp[:10]}): "
        + (f"{rewritten} titles, chapters and sections indexed; " if rewritten else "index unchanged; ")
        + f"current wording stored for {len(texts)} cited sections"
    )
