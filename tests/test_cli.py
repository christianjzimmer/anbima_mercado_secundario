import contextlib
import datetime
import json
import sqlite3

import pytest

from robobanker_scraper_debentures import __main__ as cli, anbima, cri_cra, snd
from tests.conftest import FIXTURES
from tests.test_sync import FakePms

CRI_CRA = (FIXTURES / "anbima_cri_cra.csv").read_bytes()


@pytest.fixture
def sources(monkeypatch, anbima_text, snd_text):
    """ANBIMA publishes 2026-10-16 only; SND answers with the fixture."""
    downloads = []

    def download(date):
        downloads.append(date)
        return anbima_text if date == datetime.date(2026, 10, 16) else None

    monkeypatch.setattr(anbima, "download", download)
    monkeypatch.setattr(snd, "download", lambda: snd_text)
    monkeypatch.setattr(cri_cra, "download", lambda: CRI_CRA)
    return downloads


def test_candidate_dates_are_weekdays_oldest_first():
    monday = datetime.date(2026, 10, 19)
    assert cli.candidate_dates(7, monday) == [
        datetime.date(2026, 10, 12),
        datetime.date(2026, 10, 13),
        datetime.date(2026, 10, 14),
        datetime.date(2026, 10, 15),
        datetime.date(2026, 10, 16),
        datetime.date(2026, 10, 19),
    ]


def test_archive_only_run(sources, tmp_path):
    archive = tmp_path / "out" / "debentures.sqlite"
    report = tmp_path / "report.json"
    code = cli.main(["2026-10-15", "2026-10-16", "--no-pms", "--archive", str(archive), "--json-out", str(report)])
    assert code == 0
    assert sources == [datetime.date(2026, 10, 15), datetime.date(2026, 10, 16)]
    with contextlib.closing(sqlite3.connect(archive)) as db:
        rows = db.execute("SELECT codigo, pu FROM data ORDER BY codigo").fetchall()
    assert len(rows) == 7 and ("AALM12", 1020.257567) in rows
    out = json.loads(report.read_text(encoding="utf-8"))
    assert out["published"] == ["2026-10-16"] and out["not_published"] == ["2026-10-15"] and out["pms"] is None


def test_nothing_published_is_a_failure(sources):
    assert cli.main(["2026-10-12", "--no-pms"]) == 1


def test_a_broken_file_fails_its_day_only(monkeypatch, sources, tmp_path):
    monkeypatch.setattr(anbima, "download", lambda date: "<html>" if date.day == 15 else None)
    report = tmp_path / "r.json"
    assert cli.main(["2026-10-15", "2026-10-14", "--no-pms", "--json-out", str(report)]) == 1
    out = json.loads(report.read_text(encoding="utf-8"))
    assert "header row not found" in out["errors"]["2026-10-15"]


