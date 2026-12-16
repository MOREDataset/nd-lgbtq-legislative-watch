"""Century Code: which existing laws a bill names, checked against the REAL official file.

tests/fixtures/century_code holds a subset of the official
https://ndlegis.gov/api/data/century_code.json downloaded on 2026-12-16 (last_updated
2026-12-09): every title, but only the chapters the 2025 test bills cite
(12.1-20, 12.1-27.1, 14-02.4, 15.1-06, 43-41, 54-07, 54-08, 54-10). Records are unmodified.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from ndwatch.century_code import cited_law, refresh_century_code
from ndwatch.config import Settings
from ndwatch.db.schema import CenturyCode
from ndwatch.monitor import CycleReport, run_cycle
from ndwatch.sources.http import ReplayFetcher
from ndwatch.timeutil import utcnow
from ndwatch.ui import data as D

HERE = Path(__file__).parent / "fixtures"


def test_citations_and_actions_from_official_titles():
    cites = cited_law("AN ACT to amend and reenact section 15.1-06-21 of the North Dakota Century Code, relating to "
                      "transgender student accommodations and restroom use in public schools; to provide a penalty.")
    assert [(c.action, c.kind, c.key, c.chapter_key) for c in cites] == [("change", "section", "15.1-06-21", "15.1-06")]
    assert cites[0].url == "https://ndlegis.gov/cencode/t15-1c06.pdf"
    cites = cited_law("AN ACT to create and enact a new section to chapter 14-02.4; to amend and reenact subsection 6 of "
                      "section 43-28-02 and sections 43-28-05 and 43-28-06 of the North Dakota Century Code, relating to "
                      "licensing; to repeal sections 23-35-02.2 and 23-35-02.3 of the North Dakota Century Code.")
    assert [(c.action, c.key) for c in cites] == [
        ("add", "14-02.4"), ("change", "43-28-02"), ("change", "43-28-05"), ("change", "43-28-06"),
        ("repeal", "23-35-02.2"), ("repeal", "23-35-02.3")]
    cites = cited_law("A BILL for an Act to create and enact a new chapter to title 15, a new chapter to title 15.1, and a "
                      "new section to chapter 54-10 of the North Dakota Century Code, relating to discriminatory practices.")
    assert {c.key for c in cites} == {"54-10", "t:15", "t:15.1"}
    assert cited_law(None) == [] and cited_law("A concurrent resolution urging Congress.") == []


class Fetcher:
    def __init__(self):
        self.hist = ReplayFetcher(HERE / "historical")
        self.code = ReplayFetcher(HERE / "century_code")
        self.code_requests = 0

    def get(self, url):
        r = self.code.get(url)
        if r.ok:
            self.code_requests += 1
            return r
        return self.hist.get(url)


@pytest.fixture
def loaded(factory):
    settings = dataclasses.replace(Settings(), request_interval=0, max_retries=0, signals_enabled=False)
    fetcher = Fetcher()
    report = run_cycle(factory, fetcher, settings, force=True, only_assemblies=["69-2025"])
    return factory, fetcher, report


def test_monitor_indexes_the_code_and_stores_wording_only_for_cited_sections(loaded):
    factory, fetcher, report = loaded
    assert fetcher.code_requests == 1
    assert any(n.startswith("Century Code (updated 2026-12-09)") for n in report.notes), report.notes
    with factory() as db:
        assert db.get(CenturyCode, "t:14").name == "Domestic Relations And Persons"
        assert db.get(CenturyCode, "14-02.4").name == "Human Rights"
        sec = db.get(CenturyCode, "15.1-06-21")
        assert sec.name == "Transgender student accommodations - Restroom use - Enforcement - Penalty"
        assert sec.excerpt.startswith("1. A board of a school district, public school, or public school teacher may not")
        # Sections no tracked bill cites keep only their name.
        assert db.get(CenturyCode, "14-02.4-01").excerpt is None
        assert db.scalar(select(func.count()).select_from(CenturyCode).where(CenturyCode.excerpt.is_not(None))) <= 12


def test_not_downloaded_again_within_a_week(loaded):
    factory, fetcher, _ = loaded
    refresh_century_code(factory, fetcher, CycleReport(0, "ok", None))
    assert fetcher.code_requests == 1
    refresh_century_code(factory, fetcher, CycleReport(0, "ok", None), now=utcnow() + timedelta(days=8))
    assert fetcher.code_requests == 2


def test_bill_page_data_names_the_law(loaded):
    factory, _, _ = loaded
    with factory() as db:
        law = D.bill_detail(db, "202501:HB1144")["law"]
        assert law[0]["verb"] == "Changes" and law[0]["name"].startswith("Transgender student accommodations")
        assert law[0]["chapter_name"] and law[0]["title_name"] == "Elementary And Secondary Education"
        assert law[0]["url"] == "https://ndlegis.gov/cencode/t15-1c06.pdf"
        law = D.bill_detail(db, "202501:HB1430")["law"]
        assert [(x["verb"], x["label"], x["name"]) for x in law] == [("Adds new law to", "Chapter 43-41", "Social Workers")]
