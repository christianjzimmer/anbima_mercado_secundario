import copy
import dataclasses
import datetime

import pytest

from robobanker_scraper_debentures import sync
from robobanker_scraper_debentures.pms import PmsError
from robobanker_scraper_debentures.sync import Sync, asset_name, bond_update, index_text, price_history


class FakePms:
    """Answers like the PMS endpoints the sync uses, and records every call."""

    def __init__(self, known=None, bonds=None, named=None, fail=None, matches=None):
        self.matches = dict(matches or {})  # debtor name -> {"firmId", "name"}; others answer null
        self.known = dict(known or {})  # lowercase ISIN -> uuid
        self.bonds = set(bonds if bonds is not None else self.known.values())
        self.named = dict(named or {})  # asset name -> uuid (assets without ISIN)
        self.fail = dict(fail or {})  # (method, path) -> PmsError
        self.calls = []
        self.requests = 0
        self.created = 0

    def _record(self, method, path, data):
        self.calls.append((method, path, copy.deepcopy(data)))
        if (method, path) in self.fail:
            raise self.fail[(method, path)]

    def get(self, path, query=None):
        self._record("GET", path, query)
        if path == "/external-identifier":
            return {"id": 7, "name": "ISIN"}
        if path == "/assets" and query["asset_name"] == "cash in brl":
            return {"assets": [{"uuid": "cash"}]}
        if path == "/assets":
            uuid = self.named.get(query["asset_name"])
            return {"assets": [{"uuid": uuid}] if uuid else []}
        raise AssertionError(path)

    def post(self, path, data, *, retry=True):
        self._record("POST", path, data)
        if path == "/api/v1/credit-risk/system/firms/match":
            return {"matches": {n: self.matches.get(n) for n in data["names"]}}
        if path == "/bulk/assets-external-identifiers":
            assert data["external_identifier_id"] == 7
            asked = data["external_ticker"].split(",")
            return {"external_identifiers": {t: {"asset": {"uuid": self.known[t]}} for t in asked if t in self.known}}
        if path == "/asset":
            assert retry is False
            self.created += 1
            return {"uuid": f"new-{self.created}"}
        if path.endswith("/bond"):
            uuid = path.split("/")[2]
            if uuid in self.bonds:
                raise PmsError("POST", path, 400, "{'asset_bond': ['the asset already have bond']}")
            self.bonds.add(uuid)
            return {}
        if path.endswith("/external-identifier"):
            self.known[data["name"]] = path.split("/")[2]
            return {}
        if path.endswith("/price-history"):
            return {"status": "ok"}
        raise AssertionError(path)

    def put(self, path, data):
        self._record("PUT", path, data)
        if path == "/api/v1/credit-risk/system/credit-titles/debtors":
            return {"results": [{"assetUuid": t["assetUuid"], "result": "updated"} for t in data["titles"]]}
        if path.endswith("/bond") and path.split("/")[2] not in self.bonds:
            raise PmsError("PUT", path, 400, "{'asset_bond': ['asset_bond not found for asset']}")
        return {}

    def paths(self, method=None):
        return [path for m, path, _ in self.calls if method in (None, m)]


def by_code(rows):
    return {row["codigo"]: row for row in rows}


def test_asset_name_matches_the_node_job(rows):
    names = {row["codigo"]: asset_name(row) for row in rows}
    assert names["AEGE16"] == "DB | AEGE16 | EQUIPAV SANEAMENTO S.A. | 11/03/2034 | DI + 3.9"
    assert (
        names["ACRC21"]
        == "DB | ACRC21 | ATLAS LUIZ CARLOS COMERCIALIZADORA DE ENERGIA S.A. | 15/07/2044 | IPCA + 7.415"
    )
    assert names["KLBNA2"] == "DB | KLBNA2 | KLABIN S/A | 19/03/2029 | 114.65 do DI"
    assert names["ORIG21"] == "DB | ORIG21 | ORIGEM ENERGIA S.A | 15/12/2035 | PREFIXADO 14.15"


def test_index_text_keeps_the_debenture_names():
    assert index_text("IPCA + 7,415%") == "IPCA + 7.415"
    assert index_text("114,65% do DI") == "114.65 do DI"
    assert index_text(None) == ""


