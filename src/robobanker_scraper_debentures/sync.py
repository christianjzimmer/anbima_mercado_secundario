"""Push parsed ANBIMA rows to the PMS.

Same asset identity as the robobanker-jobs Node job it replaces
(node/bin/anbima/anbima_debentures.js), so the assets that job created are reused:

- an asset is found through its ISIN external identifier (lowercase ISIN);
- a missing one is created as ``sec_type=bond``, ``sub_sectype=debenture``, named
  ``DB | <code> | <issuer> | <dd/mm/yyyy> | <index>``, with an asset bond whose index
  links all point to ``cash in brl``, and the ISIN is attached to it.

Each debenture then gets, per reference date (``POST /asset/<uuid>/price-history``,
an idempotent upsert on asset, price type and date):

==================================  ============  ========  ===================
ANBIMA column                       price_type    is_yield  value
==================================  ============  ========  ===================
PU                                  lastprice     false     BRL
Taxa Indicativa                     midprice      true      rate / 100
Taxa de Compra                      bidprice      true      rate / 100
Taxa de Venda                       askprice      true      rate / 100
Intervalo Indicativo Minimo         lowprice      true      rate / 100
Intervalo Indicativo Maximo         highprice     true      rate / 100
==================================  ============  ========  ===================

A rate is what ANBIMA quotes for the debenture's index: the spread over DI for
"DI + x%", the percentage of DI for "x% do DI", the real rate for "IPCA + x%" and the
nominal rate for "PREFIXADO". With ``snapshot`` on, the newest date also updates the
asset's ``last_price`` and the bond's yields, duration and ISIN data, as
tesouro_prices.js does for government bonds.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .anbima import Row
from .pms import PmsClient, PmsError
from .snd import Debenture

log = logging.getLogger(__name__)

ISIN_IDENTIFIER = "ISIN"
NUMERAIRE = "cash in brl"
LOOKUP_BATCH = 500
BUSINESS_DAYS_PER_YEAR = 252
# Maturities are stored as epoch seconds of the day at 00:00 in Sao Paulo (UTC-3).
BRT_OFFSET = 10800
COMMENT = f"Updated by robobanker-scraper-debentures {__version__}"

PRICE_TYPES = [  # (field, price_type, is_yield)
    ("pu", "lastprice", False),
    ("taxa_indicativa", "midprice", True),
    ("taxa_compra", "bidprice", True),
    ("taxa_venda", "askprice", True),
    ("intervalo_indicativo_minimo", "lowprice", True),
    ("intervalo_indicativo_maximo", "highprice", True),
]


@dataclass
class Result:
    debentures: int = 0
    found: int = 0
    created: list[str] = field(default_factory=list)
    updated: int = 0
    prices: int = 0
    no_isin: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "debentures": self.debentures,
            "found": self.found,
            "created": self.created,
            "updated": self.updated,
            "prices": self.prices,
            "no_isin": self.no_isin,
            "failed": self.failed,
        }


# -- payloads ------------------------------------------------------------------------------
def yyyymmdd(iso_date: str) -> int:
    return int(iso_date.replace("-", ""))


def index_text(raw: str | None) -> str:
    """ANBIMA's index text as it ends an asset name: first ``,`` to ``.``, first ``%`` dropped."""
    return (raw or "").replace(",", ".", 1).replace("%", "", 1).strip()


def asset_name(row: Row) -> str:
    """The Node job's name, byte for byte (JS ``replace`` with a string swaps the first match only)."""
    maturity = row["repac_vencimento"]
    expiration = datetime.date.fromisoformat(maturity).strftime("%d/%m/%Y") if maturity else ""
    return f"DB | {row['codigo']} | {row['nome'] or ''} | {expiration} | {index_text(row['indice_correcao'])}"[:150]


