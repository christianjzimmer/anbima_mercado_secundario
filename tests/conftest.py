import datetime
from pathlib import Path

import pytest

from robobanker_scraper_debentures import anbima, snd

FIXTURES = Path(__file__).parent / "fixtures"
DATE = datetime.date(2026, 10, 16)


@pytest.fixture
def anbima_text() -> str:
    # Seven rows cut from the published db261016.txt, bytes unchanged.
    return (FIXTURES / "db261016.txt").read_bytes().decode(anbima.ENCODING)


@pytest.fixture
def snd_text() -> str:
    # The SND export of 2026-10-19, cut to the same codes (FEPS11 is not in SND).
    return (FIXTURES / "snd_caracteristicas.xls").read_bytes().decode(snd.ENCODING)


@pytest.fixture
def rows(anbima_text):
    return anbima.parse(anbima_text, DATE)


@pytest.fixture
def characteristics(snd_text):
    return snd.parse(snd_text)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