def test_price_history_payload(rows):
    assert price_history([by_code(rows)["AALM12"]]) == [
        {"price_type": "lastprice", "is_yield": False, "price_date": 20261016, "value": 1020.257567},
        {"price_type": "midprice", "is_yield": True, "price_date": 20261016, "value": 0.00877},
        {"price_type": "bidprice", "is_yield": True, "price_date": 20261016, "value": 0.009291},
        {"price_type": "askprice", "is_yield": True, "price_date": 20261016, "value": 0.007084},
        {"price_type": "lowprice", "is_yield": True, "price_date": 20261016, "value": 0.007826},
        {"price_type": "highprice", "is_yield": True, "price_date": 20261016, "value": 0.009715},
    ]
    adpa = price_history([by_code(rows)["ADPA21"]])
    assert "bidprice" not in {p["price_type"] for p in adpa}  # taxa de compra "--"
    assert price_history([by_code(rows)["ORIG21"]]) == []


def test_bond_update_payload(rows, characteristics):
    assert bond_update(by_code(rows)["AALM12"], characteristics["AALM12"]) == {
        "cod_isin": "BRAALMDBS017",
        "is_incentivated": "false",
        "maturity_date": int(datetime.datetime(2030, 10, 2, 3, tzinfo=datetime.UTC).timestamp()),
        "val_nominal": 1000.0,
        "last_yield": 0.00877,
        "bid_yield": 0.009291,
        "ask_yield": 0.007084,
        "duration_macaulay": round(527.37 / 252, 8),
        "unit_price": 1020.257567,
    }
    orig = bond_update(by_code(rows)["ORIG21"], characteristics["ORIG21"])
    assert orig["is_incentivated"] == "true"
    assert not {"last_yield", "duration_macaulay", "unit_price"} & set(orig)


def test_run_updates_known_assets_and_creates_missing_ones(rows, characteristics):
    known = {d.isin.lower(): f"uuid-{d.code}" for d in characteristics.values() if d.code != "AEGE16"}
    pms = FakePms(known)
    result = Sync(pms, workers=2).run(rows, characteristics)

    assert result.as_dict() == {
        "debentures": 7,
        "found": 5,
        "created": ["AEGE16"],
        "updated": 6,
        "prices": 4 * 6 + 5,  # ADPA21 has no taxa de compra, ORIG21 no values at all
        "no_isin": ["FEPS11"],
        "failed": {},
    }
    # creation: lookup by name, POST asset (not retried), bond on the numeraire, ISIN in lowercase
    start = pms.calls.index(("GET", "/external-identifier", {"name": "ISIN"}))
    lookup, *create = pms.calls[start + 1 : start + 7]
    assert lookup[1] == "/bulk/assets-external-identifiers"
    method, path, asset = create[1]
    assert create == [
        (
            "GET",
            "/assets",
            {
                "asset_name": "DB | AEGE16 | EQUIPAV SANEAMENTO S.A. | 11/03/2034 | DI + 3.9",
                "sec_type": "bond",
                "sub_sectype": "debenture",
            },
        ),
        ("POST", "/asset", asset),
        ("GET", "/assets", {"asset_name": "cash in brl"}),
        (
            "POST",
            "/asset/new-1/bond",
            {
                "coupon_add_index_uuid": "cash",
                "coupon_mult_index_uuid": "cash",
                "principal_add_index_uuid": "cash",
                "real_index_uuid": "cash",
            },
        ),
        ("POST", "/asset/new-1/external-identifier", {"external_identifier_id": 7, "name": "braegedbs057"}),
    ]
    assert asset == {
        "name": "DB | AEGE16 | EQUIPAV SANEAMENTO S.A. | 11/03/2034 | DI + 3.9",
        "short_name": "DB | AEGE16",
        "issuer": "EQUIPAV SANEAMENTO S.A.",
        "issuer_doc_id": "15385166000140",
        "sec_type": "bond",
        "sub_sectype": "debenture",
        "country_of_risk": "BRAZIL",
        "asset_currency": "BRL",
        "quoted_currency": "BRL",
        "settle_currency": "BRL",
        "trade_currency": "BRL",
    }

    # every matched debenture: price history, bond snapshot; last price only with a PU
    for code in ("AALM12", "ACRC21", "ADPA21", "KLBNA2"):
        assert f"/asset/uuid-{code}/price-history" in pms.paths("POST")
        assert f"/asset/uuid-{code}/bond" in pms.paths("PUT")
        assert f"/asset/uuid-{code}" in pms.paths("PUT")
    assert "/asset/uuid-ORIG21/price-history" not in pms.paths("POST")
    assert "/asset/uuid-ORIG21/bond" in pms.paths("PUT")
    assert "/asset/uuid-ORIG21" not in pms.paths("PUT")
    last = next(d for m, p, d in pms.calls if p == "/asset/uuid-AALM12" and m == "PUT")
    assert last["last_price"] == 1020.257567 and last["last_price_date"] == 20261016
    assert "FEPS11" not in str(pms.calls)