def price_history(rows: Iterable[Row]) -> list[dict[str, Any]]:
    prices = []
    for row in rows:
        for name, price_type, is_yield in PRICE_TYPES:
            value = row[name]
            if value is None:
                continue
            prices.append(
                {
                    "price_type": price_type,
                    "is_yield": is_yield,
                    "price_date": yyyymmdd(row["data_referencia"]),
                    "value": round(value / 100, 10) if is_yield else value,
                }
            )
    return prices


def _epoch(date: datetime.date) -> int:
    return int(datetime.datetime(date.year, date.month, date.day, tzinfo=datetime.UTC).timestamp()) + BRT_OFFSET


def bond_update(row: Row, snd: Debenture) -> dict[str, Any]:
    """Bond fields for ``PUT /asset/<uuid>/bond`` (yields as fractions, durations in years)."""
    data: dict[str, Any] = {"cod_isin": snd.isin, "is_incentivated": "true" if snd.incentivized else "false"}
    maturity = snd.maturity_date or (
        datetime.date.fromisoformat(row["repac_vencimento"]) if row["repac_vencimento"] else None
    )
    if maturity:
        data["maturity_date"] = _epoch(maturity)
    if snd.nominal_value:
        data["val_nominal"] = snd.nominal_value
    for name, key in (("taxa_indicativa", "last_yield"), ("taxa_compra", "bid_yield"), ("taxa_venda", "ask_yield")):
        if row[name] is not None:
            data[key] = round(row[name] / 100, 10)
    if row["duration"] is not None:
        data["duration_macaulay"] = round(row["duration"] / BUSINESS_DAYS_PER_YEAR, 8)
    if row["pu"] is not None:
        data["unit_price"] = row["pu"]
    return data


