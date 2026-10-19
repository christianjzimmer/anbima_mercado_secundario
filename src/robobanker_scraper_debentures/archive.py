"""Local SQLite copy of every parsed row, all columns included.

PMS has no slot for desvio padrao, % PU par, % Reune or the NTN-B reference, and
ANBIMA deletes its files after a few weeks, so this archive is the only full history.
The table layout is the one the morph.io version of this scraper wrote.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path

from .anbima import FIELDS, Row

SCHEMA = """
CREATE TABLE IF NOT EXISTS data (
    data_referencia TEXT NOT NULL,
    codigo TEXT NOT NULL,
    nome TEXT,
    resgate_antecipado INTEGER,
    clausula_em_exercicio INTEGER,
    repac_vencimento TEXT,
    indice_correcao TEXT,
    taxa_compra REAL,
    taxa_venda REAL,
    taxa_indicativa REAL,
    desvio_padrao REAL,
    intervalo_indicativo_minimo REAL,
    intervalo_indicativo_maximo REAL,
    pu REAL,
    pct_pu_par REAL,
    duration REAL,
    pct_reune REAL,
    referencia_ntnb TEXT,
    PRIMARY KEY (data_referencia, codigo)
)
"""


class Archive:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute(SCHEMA)

    def save(self, rows: Iterable[Row]) -> None:
        with self.connection:
            self.connection.executemany(
                "INSERT OR REPLACE INTO data ({}) VALUES ({})".format(", ".join(FIELDS), ", ".join("?" * len(FIELDS))),
                [[row[name] for name in FIELDS] for row in rows],
            )

    def dates(self) -> set[str]:
        return {row[0] for row in self.connection.execute("SELECT DISTINCT data_referencia FROM data")}

    def close(self) -> None:
        self.connection.close()
