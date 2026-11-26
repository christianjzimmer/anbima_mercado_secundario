"""Push ANBIMA CRI/CRA rates to the PMS.

A CRI/CRA is a ``sec_type=bond`` asset with ``sub_sectype`` ``cri`` or ``cra``, named
``CRI | <code> | <securitiser> | <dd/mm/yyyy> | <index>`` (``CRA | ...`` for a CRA). The index
text is made as for a debenture, and a prefixed title (no index in the file) ends in ``PRE``,
which is how the PMS reads the index back from the name.

Price history holds only ``midprice`` rows (``is_yield``): the Taxa Indicativa divided by 100, in
the index's own unit (a multiple of the DI, or a fraction for "IPCA + x%"). Each title's debtor
("Risco de Credito") is matched to a firm and sent to the credit-risk debtors route.
"""

from __future__ import annotations

import datetime
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .anbima import Row
from .pms import PmsError
from .sync import BUSINESS_DAYS_PER_YEAR, COMMENT, Sync, _epoch, index_text, yyyymmdd

log = logging.getLogger(__name__)

MATCH_PATH = "/api/v1/credit-risk/system/firms/match"
DEBTORS_PATH = "/api/v1/credit-risk/system/credit-titles/debtors"
PMS_BATCH = 2000
NAME_LIMIT = 255


@dataclass
class CriCraResult:
    titles: int = 0
    found: int = 0
    created: list[str] = field(default_factory=list)
    updated: int = 0
    prices: int = 0
    skipped: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    debtors_matched: int = 0
    debtors_missed: list[str] = field(default_factory=list)
    debtor_results: dict[str, int] = field(default_factory=dict)  # PMS answer per title: result kind -> count

    def as_dict(self) -> dict[str, Any]:
        return {
            "titles": self.titles,
            "found": self.found,
            "created": self.created,
            "updated": self.updated,
            "prices": self.prices,
            "skipped": self.skipped,
            "failed": self.failed,
            "debtors_matched": self.debtors_matched,
            "debtors_missed": self.debtors_missed,
            "debtor_results": self.debtor_results,
        }


def asset_name(row: Row) -> str:
    expiration = datetime.date.fromisoformat(row["vencimento"]).strftime("%d/%m/%Y")
    index = index_text(row["indice_correcao"]) or "PRE"
    return f"{row['tipo'].upper()} | {row['codigo']} | {row['emissor'] or ''} | {expiration} | {index}"[:150]


def midprices(rows: list[Row]) -> list[dict[str, Any]]:
    return [
        {
            "price_type": "midprice",
            "is_yield": True,
            "price_date": yyyymmdd(row["data_referencia"]),
            "value": round(row["taxa_indicativa"] / 100, 10),
        }
        for row in rows
        if row["taxa_indicativa"] is not None
    ]


def bond_update(row: Row) -> dict[str, Any]:
    data: dict[str, Any] = {"maturity_date": _epoch(datetime.date.fromisoformat(row["vencimento"]))}
    if row["taxa_indicativa"] is not None:
        data["last_yield"] = round(row["taxa_indicativa"] / 100, 10)
    if row["duration"] is not None:
        data["duration_macaulay"] = round(row["duration"] / BUSINESS_DAYS_PER_YEAR, 8)
    if row["pu"] is not None:
        data["unit_price"] = row["pu"]
    return data


def debtor_name(row: Row) -> str:
    return (row["risco_credito"] or "").strip()[:NAME_LIMIT]