def test_dry_run_matches_isins_without_pms(sources, tmp_path, monkeypatch):
    monkeypatch.delenv("RB_PMS_URL", raising=False)
    report = tmp_path / "r.json"
    assert cli.main(["2026-10-16", "--dry-run", "--json-out", str(report)]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["pms"] == {"debentures": 7, "no_isin": ["FEPS11"]}


def test_pms_settings_are_checked_before_downloading(sources, monkeypatch):
    monkeypatch.delenv("RB_PMS_URL", raising=False)
    assert cli.main([]) == 2
    assert sources == []


def test_full_run_against_a_fake_pms(sources, monkeypatch, tmp_path, characteristics):
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    report = tmp_path / "r.json"
    assert cli.main(["--json-out", str(report)]) == 0
    out = json.loads(report.read_text(encoding="utf-8"))
    assert out["pms"]["updated"] == 6 and out["pms"]["no_isin"] == ["FEPS11"]
    assert any(m == "PUT" for m, _, _ in pms.calls)  # default run: snapshot on


def test_explicit_dates_do_not_touch_last_prices(sources, monkeypatch, characteristics):
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    assert cli.main(["2026-10-16"]) == 0
    assert not any(m == "PUT" for m, _, _ in pms.calls)


def test_pms_outage_is_reported(sources, monkeypatch, tmp_path):
    from robobanker_scraper_debentures.pms import PmsError

    pms = FakePms(fail={("GET", "/external-identifier"): PmsError("GET", "/external-identifier", None, "down")})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    report = tmp_path / "r.json"
    assert cli.main(["2026-10-16", "--json-out", str(report)]) == 1
    assert "down" in json.loads(report.read_text(encoding="utf-8"))["errors"]["pms"]


def test_dry_run_reports_cri_cra_without_pms(sources, tmp_path, monkeypatch):
    monkeypatch.delenv("RB_PMS_URL", raising=False)
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    report = tmp_path / "r.json"
    assert cli.main(["--dry-run", "--cri-cra", "--json-out", str(report)]) == 0
    out = json.loads(report.read_text(encoding="utf-8"))
    assert out["cri_cra"] == {"rows": 13, "titles": 9, "tipos": {"cri": 5, "cra": 4}}


def test_cri_cra_runs_after_the_debentures(sources, monkeypatch, tmp_path, characteristics):
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    report = tmp_path / "r.json"
    assert cli.main(["--cri-cra", "--json-out", str(report)]) == 0
    out = json.loads(report.read_text(encoding="utf-8"))
    assert out["cri_cra"]["titles"] == 9 and out["cri_cra"]["skipped"] == 0 and not out["cri_cra"]["failed"]
    assert "/api/v1/credit-risk/system/credit-titles/debtors" in pms.paths("PUT")


def test_explicit_dates_keep_only_their_cri_cra_rows(sources, monkeypatch, tmp_path):
    monkeypatch.delenv("RB_PMS_URL", raising=False)
    report = tmp_path / "r.json"
    assert cli.main(["2026-10-16", "2026-11-24", "--dry-run", "--cri-cra", "--json-out", str(report)]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["cri_cra"]["rows"] == 3


def test_a_cri_cra_failure_keeps_the_debentures_and_exits_1(sources, monkeypatch, tmp_path, characteristics):
    def boom():
        raise OSError("anbima down")

    monkeypatch.setattr(cri_cra, "download", boom)
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    report = tmp_path / "r.json"
    assert cli.main(["--cri-cra", "--json-out", str(report)]) == 1
    out = json.loads(report.read_text(encoding="utf-8"))
    assert "anbima down" in out["errors"]["cri_cra"] and out["pms"]["updated"] == 6


def test_cri_cra_is_off_unless_asked_for(sources, monkeypatch, tmp_path, characteristics):
    def never():
        raise AssertionError("the CRI/CRA file must not be touched without --cri-cra")

    monkeypatch.setattr(cri_cra, "download", never)
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    report = tmp_path / "r.json"
    assert cli.main(["--json-out", str(report)]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["cri_cra"] is None
    assert not any("credit-risk" in path for path in pms.paths())
    monkeypatch.delenv("RB_PMS_URL", raising=False)
    assert cli.main(["--dry-run", "--json-out", str(report)]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["cri_cra"] is None


def test_no_debentures_sends_cri_cra_only(sources, monkeypatch, tmp_path, characteristics):
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    report = tmp_path / "r.json"
    assert cli.main(["--cri-cra", "--no-debentures", "--json-out", str(report)]) == 0
    out = json.loads(report.read_text(encoding="utf-8"))
    assert sources == [] and out["pms"] is None and out["rows"] == 0 and not out["errors"]
    assert out["cri_cra"]["titles"] == 9 and not out["cri_cra"]["failed"]
    assert cli.main(["--no-debentures"]) == 2  # without --cri-cra it would do nothing


def test_an_empty_cri_cra_export_fails_the_run(sources, monkeypatch, tmp_path, characteristics):
    monkeypatch.setattr(cri_cra, "download", lambda: None)  # header-only export: the last 5 days are always there
    monkeypatch.setattr(cli, "candidate_dates", lambda days: [datetime.date(2026, 10, 16)])
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    monkeypatch.setattr(cli, "pms_client", lambda: pms)
    report = tmp_path / "r.json"
    assert cli.main(["--cri-cra", "--json-out", str(report)]) == 1
    out = json.loads(report.read_text(encoding="utf-8"))
    assert out["errors"]["cri_cra"] == "not published" and out["pms"]["updated"] == 6