# -- PMS steps -----------------------------------------------------------------------------
class Sync:
    def __init__(self, client: PmsClient, *, workers: int = 4, snapshot: bool = True):
        self.client = client
        self.workers = workers
        self.snapshot = snapshot
        self._isin_id: int | None = None
        self._numeraire: str | None = None

    def isin_identifier_id(self) -> int:
        if self._isin_id is None:
            self._isin_id = int(self.client.get("/external-identifier", {"name": ISIN_IDENTIFIER})["id"])
        return self._isin_id

    def numeraire_uuid(self) -> str:
        if self._numeraire is None:
            assets = self.client.get("/assets", {"asset_name": NUMERAIRE})["assets"]
            if len(assets) != 1:
                raise PmsError("GET", "/assets", None, f"expected one asset named {NUMERAIRE!r}, got {len(assets)}")
            self._numeraire = assets[0]["uuid"]
        return self._numeraire

    def lookup(self, isins: list[str]) -> dict[str, str]:
        """Asset uuid by uppercase ISIN, for the ISINs PMS knows."""
        found: dict[str, str] = {}
        for start in range(0, len(isins), LOOKUP_BATCH):
            batch = isins[start : start + LOOKUP_BATCH]
            answer = self.client.post(
                "/bulk/assets-external-identifiers",
                {"external_identifier_id": self.isin_identifier_id(), "external_ticker": ",".join(batch).lower()},
            )
            for ticker, entry in (answer.get("external_identifiers") or {}).items():
                uuid = (entry.get("asset") or {}).get("uuid")
                if uuid:
                    found[ticker.upper()] = uuid
        return found

    def _bond_indexes(self) -> dict[str, str]:
        numeraire = self.numeraire_uuid()
        return {
            key: numeraire
            for key in (
                "coupon_add_index_uuid",
                "coupon_mult_index_uuid",
                "principal_add_index_uuid",
                "real_index_uuid",
            )
        }

    def create(self, row: Row, snd: Debenture) -> str:
        """Find the asset by name (created earlier without an ISIN) or create it, then attach the ISIN."""
        name = asset_name(row)
        assets = self.client.get("/assets", {"asset_name": name, "sec_type": "bond", "sub_sectype": "debenture"})[
            "assets"
        ]
        if assets:
            uuid = assets[0]["uuid"]
            log.info("%s: asset found by name, attaching ISIN %s", row["codigo"], snd.isin)
        else:
            asset = {
                "name": name,
                "short_name": f"DB | {row['codigo']}",
                "issuer": row["nome"] or snd.issuer,
                "sec_type": "bond",
                "sub_sectype": "debenture",
                "country_of_risk": "BRAZIL",
                "asset_currency": "BRL",
                "quoted_currency": "BRL",
                "settle_currency": "BRL",
                "trade_currency": "BRL",
            }
            if snd.cnpj:
                asset["issuer_doc_id"] = snd.cnpj
            uuid = self.client.post("/asset", asset, retry=False)["uuid"]
            log.info("%s: asset created %s", row["codigo"], uuid)
        self.ensure_bond(uuid)
        self.client.post(
            f"/asset/{uuid}/external-identifier",
            {"external_identifier_id": self.isin_identifier_id(), "name": snd.isin.lower()},
            retry=False,
        )
        return uuid

    def ensure_bond(self, uuid: str) -> None:
        try:
            self.client.post(f"/asset/{uuid}/bond", self._bond_indexes(), retry=False)
        except PmsError as exc:
            if not (exc.status == 400 and "already" in exc.body):
                raise

    def put_bond(self, uuid: str, bond: dict[str, Any]) -> None:
        try:
            self.client.put(f"/asset/{uuid}/bond", bond)
        except PmsError as exc:
            if not (exc.status == 400 and "not found" in exc.body):
                raise
            self.ensure_bond(uuid)  # assets made by older jobs may lack the bond row
            self.client.put(f"/asset/{uuid}/bond", bond)

    def update(self, uuid: str, rows: list[Row], snd: Debenture) -> int:
        """Price history for every date, then (snapshot) asset last price and bond analytics."""
        prices = price_history(rows)
        if prices:
            self.client.post(f"/asset/{uuid}/price-history", prices)
        if self.snapshot:
            latest = max(rows, key=lambda r: r["data_referencia"])
            self.put_bond(uuid, bond_update(latest, snd))
            if latest["pu"] is not None:
                self.client.put(
                    f"/asset/{uuid}",
                    {
                        "last_price": latest["pu"],
                        "last_price_date": yyyymmdd(latest["data_referencia"]),
                        "comments": COMMENT,
                    },
                )
        return len(prices)

    def run(self, rows: list[Row], snd: dict[str, Debenture]) -> Result:
        by_code: dict[str, list[Row]] = {}
        for row in rows:
            by_code.setdefault(row["codigo"], []).append(row)
        result = Result(debentures=len(by_code))

        known = {code: snd[code] for code in by_code if code in snd}
        result.no_isin = sorted(set(by_code) - set(known))
        if result.no_isin:
            log.warning("no ISIN in SND, skipped: %s", ", ".join(result.no_isin))

        uuids = self.lookup(sorted({d.isin for d in known.values()}))
        result.found = sum(1 for d in known.values() if d.isin in uuids)

        # Sequential: POST /asset also creates the issuer firm, which is not safe to race.
        for code, debenture in sorted(known.items()):
            if debenture.isin in uuids:
                continue
            latest = max(by_code[code], key=lambda r: r["data_referencia"])
            try:
                uuids[debenture.isin] = self.create(latest, debenture)
                result.created.append(code)
            except PmsError as exc:
                result.failed[code] = str(exc)
                log.error("%s: %s", code, exc)

        def push(code: str) -> tuple[str, int | str]:
            try:
                return code, self.update(uuids[known[code].isin], by_code[code], known[code])
            except PmsError as exc:
                return code, str(exc)

        todo = sorted(code for code in known if known[code].isin in uuids)
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for code, outcome in pool.map(push, todo):
                if isinstance(outcome, str):
                    result.failed[code] = outcome
                    log.error("%s: %s", code, outcome)
                else:
                    result.updated += 1
                    result.prices += outcome
        return result
