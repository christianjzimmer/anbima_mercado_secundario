"""SND (debentures.com.br) issuance characteristics: the ISIN of each debenture code.

The "caracteristicas" export is served as ``application/vnd.ms-excel`` but is plain
tab-separated latin-1 text. With ``Ativo=`` empty it lists every debenture ever
registered (about 10,000 rows, 6 MB), so one request covers a whole run.
"""

from __future__ import annotations

import csv
import datetime
import re
from dataclasses import dataclass, replace

from . import http

URL = "https://www.debentures.com.br/exploreosnd/consultaadados/emissoesdedebentures/caracteristicas_e.asp?Ativo={code}"
ENCODING = "latin-1"
HEADER_START = "Codigo do Ativo"


@dataclass(frozen=True)
class Debenture:
    code: str
    issuer: str
    isin: str
    status: str
    cnpj: str | None
    issue_date: datetime.date | None
    maturity_date: datetime.date | None
    nominal_value: float | None
    index: str | None
    incentivized: bool  # Lei 12.431


def download(code: str = "") -> str:
    data = http.get_bytes(URL.format(code=code), timeout=180)
    if data is None:
        raise http.HttpError("GET", URL.format(code=code), 404, "SND export not found")
    return data.decode(ENCODING)


def _date(value: str) -> datetime.date | None:
    try:
        return datetime.datetime.strptime(value, "%d/%m/%Y").date()
    except ValueError:
        return None


def _number(value: str) -> float | None:
    try:
        return float(value.replace(".", "").replace(",", "."))
    except ValueError:
        return None


def _cnpj(value: str) -> str | None:
    """14-digit CNPJ with valid check digits, else None."""
    # ponytail: digits only; alphanumeric CNPJs (2026+) give None
    if re.search(r"[A-Za-z]", value):
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) != 14:  # the export is text and keeps leading zeros: no padding
        return None
    if len(set(digits)) == 1:
        return None
    nums = [int(c) for c in digits]
    for n in (12, 13):
        weights = [*range(n - 7, 1, -1), *range(9, 1, -1)][:n]
        check = sum(w * d for w, d in zip(weights, nums, strict=False)) % 11
        if nums[n] != (0 if check < 2 else 11 - check):
            return None
    return digits


def parse(text: str) -> dict[str, Debenture]:
    """Debentures with an ISIN, by code. A registered row wins over an excluded one."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith(HEADER_START))
    except StopIteration:
        raise ValueError("SND export: header row not found") from None
    reader = csv.reader(lines[start:], delimiter="\t", quoting=csv.QUOTE_NONE)
    header = [cell.strip() for cell in next(reader)]
    missing = {"Codigo do Ativo", "Empresa", "ISIN", "Situacao", "Data de Vencimento"} - set(header)
    if missing:
        raise ValueError(f"SND export: columns missing: {sorted(missing)}")

    result: dict[str, Debenture] = {}
    cnpjs: dict[str, set[str]] = {}  # code -> the CNPJs listed at the kept row's rank
    for cells in reader:
        if len(cells) < len(header) // 2:
            continue
        row = {name: value.strip() for name, value in zip(header, cells, strict=False)}
        code, isin = row["Codigo do Ativo"].upper(), row["ISIN"].upper()
        if not code or len(isin) != 12:
            continue
        debenture = Debenture(
            code=code,
            issuer=row["Empresa"],
            isin=isin,
            status=row["Situacao"],
            cnpj=_cnpj(row.get("CNPJ", "")),
            issue_date=_date(row.get("Data de Emissao", "")),
            maturity_date=_date(row["Data de Vencimento"]),
            nominal_value=_number(row.get("Valor Nominal na Emissao", "")),
            index=row.get("indice") or None,
            incentivized=row.get("Deb. Incent. (Lei 12.431)") == "S",
        )
        kept = result.get(code)
        registered = debenture.status == "Registrado"
        if kept is None or (registered and kept.status != "Registrado"):
            cnpjs[code] = set()
        elif registered != (kept.status == "Registrado"):
            continue  # an excluded row after the registered one
        if kept is None or registered:
            result[code] = debenture
        if debenture.cnpj:
            cnpjs[code].add(debenture.cnpj)
    # different CNPJs at the kept rank give none: sync must never send a wrong issuer_doc_id
    for code, found in cnpjs.items():
        cnpj = next(iter(found)) if len(found) == 1 else None
        if result[code].cnpj != cnpj:
            result[code] = replace(result[code], cnpj=cnpj)
    if not result:
        raise ValueError("SND export has no debentures with an ISIN")
    return result
