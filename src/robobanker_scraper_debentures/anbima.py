"""ANBIMA "Mercado Secundario de Debentures - Taxas Medias": download and parse.

ANBIMA publishes one file per business day at
  https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/dbYYMMDD.txt
and keeps only the last three to four weeks online. Holidays and days not yet
published answer 404.
"""

from __future__ import annotations

import datetime
import re
from typing import Any

from . import http

URL = "https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/db{:%y%m%d}.txt"
ENCODING = "latin-1"

# Header row as published, mapped to the field names used everywhere else.
COLUMNS = [
    ("Código", "codigo"),
    ("Nome", "nome"),
    ("Repac./  Venc.", "repac_vencimento"),
    ("Índice/ Correção", "indice_correcao"),
    ("Taxa de Compra", "taxa_compra"),
    ("Taxa de Venda", "taxa_venda"),
    ("Taxa Indicativa", "taxa_indicativa"),
    ("Desvio Padrão", "desvio_padrao"),
    ("Intervalo Indicativo Minimo", "intervalo_indicativo_minimo"),
    ("Intervalo Indicativo Máximo", "intervalo_indicativo_maximo"),
    ("PU", "pu"),
    ("% PU Par / % VNE", "pct_pu_par"),
    ("Duration", "duration"),
    ("% Reune", "pct_reune"),
    ("Referência NTN-B", "referencia_ntnb"),
]
DATE_FIELDS = {"repac_vencimento", "referencia_ntnb"}
TEXT_FIELDS = {"codigo", "nome", "indice_correcao"}
MISSING = {"", "--", "N/D"}

# "(*)": the bond has an early redemption/amortization clause.
# "(**)": that clause is already in its exercise period.
MARKER = re.compile(r"\s*\((\*{1,2})\)")

FIELDS = ["data_referencia", "codigo", "nome", "resgate_antecipado", "clausula_em_exercicio"] + [
    name for _, name in COLUMNS[2:]
]

Row = dict[str, Any]


def download(date: datetime.date) -> str | None:
    """The file for ``date``, or ``None`` when ANBIMA has not published one."""
    data = http.get_bytes(URL.format(date))
    return None if data is None else data.decode(ENCODING)


def parse_number(value: str) -> float:
    return float(value.replace(".", "").replace(",", "."))


def parse_date(value: str) -> str:
    return datetime.datetime.strptime(value, "%d/%m/%Y").date().isoformat()


def parse(text: str, date: datetime.date) -> list[Row]:
    """One row per debenture. Fails loudly when the layout is not the expected one."""
    lines = [line.strip() for line in text.splitlines()]
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("Código@"))
    except StopIteration:
        raise ValueError("header row not found; the response is not a debentures file") from None
    header = [cell.strip() for cell in lines[start].split("@")]
    if header != [title for title, _ in COLUMNS]:
        raise ValueError(f"unexpected layout: {header}")

    rows = []
    for number, line in enumerate(lines[start + 1 :], start + 2):
        if not line:
            continue
        cells = [cell.strip() for cell in line.split("@")]
        if len(cells) != len(COLUMNS):
            raise ValueError(f"line {number}: expected {len(COLUMNS)} fields, got {len(cells)}")
        row: Row = {"data_referencia": date.isoformat()}
        for (_, name), value in zip(COLUMNS, cells, strict=True):
            if value in MISSING:
                row[name] = None
            elif name in TEXT_FIELDS:
                row[name] = value
            elif name in DATE_FIELDS:
                row[name] = parse_date(value)
            else:
                row[name] = parse_number(value)
        markers = MARKER.findall(row["nome"] or "")
        row["nome"] = MARKER.sub("", row["nome"] or "") or None
        row["resgate_antecipado"] = int("*" in markers)
        row["clausula_em_exercicio"] = int("**" in markers)
        rows.append(row)
    if not rows:
        raise ValueError("file has no data rows")
    return rows
