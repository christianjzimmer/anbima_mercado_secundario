from pathlib import Path

import pytest

from robobanker_scraper_debentures import cri_cra

FIXTURE = (Path(__file__).parent / "fixtures" / "anbima_cri_cra.csv").read_bytes()


@pytest.fixture
def rows():
    return cri_cra.parse(FIXTURE)


def test_parse_reads_every_row_of_the_fixture(rows):
    assert len(rows) == 13
    assert {row["data_referencia"] for row in rows} == {"2026-11-18", "2026-11-24", "2026-11-25"}
    assert all(set(row) == set(cri_cra.FIELDS) for row in rows)


def test_first_row(rows):
    assert rows[0] == {
        "data_referencia": "2026-11-25",
        "tipo": "cri",
        "risco_credito": "Pacaembu Construtora",
        "emissor": "VERT COMPANHIA SECURITIZADORA",
        "serie": "ª",
        "emissao": "166ª",
        "codigo": "25L2398303",
        "vencimento": "2032-12-28",
        "indice_correcao": "100% do DI",
        "taxa_compra": None,
        "taxa_venda": None,
        "taxa_indicativa": None,
        "desvio_padrao": None,
        "pu": None,
        "pct_pu_par": None,
        "duration": None,
        "referencia_ntnb": None,
        "pct_reune": None,
    }


def test_a_full_row_with_numbers_and_percent(rows):
    row = rows[1]
    assert row["codigo"] == "CRA024004H7"
    assert row["tipo"] == "cra"
    assert row["risco_credito"] == "SÃO MARTINHO S.A."
    assert (row["taxa_compra"], row["taxa_venda"], row["taxa_indicativa"]) == (103.45, 99.9333, 101.3306)
    assert (row["desvio_padrao"], row["pu"], row["pct_pu_par"], row["duration"]) == (1.12, 1011.01006931, 99.62, 519.02)
    assert row["pct_reune"] == 5.0


def test_ntnb_reference_and_index_forms(rows):
    by_code = {row["codigo"]: row for row in rows if row["data_referencia"] == "2026-11-25"}
    assert by_code["CRA019003JY"]["referencia_ntnb"] == "2028-08-15"
    assert by_code["CRA019003JY"]["indice_correcao"] == "IPCA + 3,5%"
    assert by_code["CRA024009Q2"]["indice_correcao"] == "DI + 0,35%"
    assert by_code["24D2765715"]["taxa_indicativa"] == 100.525


def test_empty_index_and_empty_risk_are_none(rows):
    sendas = [r for r in rows if r["codigo"] == "23F2455004"]
    assert [(r["indice_correcao"], r["risco_credito"]) for r in sendas] == [(None, "SENDAS DISTRIBUIDORA S.A.")]
    assert {r["risco_credito"] for r in rows if r["codigo"] == "25H0243071"} == {None}


def test_blank_cells_are_none():
    lines = FIXTURE.split(b"\n")
    cells = lines[3].split(b";")  # the 24D2765715 row, every field filled
    cells[8], cells[10], cells[7] = b"--", b"", b""  # Taxa Compra, Taxa Indicativa, Indice
    row = cri_cra.parse(lines[0] + b"\n" + b";".join(cells) + b"\n")[0]
    assert (row["taxa_compra"], row["taxa_indicativa"], row["indice_correcao"]) == (None, None, None)
    assert row["taxa_venda"] == 97.8375


def test_tipo_from_the_code(rows):
    assert {r["codigo"]: r["tipo"] for r in rows} == {
        "25L2398303": "cri", "CRA024004H7": "cra", "24D2765715": "cri", "CRA024009Q2": "cra",
        "23J0019601": "cri", "CRA02300JR6": "cra", "CRA019003JY": "cra", "23F2455004": "cri",
        "25H0243071": "cri",
    }  # fmt: skip


def test_unexpected_layout_fails_loudly():
    with pytest.raises(ValueError, match="layout"):
        cri_cra.parse(b"a;b\n1;2\n")


def test_download_none_without_data_rows(monkeypatch):
    header = FIXTURE.split(b"\n")[0] + b"\n"
    monkeypatch.setattr(cri_cra.http, "get_bytes", lambda url: header)
    assert cri_cra.download() is None
    monkeypatch.setattr(cri_cra.http, "get_bytes", lambda url: FIXTURE)
    assert cri_cra.download() == FIXTURE


def test_a_blank_code_does_not_break_the_parse():
    lines = FIXTURE.split(b"\n")
    cells = lines[3].split(b";")
    cells[5] = b""
    row = cri_cra.parse(lines[0] + b"\n" + b";".join(cells) + b"\n")[0]
    assert (row["codigo"], row["tipo"]) == (None, "cri")


def test_the_export_url_has_both_empty_filters():
    assert cri_cra.URL == (
        "https://www.anbima.com.br/pt_br/anbima/TaxasCriCraExport/exportarCSV?filtroTermo=&filtroData="
    )