class CriCraSync(Sync):
    def match_firms(self, names: list[str]) -> dict[str, dict[str, Any] | None]:
        matches: dict[str, dict[str, Any] | None] = {}
        for start in range(0, len(names), PMS_BATCH):
            answer = self.client.post(MATCH_PATH, {"names": names[start : start + PMS_BATCH]})
            matches.update(answer.get("matches") or {})
        return matches

    def find_or_create(self, row: Row, firm: dict[str, Any] | None, result: CriCraResult) -> str:
        name = asset_name(row)
        query = {"asset_name": name, "sec_type": "bond", "sub_sectype": row["tipo"]}
        assets = self.client.get("/assets", query)["assets"]
        if assets:
            result.found += 1
            return assets[0]["uuid"]
        asset = {
            "name": name,
            "short_name": f"{row['tipo'].upper()} | {row['codigo']}",
            "issuer": (firm or {}).get("name") or row["emissor"],
            "sec_type": "bond",
            "sub_sectype": row["tipo"],
            "country_of_risk": "BRAZIL",
            "asset_currency": "BRL",
            "quoted_currency": "BRL",
            "settle_currency": "BRL",
            "trade_currency": "BRL",
        }
        uuid = self.client.post("/asset", asset, retry=False)["uuid"]
        result.created.append(row["codigo"])
        return uuid

    def push(self, uuid: str, rows: list[Row]) -> int:
        prices = midprices(rows)
        if prices:
            self.client.post(f"/asset/{uuid}/price-history", prices)
        if self.snapshot:
            latest = max(rows, key=lambda r: r["data_referencia"])
            self.put_bond(uuid, bond_update(latest))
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

    def run(self, rows: list[Row]) -> CriCraResult:  # type: ignore[override]
        by_code: dict[str, list[Row]] = {}
        unusable = set()
        for row in rows:
            if row["codigo"] and row["vencimento"]:
                by_code.setdefault(row["codigo"], []).append(row)
            else:
                unusable.add(row["codigo"] or (row["emissor"], row["serie"], row["emissao"]))
        result = CriCraResult(titles=len(by_code), skipped=len(unusable - set(by_code)))
        latest = {code: max(rs, key=lambda r: r["data_referencia"]) for code, rs in by_code.items()}

        matches = self.match_firms(sorted({n for row in latest.values() if (n := debtor_name(row))}))

        # Sequential: POST /asset also creates the issuer firm, which is not safe to race.
        uuids: dict[str, str] = {}
        for code, row in sorted(latest.items()):
            try:
                uuids[code] = self.find_or_create(row, matches.get(debtor_name(row)), result)
                self.ensure_bond(uuids[code])
            except PmsError as exc:
                uuids.pop(code, None)
                result.failed[code] = str(exc)
                log.error("%s: %s", code, exc)

        def push(code: str) -> tuple[str, int | str]:
            try:
                return code, self.push(uuids[code], by_code[code])
            except PmsError as exc:
                return code, str(exc)

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for code, outcome in pool.map(push, sorted(uuids)):
                if isinstance(outcome, str):
                    result.failed[code] = outcome
                    log.error("%s: %s", code, outcome)
                else:
                    result.updated += 1
                    result.prices += outcome
        self.send_debtors(result, latest, uuids, matches)
        return result

    def send_debtors(
        self,
        result: CriCraResult,
        latest: dict[str, Row],
        uuids: dict[str, str],
        matches: dict[str, dict[str, Any] | None],
    ) -> None:
        items = []
        missed = set()
        for code in sorted(uuids):
            row = latest[code]
            name = debtor_name(row)
            if not name:
                missed.add("")  # no debtor in the file: nothing to send
                continue
            firm = matches.get(name)
            result.debtors_matched += bool(firm)
            if not firm:
                missed.add(name)
            items.append(
                {
                    "assetUuid": uuids[code],
                    "debtorName": name,
                    "firmId": firm["firmId"] if firm else None,
                    "securitiserName": (row["emissor"] or "")[:NAME_LIMIT],
                }
            )
        result.debtors_missed = sorted(missed)
        for start in range(0, len(items), PMS_BATCH):
            try:
                answer = self.client.put(DEBTORS_PATH, {"titles": items[start : start + PMS_BATCH]})
                for item in (answer or {}).get("results", []):
                    kind = str(item.get("result"))
                    result.debtor_results[kind] = result.debtor_results.get(kind, 0) + 1
            except PmsError as exc:
                result.failed["debtors"] = str(exc)
                log.error("debtors: %s", exc)
