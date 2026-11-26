"""ANBIMA "Taxas de CRI e CRA": download and parse the 5-day CSV export.

The public page anbima.com.br/pt_br/informar/precos-e-indices/precos/taxas-de-cri-e-cra/
exports its last five business days as one CSV (Latin-1, ``;``-separated, decimal comma).
The file has no CRI/CRA column: CRA codes keep the ``CRA`` prefix, CRI codes are B3's
new-style codes. Without both ``filtroTermo`` and ``filtroData`` (empty is fine) the endpoint answers 500.
"""

from __future__ import annotations

import csv
import io

from . import http
from .anbima import ENCODING, MISSING, Row, parse_date, parse_number

URL = "https://www.anbima.com.br/pt_br/anbima/TaxasCriCraExport/exportarCSV?filtroTermo=&filtroData="

COLUMNS = [
    ("Data de Referência", "data_referencia"),
    ("Risco de Crédito", "risco_credito"),
    ("Emissor", "emissor"),
    ("Série", "serie"),
    ("Emissão", "emissao"),
    ("Código", "codigo"),
    ("Vencimento", "vencimento"),
    ("Índice / Correção", "indice_correcao"),
    ("Taxa Compra", "taxa_compra"),
    ("Taxa Venda", "taxa_venda"),
    ("Taxa Indicativa", "taxa_indicativa"),
    ("Desvio Padrão", "desvio_padrao"),
    ("PU", "pu"),
    ("% PU Par / % VNE", "pct_pu_par"),
    ("Duration", "duration"),
    ("Referência NTNB", "referencia_ntnb"),
    ("% Reune", "pct_reune"),
]
DATE_FIELDS = {"data_referencia", "vencimento", "referencia_ntnb"}
TEXT_FIELDS = {"risco_credito", "emissor", "serie", "emissao", "codigo", "indice_correcao"}
FIELDS = ["data_referencia", "tipo"] + [name for _, name in COLUMNS[1:]]


def _records(data: bytes) -> list[list[str]]:
    return [r for r in csv.reader(io.StringIO(data.decode(ENCODING)), delimiter=";") if any(c.strip() for c in r)]


def download() -> bytes | None:
    """The 5-day file, or ``None`` when it has no data row (nothing published)."""
    data = http.get_bytes(URL)
    return data if data is not None and len(_records(data)) > 1 else None


def parse(data: bytes) -> list[Row]:
    """One row per title and reference date. Fails loudly when the layout is not the expected one."""
    records = _records(data)
    header = [cell.strip() for cell in records[0]] if records else []
    if header != [title for title, _ in COLUMNS]:
        raise ValueError(f"unexpected layout: {header}")

    rows = []
    for number, cells in enumerate(records[1:], 2):
        if len(cells) != len(COLUMNS):
            raise ValueError(f"line {number}: expected {len(COLUMNS)} fields, got {len(cells)}")
        row: Row = {}
        for (_, name), value in zip(COLUMNS, (c.strip() for c in cells), strict=True):
            if value in MISSING:
                row[name] = None
            elif name in TEXT_FIELDS:
                row[name] = value
            elif name in DATE_FIELDS:
                row[name] = parse_date(value)
            else:
                row[name] = parse_number(value.removesuffix("%"))  # "% Reune" comes as "5%"
        row["tipo"] = "cra" if (row["codigo"] or "").startswith("CRA") else "cri"
        rows.append(row)
    return rows
