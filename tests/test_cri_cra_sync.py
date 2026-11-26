import datetime

import pytest

from robobanker_scraper_debentures import cri_cra, sync
from robobanker_scraper_debentures.cri_cra_sync import CriCraSync, asset_name
from robobanker_scraper_debentures.pms import PmsError
from tests.conftest import FIXTURES
from tests.test_sync import FakePms

MATCH = "/api/v1/credit-risk/system/firms/match"
DEBTORS = "/api/v1/credit-risk/system/credit-titles/debtors"


@pytest.fixture
def rows():
    return cri_cra.parse((FIXTURES / "anbima_cri_cra.csv").read_bytes())


def title(rows, code):
    return [r for r in rows if r["codigo"] == code]


def sent(pms, method, path):
    return [d for m, p, d in pms.calls if (m, p) == (method, path)]


def test_cri_cra_names_end_in_an_index_the_pms_reads(rows):
    forms = {
        "100% do DI": "100 do DI",
        "101% do DI": "101 do DI",
        "DI + 0,35%": "DI + 0.35",
        "DI + 0,55%": "DI + 0.55",
        "IPCA + 0%": "IPCA + 0",
        "IPCA + 3,5%": "IPCA + 3.5",
        "IPCA + 6,5000%": "IPCA + 6.5000",
        "98,00% do DI": "98.00 do DI",
        None: "PRE",
    }
    assert {r["indice_correcao"] for r in rows} <= set(forms)  # every form of the file is listed
    for form, suffix in forms.items():
        last = asset_name({**rows[0], "indice_correcao": form}).split(" | ")[-1]
        assert last == suffix
        assert last.upper().startswith(("IPCA", "DI", "PRE")) or " DO DI" in last.upper()


def test_names_carry_type_code_issuer_and_maturity(rows):
    row = title(rows, "CRA019003JY")[0]
    assert asset_name(row) == f"CRA | CRA019003JY | {row['emissor']} | 15/06/2029 | IPCA + 3.5"
    assert asset_name(title(rows, "24D2765715")[0]).startswith("CRI | 24D2765715 | ")


def test_a_missing_cra_is_created_with_its_debtor_as_issuer(rows):
    cra = title(rows, "CRA024004H7")
    debtor = cra[0]["risco_credito"]
    pms = FakePms(matches={debtor: {"firmId": 812, "name": "Sao Martinho S.A."}})
    result = CriCraSync(pms).run(cra)

    (asset,) = sent(pms, "POST", "/asset")
    assert asset["issuer"] == "Sao Martinho S.A." and asset["sub_sectype"] == "cra"
    assert asset["short_name"] == "CRA | CRA024004H7" and asset["name"] == asset_name(cra[0])
    (history,) = sent(pms, "POST", "/asset/new-1/price-history")
    assert sorted(p["price_date"] for p in history) == [20261124, 20261125]
    assert sent(pms, "POST", MATCH) == [{"names": [debtor]}]
    assert sent(pms, "PUT", DEBTORS) == [
        {"titles": [{"assetUuid": "new-1", "debtorName": debtor, "firmId": 812, "securitiserName": cra[0]["emissor"]}]}
    ]
    assert result.as_dict() == {
        "titles": 1,
        "found": 0,
        "created": ["CRA024004H7"],
        "updated": 1,
        "prices": 2,
        "skipped": 0,
        "failed": {},
        "debtors_matched": 1,
        "debtors_missed": [],
        "debtor_results": {"updated": 1},
    }


def test_an_unmatched_debtor_keeps_the_securitiser(rows):
    cri = title(rows, "24D2765715")[:1]
    pms = FakePms()
    result = CriCraSync(pms).run(cri)
    (asset,) = sent(pms, "POST", "/asset")
    assert asset["issuer"] == cri[0]["emissor"] and asset["sub_sectype"] == "cri"
    assert sent(pms, "PUT", DEBTORS)[0]["titles"][0]["firmId"] is None
    assert result.debtors_missed == [cri[0]["risco_credito"]] and result.debtors_matched == 0


def test_an_existing_asset_is_found_by_name(rows):
    cri = title(rows, "24D2765715")
    pms = FakePms(named={asset_name(cri[0]): "old"}, bonds={"old"})
    result = CriCraSync(pms).run(cri)
    assert sent(pms, "POST", "/asset") == [] and result.found == 1 and result.created == []
    assert sent(pms, "GET", "/assets")[0]["sub_sectype"] == "cri"


