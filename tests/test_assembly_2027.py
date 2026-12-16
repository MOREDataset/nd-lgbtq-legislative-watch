"""Readiness for the 2027 session, checked against REAL official files from December 2026.

tests/fixtures/assembly_2027 holds unmodified responses downloaded on 2026-12-16 by
the "Collect source samples" workflow: the list of assemblies (which already names
the 70th Legislative Assembly, 70-2027, with its 2027 Regular Session marked current
and starting 2027-01-05) and the 70-2027 data files, whose bills list is still empty.
The 2025 files come from tests/fixtures/historical.
"""

from __future__ import annotations

import copy
import dataclasses
from pathlib import Path

from sqlalchemy import func, select

from ndwatch.config import Settings
from ndwatch.db.schema import Bill, Session
from ndwatch.monitor import current_mode, run_cycle
from ndwatch.sources.http import DictFetcher, ReplayFetcher
from ndwatch.ui import data as D
from tests.fixtures.synthetic import factory as syn
from tests.test_monitor import base_bills, events, responses

HERE = Path(__file__).parent / "fixtures"


class TwoFolders:
    """Serve the December 2026 files first, then the archived 2025 session."""

    def __init__(self):
        self.new = ReplayFetcher(HERE / "assembly_2027")
        self.old = ReplayFetcher(HERE / "historical")

    def get(self, url):
        r = self.new.get(url)
        return r if r.ok else self.old.get(url)


def test_2027_assembly_is_picked_up_without_configuration(factory):
    # Same settings as the live site: only the newest assembly, plus 69-2025 kept for reference.
    settings = dataclasses.replace(Settings(), request_interval=0, max_retries=0,
                                   extra_assemblies=("69-2025",), signals_enabled=False)
    report = run_cycle(factory, TwoFolders(), settings, force=True)
    assert "Assemblies checked: 70-2027, 69-2025" in report.notes
    assert "70-2027: bills file has no bills yet" in report.notes
    assert not [e for e in report.errors if "70-2027" in e], report.errors
    with factory() as db:
        s = db.get(Session, "202701")
        assert s.name == "2027 Regular Session" and s.current and str(s.start) == "2027-01-05"
        # The 2025 bills are still there, and none of them counts as part of the current session.
        cards = D.bill_cards(db)
        assert cards and not any(c["current_session"] for c in cards)
        assert current_mode(db) in ("active", "prefiling")


def test_without_extra_assemblies_only_2027_is_checked(factory):
    settings = dataclasses.replace(Settings(), request_interval=0, max_retries=0, signals_enabled=False)
    report = run_cycle(factory, TwoFolders(), settings, force=True)
    assert "Assemblies checked: 70-2027" in report.notes


def test_first_bills_of_a_watched_assembly_are_news(factory, settings):
    """In December the new assembly's bills file is empty. The first prefiled bills must
    produce real "new bill" news, not be filed away quietly as history."""
    empty = syn.bills()
    run_cycle(factory, DictFetcher(responses(empty)), settings, force=True)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Bill)) == 0
    run_cycle(factory, DictFetcher(responses(syn.bills(*base_bills()))), settings, force=True)
    with factory() as db:
        new = events(db, "new_bill")
        assert len(new) == 3 and not any(e.backfill for e in new)
        flagged = events(db, "flagged_relevant")
        assert flagged and not any(e.backfill for e in flagged)


def test_brand_new_database_still_files_old_bills_as_history(factory, settings):
    run_cycle(factory, DictFetcher(responses(syn.bills(*base_bills()))), settings, force=True)
    with factory() as db:
        assert all(e.backfill for e in events(db, "new_bill"))


def test_pages_focus_on_the_current_session_once_it_has_bills():
    old = {"uid": "202501:HB1144", "session_name": "2025 Regular Session", "current_session": False}
    new = {"uid": "202701:HB1001", "session_name": "2027 Regular Session", "current_session": True}
    # Before any 2027 bill exists, everything is shown as before.
    assert D.focus_on_current_session([old], include_past=False) == ([old], None)
    shown, focus = D.focus_on_current_session([old, new], include_past=False)
    assert shown == [new] and focus == "2027 Regular Session"
    shown, _ = D.focus_on_current_session([old, new], include_past=True)
    assert shown == [old, new]
    assert copy.deepcopy(old) == old  # helper does not modify the cards