def test_existing_asset_without_isin_is_reused(rows, characteristics):
    name = "DB | AEGE16 | EQUIPAV SANEAMENTO S.A. | 11/03/2034 | DI + 3.9"
    pms = FakePms(named={name: "old-aege"}, bonds={"old-aege"})
    result = Sync(pms).run([by_code(rows)["AEGE16"]], characteristics)
    assert result.created == ["AEGE16"] and not result.failed
    assert "/asset" not in pms.paths("POST")
    assert (
        "POST",
        "/asset/old-aege/external-identifier",
        {"external_identifier_id": 7, "name": "braegedbs057"},
    ) in pms.calls


def test_creation_without_a_valid_cnpj_sends_no_issuer_doc_id(rows, characteristics):
    chars = {**characteristics, "AEGE16": dataclasses.replace(characteristics["AEGE16"], cnpj=None)}
    pms = FakePms()
    Sync(pms).run([by_code(rows)["AEGE16"]], chars)
    body = next(c[2] for c in pms.calls if c[:2] == ("POST", "/asset"))
    assert "issuer_doc_id" not in body


def test_backfill_writes_history_only(rows, characteristics):
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    result = Sync(pms, snapshot=False).run(rows, characteristics)
    assert result.updated == 6 and not result.failed
    assert pms.paths("PUT") == []


def test_snapshot_uses_the_newest_date_and_history_all_dates(rows, characteristics):
    aalm = by_code(rows)["AALM12"]
    older = {**aalm, "data_referencia": "2026-10-15", "pu": 1019.0}
    pms = FakePms({"braalmdbs017": "u"})
    Sync(pms).run([aalm, older], characteristics)
    history = next(d for m, p, d in pms.calls if p == "/asset/u/price-history")
    assert sorted({p["price_date"] for p in history}) == [20261015, 20261016]
    last = next(d for m, p, d in pms.calls if p == "/asset/u" and m == "PUT")
    assert (last["last_price"], last["last_price_date"]) == (1020.257567, 20261016)


def test_bond_row_is_added_when_an_old_asset_lacks_it(rows, characteristics):
    pms = FakePms({"braalmdbs017": "u"}, bonds=set())
    result = Sync(pms).run([by_code(rows)["AALM12"]], characteristics)
    assert result.updated == 1 and not result.failed
    assert [p for p in pms.paths() if p.endswith("/bond")] == ["/asset/u/bond"] * 3  # PUT, POST, PUT


def test_one_failure_does_not_stop_the_others(rows, characteristics):
    known = {d.isin.lower(): d.code for d in characteristics.values()}
    error = PmsError("POST", "/asset/KLBNA2/price-history", 500, "boom")
    pms = FakePms(known, fail={("POST", "/asset/KLBNA2/price-history"): error})
    result = Sync(pms).run(rows, characteristics)
    assert list(result.failed) == ["KLBNA2"] and "boom" in result.failed["KLBNA2"]
    assert result.updated == 5


def test_failed_creation_is_reported(rows, characteristics):
    error = PmsError("POST", "/asset", 400, "asset already exists for issuer")
    pms = FakePms(fail={("POST", "/asset"): error})
    result = Sync(pms).run([by_code(rows)["AALM12"]], characteristics)
    assert result.failed == {"AALM12": str(error)} and result.updated == 0


def test_lookup_is_batched(monkeypatch, rows, characteristics):
    monkeypatch.setattr(sync, "LOOKUP_BATCH", 4)
    pms = FakePms({d.isin.lower(): d.code for d in characteristics.values()})
    Sync(pms).run(rows, characteristics)
    lookups = [d for m, p, d in pms.calls if p == "/bulk/assets-external-identifiers"]
    assert [len(d["external_ticker"].split(",")) for d in lookups] == [4, 2]
    assert all(d["external_ticker"] == d["external_ticker"].lower() for d in lookups)


def test_lookup_errors_propagate(rows, characteristics):
    pms = FakePms(fail={("GET", "/external-identifier"): PmsError("GET", "/external-identifier", 401, "")})
    with pytest.raises(PmsError):
        Sync(pms).run(rows, characteristics)
