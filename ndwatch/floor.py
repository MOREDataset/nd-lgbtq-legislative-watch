"""Collect the House and Senate daily floor calendars and record which bills are on them.

Runs only while a session is in progress (the official data marks it current and its
start date has passed). Each run reads the session's "Printable Daily Calendars" page
(one small HTML page), downloads calendars not seen before (newest first, a few per
run), and re-reads today's and future calendars in case they are revised.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DbSession

from ndwatch.db.schema import Bill, Event, FloorCalendar, FloorCalendarItem, Session
from ndwatch.events import HIGH, MEDIUM
from ndwatch.ingest import EventSpec, EventWriter
from ndwatch.sources.calendars import (
    CHAMBERS,
    explain_order,
    find_report_links,
    index_url,
    parse_calendar_report,
    parse_report_url,
    report_url,
)
from ndwatch.sources.http import Fetcher
from ndwatch.sources.pages import extract_pdf_text
from ndwatch.timeutil import fmt_date, local_date, local_to_utc, utcnow

log = logging.getLogger("ndwatch.floor")

MAX_CALENDARS_PER_RUN = 12
# After a session's last calendar, keep checking its page only twice a day.
QUIET_AFTER = timedelta(days=10)


def sessions_in_progress(db: DbSession, today: date) -> list[Session]:
    return [s for s in db.scalars(select(Session).where(Session.current.is_(True)))
            if s.start and s.start <= today and s.folder]


def collect_floor_calendars(factory, fetcher: Fetcher, report, now: datetime | None = None) -> None:
    now = now or utcnow()
    today = local_date(now)
    with factory() as db:
        sessions = [(s.id, s.assembly_id, s.folder, s.name) for s in sessions_in_progress(db, today)]
    if not sessions:
        report.notes.append("Floor calendars: no session in progress")
        return
    for sid, assembly, folder, name in sessions:
        try:
            _collect_session(factory, fetcher, report, now, today, sid, assembly, folder, name)
        except Exception as exc:  # pragma: no cover - defensive: never fail the whole run
            log.exception("floor calendars failed")
            report.errors.append(f"Floor calendars ({name}): {type(exc).__name__}: {exc}")


def _collect_session(factory, fetcher, report, now, today, sid, assembly, folder, name) -> None:
    from ndwatch.monitor import _last_ok_check, _record_check  # avoid an import cycle

    source = f"floor_calendars:{sid}"
    with factory() as db:
        known = {c.id: c for c in db.scalars(select(FloorCalendar).where(FloorCalendar.session_id == sid))}
        latest = max((c.cal_date for c in known.values() if c.cal_date), default=None)
        last = _last_ok_check(db, source)
        if latest and latest < today - QUIET_AFTER and last and now - last.checked_at < timedelta(hours=12):
            return

    url = index_url(assembly, folder)
    f = fetcher.get(url)
    if not f.ok and f.status == 404:
        # Not published (yet) for this session: nothing to read, and nothing is broken.
        report.notes.append(f"Floor calendars ({name}): no calendar list published")
        return
    with factory() as db:
        _record_check(db, report.run_id, source, f)
        db.commit()
    if not f.ok:
        report.errors.append(f"Floor calendar list unavailable ({name}): {f.error}")
        return
    links = find_report_links(f.text, url)

    # The list shows each day's main calendar. A second calendar the same day ("-01")
    # is not listed, so also look for one on the newest day of each chamber.
    wanted: list[str] = []
    newest: dict[str, int] = {}
    for link in links:
        chamber, day, _ = parse_report_url(link)
        newest[chamber] = max(newest.get(chamber, 0), day)
    for link in sorted(links, key=lambda u: -parse_report_url(u)[1]):
        cid = _calendar_id(sid, link)
        c = known.get(cid)
        if c is None or c.cal_date is None or c.cal_date >= today:
            wanted.append(link)
    for chamber, day in newest.items():
        extra = report_url(assembly, folder, chamber, day, 1)
        c = known.get(_calendar_id(sid, extra))
        if c is None or c.cal_date is None or c.cal_date >= today:
            wanted.append(extra)

    fetched = added = 0
    for link in wanted[:MAX_CALENDARS_PER_RUN]:
        r = fetcher.get(link)
        if not r.ok:
            if r.status != 404 and not link.endswith("-01.pdf"):
                report.errors.append(f"Floor calendar {link.rsplit('/', 1)[-1]}: {r.error}")
            continue
        fetched += 1
        with factory() as db:
            added += _store_calendar(db, sid, link, r.content, r.sha256, now, today)
            db.commit()
    if wanted or links:
        report.notes.append(
            f"Floor calendars ({name}): {len(links)} listed, {fetched} read, {added} bill listings stored"
            + (f", {len(wanted) - MAX_CALENDARS_PER_RUN} left for later runs" if len(wanted) > MAX_CALENDARS_PER_RUN else "")
        )


def _calendar_id(sid: str, link: str) -> str:
    chamber, day, seq = parse_report_url(link)
    return f"{sid}:{chamber}:{day}" + (f"-{seq:02d}" if seq else "")


def _store_calendar(db: DbSession, sid: str, link: str, content: bytes, sha: str, now: datetime, today: date) -> int:
    cid = _calendar_id(sid, link)
    chamber, day, seq = parse_report_url(link)
    cal = db.get(FloorCalendar, cid)
    if cal is not None and cal.content_sha256 == sha:
        cal.checked_at = now
        return 0
    pdf = extract_pdf_text(content)
    if not pdf.ok or not pdf.text:
        log.warning("floor calendar %s unreadable: %s", link, pdf.error)
        return 0
    parsed = parse_calendar_report(pdf.text)
    if cal is None:
        cal = FloorCalendar(id=cid, session_id=sid, chamber=chamber, day=day, seq=seq or 0, url=link,
                            first_seen_at=now, checked_at=now)
        db.add(cal)
    cal.cal_date = parsed.cal_date
    cal.starts_at = local_to_utc(datetime.combine(parsed.cal_date, parsed.starts_at)) if parsed.cal_date and parsed.starts_at else None
    cal.content_sha256 = sha
    cal.checked_at = now
    cal.items_count = len(parsed.items)
    db.execute(delete(FloorCalendarItem).where(FloorCalendarItem.calendar_id == cid))
    db.flush()

    bills = {b.uid: b for b in db.scalars(select(Bill).where(Bill.uid.in_([f"{sid}:{i.bill_key}" for i in parsed.items])))}
    writer = EventWriter(db, None)
    for it in parsed.items:
        uid = f"{sid}:{it.bill_key}"
        db.add(FloorCalendarItem(
            calendar_id=cid, bill_uid=uid, order_number=it.order_number, order_name=it.order_name[:120],
            amended=it.amended, emergency=it.emergency, carried_over=it.carried_over,
            committee=(it.committee or None) and it.committee[:20],
            recommendation=(it.recommendation or None) and it.recommendation[:120],
            committee_vote=it.committee_vote, comment=(it.comment or None) and it.comment[:200],
        ))
        bill = bills.get(uid)
        if bill is not None and parsed.cal_date is not None:
            _emit(db, writer, bill, chamber, it, parsed.cal_date, cal.starts_at, link, today)
    return len(parsed.items)


def _emit(db, writer, bill, chamber, it, cal_date, starts_at, link, today) -> None:
    order = it.order_number if it.order_number is not None else it.order_name
    base = f"{bill.uid}:floor:{chamber}:{order}:"
    if it.carried_over and db.scalar(select(Event.id).where(Event.dedupe_key.like(base + "%")).limit(1)):
        return  # already announced when it first appeared on the calendar
    meaning, final = explain_order(it.order_number, it.order_name, chamber)
    body = CHAMBERS[chamber]
    when = starts_at or local_to_utc(datetime.combine(cal_date, time(12, 0)))
    day = fmt_date(when, date_only=True)
    rec = ""
    if it.recommendation:
        rec = f" Committee recommendation: {it.recommendation}" + (f" ({it.committee_vote} yes-no-absent)" if it.committee_vote else "") + "."
    writer.emit(
        EventSpec(
            dedupe_key=base + cal_date.isoformat(),
            kind="floor_calendar",
            importance=HIGH if final else MEDIUM,
            bill_uid=bill.uid,
            title=f"{bill.name} is on the {body} floor calendar for {day}."
            + (" The full " + body + " is expected to vote on passing it." if final else ""),
            detail=f"{meaning}{rec} A bill on the calendar is expected to come up that day, but it can be "
                   "carried over to a later day.",
            event_date=when,
            event_date_only=starts_at is None,
            source_url=link,
            source_label=f"{body} daily calendar (ndlegis.gov)",
        ),
        backfill=cal_date < today or bill.outcome is not None,
    )
