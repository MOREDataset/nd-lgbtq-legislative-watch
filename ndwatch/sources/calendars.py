"""House and Senate floor calendars ("Printable Daily Calendars").

The JSON API has no floor calendars. During a session the Legislature publishes one
PDF per chamber per legislative day, for example

    /assembly/69-2025/regular/calendar-reports/hr-calendar-report-33.pdf   (House, day 33)
    /assembly/69-2025/regular/calendar-reports/sr-calendar-report-33.pdf   (Senate, day 33)
    /assembly/69-2025/regular/calendar-reports/hr-calendar-report-57-01.pdf (a second House
                                                                              calendar on day 57)

and lists the main calendar of each day on `calendar-reports.html` in the same folder
(days below 10 are written "01".."09"; the "-01" extra calendars are not listed there). Each PDF starts with a
table per "order of business" (e.g. "11th Order - Second Reading of Bills and
Resolutions"), one row per bill: flags (A = amended, E = emergency, * = carried over),
bill, LC number, sponsor/carrier, committee, recommendation, committee vote, comment.
The rest of the PDF repeats each bill with its history; we only read the tables.

A bill on the calendar is *expected* to come up that day; it can be carried over or
moved. We never present it as a certain vote time.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ndwatch.config import BASE_URL

CHAMBERS = {"H": "House", "S": "Senate"}
_PREFIX = {"H": "hr", "S": "sr"}

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATE_RE = re.compile(rf"^({_MONTHS})\s+(\d{{1,2}}),\s+(\d{{4}})(?:\W+(\d{{1,2}}:\d{{2}}\s*[AP]M))?")
_CHAMBER_RE = re.compile(r"^(House|Senate)\s+Calendar$")
_DAY_RE = re.compile(r"^Day\s+(\d+)$")
_CONVENE_RE = re.compile(r"^(House|Senate)\s+convenes\s+at:\s*(\d{1,2}:\d{2}(?:\s*[AP]M)?)", re.I)
_ORDER_RE = re.compile(r"^(\d+)(?:st|nd|rd|th)\s+Order\W+(.+)$")
_OTHER_BUSINESS_RE = re.compile(r"^Other Business\W+(.+)$")
_FLAGS_RE = re.compile(r"^[AE*](?:\s+[AE*])*$")
_BILL_RE = re.compile(r"^(HB|SB|HCR|SCR|HR|SR|HJR|SJR|HMR|SMR|HCMR|SCMR)\s+(\d{4})$")
_LC_RE = re.compile(r"^\d{2}\.\d{4}\.\d{5}$")
_VOTE_RE = re.compile(r"^(\d+)-(\d+)-(\d+)$")
_COMMITTEE_RE = re.compile(r"^[A-Z]{2,8}$")
_HEADER_CELLS = {"Bill", "LC Number", "Primary", "Carrier", "Committee", "Recommendation", "Vote", "Comment",
                 "Chamber", "Member", "Reported Back"}
_FOOTER_RE = re.compile(r"^(Bill LC Number|A = Amended|E = Emergency Measure|\* = Carried Over|Page \d+ of \d+|Addendum|"
                        r"\d{4} Regular Session|\d{4} Special Session|State of North Dakota|\d+(?:st|nd|rd|th) Legislative Assembly|"
                        r"Today's Calendar|.*Floor Session$)")
_ROW_RE = re.compile(
    r"^(?P<flags>(?:[AE*]\s+)*)(?P<bill>(?:HB|SB|HCR|SCR|HR|SR|HJR|SJR|HMR|SMR|HCMR|SCMR)\s+\d{4})\s+"
    r"(?P<lc>\d{2}\.\d{4}\.\d{5})(?:\s+(?P<rest>.*))?$"
)
_REST_RE = re.compile(r"^(?P<people>.*?)\s*\b(?P<cmte>[A-Z]{2,8})\b\s*(?P<after>.*)$")
_VOTE_IN_RE = re.compile(r"(?:^|\s)(\d+-\d+-\d+)(?:\s|$)")
_REPORT_LINK_RE = re.compile(r"/calendar-reports/([hs])r-calendar-report-(\d+)(?:-(\d+))?\.pdf$", re.I)


@dataclass
class CalendarItem:
    bill: str  # "HB 1430"
    order_number: int | None
    order_name: str
    amended: bool = False
    emergency: bool = False
    carried_over: bool = False
    lc_number: str | None = None
    people: list[str] = field(default_factory=list)  # primary sponsor and/or carrier, as printed
    committee: str | None = None
    recommendation: str | None = None
    committee_vote: str | None = None  # "8-4-1" = yes-no-absent
    comment: str | None = None

    @property
    def bill_key(self) -> str:
        return self.bill.replace(" ", "")


@dataclass
class CalendarReport:
    chamber: str | None  # "H" or "S"
    day: int | None
    cal_date: date | None
    starts_at: time | None  # first time the chamber convenes, Central time
    items: list[CalendarItem]


def report_url(assembly_year: str, folder: str, chamber: str, day: int, seq: int | None = None) -> str:
    suffix = f"-{seq:02d}" if seq else ""
    return (f"{BASE_URL}/assembly/{assembly_year}/{folder}/calendar-reports/"
            f"{_PREFIX[chamber]}-calendar-report-{day:02d}{suffix}.pdf")


def index_url(assembly_year: str, folder: str) -> str:
    return f"{BASE_URL}/assembly/{assembly_year}/{folder}/calendar-reports/calendar-reports.html"


def parse_report_url(url: str) -> tuple[str, int, int | None] | None:
    """('H', 57, 1) for .../hr-calendar-report-57-01.pdf."""
    m = _REPORT_LINK_RE.search(url.split("?")[0])
    if not m:
        return None
    return m.group(1).upper(), int(m.group(2)), (int(m.group(3)) if m.group(3) else None)


def find_report_links(html: str, page_url: str) -> list[str]:
    """Links to daily calendar PDFs on an official page (absolute URLs, page order, no duplicates)."""
    soup = BeautifulSoup(html, "lxml")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        url = urljoin(page_url, a["href"].strip())
        if parse_report_url(url) and url.startswith(BASE_URL + "/") and url not in out:
            out.append(url)
    return out


def _clock(s: str | None) -> time | None:
    if not s:
        return None
    s = s.strip().upper().replace(" ", "")
    for fmt in ("%I:%M%p", "%H:%M"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    return None


def _cells(lines: list[str]) -> list[str]:
    """One table cell per line.

    Depending on the PDF library version, a table row comes out either one cell per
    line or as a single line ("A * SB 2232 25.0343.04000 Meyer Ruby, M. HUMSER Do Pass
    7-6-0"). Split single-line rows into cells so both read the same way.
    """
    out: list[str] = []
    for raw in lines:
        line = raw.strip()
        m = _ROW_RE.match(line)
        if not m:
            out.append(line)
            continue
        if m.group("flags").strip():
            out.append(m.group("flags").strip())
        out += [m.group("bill"), m.group("lc")]
        rest = (m.group("rest") or "").strip()
        r = _REST_RE.match(rest)
        if not r:
            if rest:
                out.append(rest)
            continue
        if r.group("people"):
            out.append(r.group("people"))
        out.append(r.group("cmte"))
        after = r.group("after")
        v = _VOTE_IN_RE.search(after)
        if v:
            before, comment = after[: v.start(1)].strip(), after[v.end(1):].strip()
            out += [x for x in (before, v.group(1), comment) if x]
        elif after:
            out.append(after)
    return out


def parse_calendar_report(text: str) -> CalendarReport:
    """Read the order-of-business tables from a daily calendar's extracted text.

    Works on the text pypdf extracts, where each table cell is on its own line.
    """
    chamber = day = cal_date = starts = None
    order_no: int | None = None
    order_name = ""
    items: list[CalendarItem] = []
    pending_flags = ""
    cur: CalendarItem | None = None
    stage = ""  # where we are inside the current row: lc, people, rec, comment

    def finish() -> None:
        nonlocal cur
        if cur is not None:
            items.append(cur)
        cur = None

    for line in _cells(text.splitlines()):
        if not line:
            continue
        if "Carrier:" in line or line.startswith("Introduced by"):
            break  # the per-bill detail pages begin; the tables are done
        if chamber is None and (m := _CHAMBER_RE.match(line)):
            chamber = m.group(1)[0]
            continue
        if day is None and (m := _DAY_RE.match(line)):
            day = int(m.group(1))
            continue
        if (m := _DATE_RE.match(line)):
            finish()
            if cal_date is None:
                with contextlib.suppress(ValueError):
                    cal_date = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date()
                starts = starts or _clock(m.group(4))
            continue
        if (m := _CONVENE_RE.match(line)):
            finish()
            starts = starts or _clock(m.group(2))
            continue
        if (m := _ORDER_RE.match(line)):
            finish()
            order_no, order_name = int(m.group(1)), m.group(2).strip()
            continue
        if (m := _OTHER_BUSINESS_RE.match(line)):
            finish()
            order_no, order_name = None, m.group(1).strip()
            continue
        if line in _HEADER_CELLS or _FOOTER_RE.match(line):
            finish()
            continue
        if _FLAGS_RE.match(line):
            finish()
            pending_flags = line
            continue
        if (m := _BILL_RE.match(line)):
            finish()
            flags = pending_flags.split()
            pending_flags = ""
            cur = CalendarItem(bill=f"{m.group(1)} {m.group(2)}", order_number=order_no, order_name=order_name,
                               amended="A" in flags, emergency="E" in flags, carried_over="*" in flags)
            stage = "lc"
            continue
        if cur is None:
            continue
        if stage == "lc":
            if _LC_RE.match(line):
                cur.lc_number = line
                stage = "people"
                continue
            stage = "people"
        if stage == "people":
            if _COMMITTEE_RE.match(line):
                cur.committee = line
                stage = "rec"
            elif line in ("House", "Senate"):
                continue  # conference committee rows: chamber label
            else:
                cur.people.append(line)
            continue
        if stage == "rec":
            if "conference" in cur.order_name.lower():
                continue  # the rest of a conference committee row lists the other chamber's members
            if _VOTE_RE.match(line):
                cur.committee_vote = line
                stage = "comment"
            elif _COMMITTEE_RE.match(line) and cur.recommendation is None:
                continue  # conference committee rows repeat the committee
            else:
                cur.recommendation = f"{cur.recommendation} {line}" if cur.recommendation else line
            continue
        if stage == "comment":
            cur.comment = f"{cur.comment} {line}" if cur.comment else line
    finish()
    # Long calendars repeat their tables on "Addendum" pages; keep each listing once.
    unique: dict[tuple, CalendarItem] = {}
    for it in items:
        unique.setdefault((it.bill, it.order_number, it.order_name), it)
    return CalendarReport(chamber=chamber, day=day, cal_date=cal_date, starts_at=starts, items=list(unique.values()))


# ------------------------------------------------------------------ plain language


def explain_order(order_number: int | None, order_name: str, chamber: str) -> tuple[str, bool]:
    """(plain-language meaning, is this the chamber's final vote on the bill?)"""
    body = CHAMBERS.get(chamber, chamber)
    name = (order_name or "").lower()
    if "second reading" in name:
        return f"Final vote in the {body}: members debate the bill and vote on whether it passes the {body}.", True
    if "consideration of amendments" in name:
        return (f"The full {body} votes on whether to accept a committee's proposed changes (amendments). "
                "This is not yet the vote on passing the bill.", False)
    if "other chamber messages" in name:
        return (f"The {body} decides whether to agree (concur) with changes the other chamber made, "
                "or to ask for a conference committee.", False)
    if "conference committee" in name:
        return ("A conference committee (members of both chambers) is working out the differences between "
                "the House and Senate versions.", False)
    if "select and divided" in name or "committee reports" in name:
        return (f"The {body} considers a committee report on the bill, such as a conference committee's "
                "proposed final version.", False)
    if "consent" in name:
        return f"On the {body}'s consent calendar: usually passed together without debate.", True
    return f"Listed on the {body} floor calendar under “{order_name}”.", False