def test_a_day_without_a_rate_writes_no_price(rows):
    cri = title(rows, "24D2765715")[:2]
    cri[1] = {**cri[1], "taxa_indicativa": None}
    pms = FakePms()
    result = CriCraSync(pms).run(cri)
    (history,) = sent(pms, "POST", "/asset/new-1/price-history")
    assert len(history) == 1 and result.prices == 1 and not result.failed


def test_price_history_holds_midprice_only(rows):
    pms = FakePms()
    CriCraSync(pms).run(title(rows, "24D2765715"))
    (history,) = sent(pms, "POST", "/asset/new-1/price-history")
    assert {(p["price_type"], p["is_yield"]) for p in history} == {("midprice", True)}
    assert {p["price_date"]: p["value"] for p in history}[20261125] == 1.00525


def test_snapshot_updates_the_bond_and_the_last_price_from_the_newest_day(rows):
    cra = title(rows, "CRA024004H7")
    pms = FakePms()
    CriCraSync(pms).run(cra)
    (bond,) = sent(pms, "PUT", "/asset/new-1/bond")
    assert bond == {
        "maturity_date": sync._epoch(datetime.date(2029, 4, 12)),
        "last_yield": 1.013306,
        "duration_macaulay": round(519.02 / 252, 8),
        "unit_price": 1011.01006931,
    }
    (last,) = sent(pms, "PUT", "/asset/new-1")
    assert (last["last_price"], last["last_price_date"]) == (1011.01006931, 20261125)

    pms = FakePms()
    CriCraSync(pms, snapshot=False).run(cra)
    assert sent(pms, "PUT", "/asset/new-1/bond") == [] and sent(pms, "PUT", "/asset/new-1") == []


def test_a_title_without_code_or_maturity_is_skipped_and_without_debtor_left_out(rows):
    ok = title(rows, "CRA019003JY")
    no_maturity = [{**r, "vencimento": None} for r in title(rows, "23J0019601")]
    no_code = [{**r, "codigo": None} for r in title(rows, "23F2455004")]
    no_debtor = title(rows, "25H0243071")[:1]
    pms = FakePms()
    result = CriCraSync(pms).run(ok + no_maturity + no_code + no_debtor)
    assert result.skipped == 2 and result.titles == 2
    assert sent(pms, "POST", MATCH) == [{"names": [ok[0]["risco_credito"]]}]
    assert [t["debtorName"] for t in sent(pms, "PUT", DEBTORS)[0]["titles"]] == [ok[0]["risco_credito"]]
    assert sorted(result.debtors_missed) == ["", ok[0]["risco_credito"]]


def test_names_are_cut_to_the_pms_limits(rows):
    row = {**title(rows, "24D2765715")[0], "risco_credito": " " + "D" * 300, "emissor": "E" * 300}
    pms = FakePms()
    CriCraSync(pms).run([row])
    assert sent(pms, "POST", MATCH) == [{"names": ["D" * 255]}]
    (item,) = sent(pms, "PUT", DEBTORS)[0]["titles"]
    assert item["debtorName"] == "D" * 255 and item["securitiserName"] == "E" * 255


def test_match_and_debtors_are_batched(monkeypatch, rows):
    monkeypatch.setattr("robobanker_scraper_debentures.cri_cra_sync.PMS_BATCH", 2)
    pms = FakePms()
    CriCraSync(pms).run([r for r in rows if r["data_referencia"] == "2026-11-25" and r["risco_credito"]])
    assert [len(d["names"]) for d in sent(pms, "POST", MATCH)] == [2, 2, 2, 2]
    assert [len(d["titles"]) for d in sent(pms, "PUT", DEBTORS)] == [2, 2, 2, 2]


def test_a_failure_is_reported_and_the_others_go_on(rows):
    pms = FakePms(fail={("POST", "/asset/new-1/price-history"): PmsError("POST", "/x", 500, "boom")})
    result = CriCraSync(pms, workers=1).run(title(rows, "24D2765715")[:1] + title(rows, "CRA019003JY"))
    assert list(result.failed) == ["24D2765715"] and result.updated == 1


def test_the_debtor_results_are_counted_by_kind(rows):
    pms = FakePms()
    result = CriCraSync(pms).run([r for r in rows if r["data_referencia"] == "2026-11-25" and r["risco_credito"]])
    assert result.debtor_results == {"updated": 8}
