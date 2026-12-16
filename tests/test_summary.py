"""Template summaries on REAL 2025 bills (tests/fixtures/historical + Century Code subset)."""

from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from ndwatch.config import Settings
from ndwatch.explain import what_would_change
from ndwatch.monitor import run_cycle
from ndwatch.summary import plain_summary
from ndwatch.ui import data as D
from tests.test_century_code import Fetcher


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    from ndwatch.db.session import init_db, make_engine, session_factory

    engine = make_engine(f"sqlite:///{tmp_path_factory.mktemp('sum') / 's.db'}")
    init_db(engine)
    factory = session_factory(engine)
    settings = dataclasses.replace(Settings(), request_interval=0, max_retries=0, signals_enabled=False)
    run_cycle(factory, Fetcher(), settings, force=True, only_assemblies=["69-2025"])
    with factory() as s:
        yield s


def summary(db, uid):
    d = D.bill_detail(db, uid)
    return " ".join(plain_summary(d, what_would_change(d["title"]), today=date(2026, 12, 16)))


def test_enacted_bill(db):
    s = summary(db, "202501:HB1144")
    assert s.startswith("HB 1144 is a House bill during the 2025 Regular Session by Rep. Bill Tveit "
                        "(Republican, District 33) and 9 other sponsors.")
    assert "It deals with transgender student accommodations and restroom use in public schools." in s
    assert ("As passed, it changes an existing law: Section 15.1-06-21 (Transgender student accommodations - "
            "Restroom use - Enforcement - Penalty).") in s
    assert "It also sets a penalty for breaking its rules." in s
    assert "It became law. Its last official action was on Friday, May 2, 2025." in s


def test_vetoed_bill_uses_would(db):
    s = summary(db, "202501:SB2307")
    assert "If passed, it would change 4 existing laws:" in s and "; and add new law to" in s
    assert "The Governor vetoed it." in s


def test_repeal_and_committee_sponsor(db):
    assert "As passed, it repeals Section 12.1-20-17" in summary(db, "202501:HB1217")
    s = summary(db, "202501:HB1001")
    assert "by the House Appropriations committee." in s and "It also spends state money." in s


def test_no_made_up_parts(db):
    # Every sentence ends with a period and none contains an unfilled placeholder.
    for uid in ["202501:HB1144", "202501:HB1430", "202501:SB2392", "202501:HB1217"]:
        for sentence in plain_summary(D.bill_detail(db, uid), today=date(2026, 12, 16)):
            assert sentence.endswith(".") and "{" not in sentence and "None" not in sentence
