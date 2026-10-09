# Scraper for ANBIMA's "Mercado Secundario de Debentures - Taxas Medias".
#
# ANBIMA publishes one file per business day at
#   https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/dbYYMMDD.txt
# but only keeps the last few weeks online, so this scraper is meant to run
# daily: each run checks the recent past and saves any day not yet stored.
#
# Output: table "data" in data.sqlite (as morph.io expects), one row per
# debenture per reference date.

import argparse
import datetime
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

URL = "https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/db{:%y%m%d}.txt"
DATABASE = "data.sqlite"
ENCODING = "latin-1"
USER_AGENT = "Mozilla/5.0 (compatible; anbima-mercado-secundario scraper)"

# Header row as published, mapped to the column names used in the database.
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
FIELDS = [
    "data_referencia", "codigo", "nome", "resgate_antecipado",
    "clausula_em_exercicio",
] + [name for _, name in COLUMNS[2:]]


def download(date):
    """Return the file contents for ``date``, or None if it isn't published."""
    request = urllib.request.Request(URL.format(date), headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read().decode(ENCODING)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if attempt == 2 or error.code < 500:
                raise
        except urllib.error.URLError:
            if attempt == 2:
                raise
        time.sleep(5 * (attempt + 1))


def parse_number(value):
    return float(value.replace(".", "").replace(",", "."))


def parse_date(value):
    return datetime.datetime.strptime(value, "%d/%m/%Y").date().isoformat()


def parse(text, date):
    lines = [line.strip() for line in text.splitlines()]
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("Código@"))
    except StopIteration:
        raise ValueError("header row not found; the response is not a debentures file")
    header = [cell.strip() for cell in lines[start].split("@")]
    if header != [title for title, _ in COLUMNS]:
        raise ValueError("unexpected layout: {}".format(header))

    rows = []
    for number, line in enumerate(lines[start + 1:], start + 2):
        if not line:
            continue
        cells = [cell.strip() for cell in line.split("@")]
        if len(cells) != len(COLUMNS):
            raise ValueError("line {}: expected {} fields, got {}".format(
                number, len(COLUMNS), len(cells)))
        row = {"data_referencia": date.isoformat()}
        for (_, name), value in zip(COLUMNS, cells):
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


def save(connection, rows):
    with connection:
        connection.executemany(
            "INSERT OR REPLACE INTO data ({}) VALUES ({})".format(
                ", ".join(FIELDS), ", ".join("?" * len(FIELDS))),
            [[row[field] for field in FIELDS] for row in rows])


def saved_dates(connection):
    return {row[0] for row in connection.execute("SELECT DISTINCT data_referencia FROM data")}


def candidate_dates(days):
    today = datetime.date.today()
    dates = (today - datetime.timedelta(days=offset) for offset in range(days + 1))
    return [date for date in dates if date.weekday() < 5]


def main():
    parser = argparse.ArgumentParser(description="Scrape ANBIMA debentures secondary market rates.")
    parser.add_argument("dates", nargs="*", metavar="YYYY-MM-DD",
                        help="reference dates to (re)download; default: recent days not yet saved")
    parser.add_argument("--days", type=int, default=35,
                        help="how many calendar days back to check (default: %(default)s)")
    args = parser.parse_args()

    connection = sqlite3.connect(DATABASE)
    connection.execute(SCHEMA)
    if args.dates:
        dates = [datetime.datetime.strptime(d, "%Y-%m-%d").date() for d in args.dates]
    else:
        done = saved_dates(connection)
        dates = [d for d in candidate_dates(args.days) if d.isoformat() not in done]

    failures = 0
    for date in sorted(dates):
        try:
            text = download(date)
            if text is None:
                print("{}: not published".format(date))
                continue
            rows = parse(text, date)
            save(connection, rows)
            print("{}: saved {} debentures".format(date, len(rows)))
        except Exception as error:
            failures += 1
            print("{}: FAILED: {}".format(date, error), file=sys.stderr)
    connection.close()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
