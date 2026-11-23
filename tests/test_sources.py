import datetime

import pytest

from robobanker_scraper_debentures import anbima, snd
from tests.conftest import DATE


def by_code(rows):
    return {row["codigo"]: row for row in rows}


def test_anbima_parses_every_row(rows):
    assert [row["codigo"] for row in rows] == ["AALM12", "ADPA21", "AEGE16", "KLBNA2", "ACRC21", "FEPS11", "ORIG21"]
    assert all(row["data_referencia"] == "2026-10-16" for row in rows)
    assert all(set(row) == set(anbima.FIELDS) for row in rows)


def test_anbima_numbers_dates_and_markers(rows):
    row = by_code(rows)["AALM12"]
    assert row["nome"] == "AURA ALMAS MINERACAO S.A."
    assert (row["resgate_antecipado"], row["clausula_em_exercicio"]) == (1, 0)
    assert row["repac_vencimento"] == "2030-10-02"
    assert row["indice_correcao"] == "DI + 1,6%"
    assert (row["taxa_compra"], row["taxa_venda"], row["taxa_indicativa"]) == (0.9291, 0.7084, 0.877)
    assert row["pu"] == 1020.257567
    assert row["duration"] == 527.37
    assert row["pct_reune"] == 45.0
    assert row["referencia_ntnb"] is None

    both = by_code(rows)["AEGE16"]
    assert both["nome"] == "EQUIPAV SANEAMENTO S.A."
    assert (both["resgate_antecipado"], both["clausula_em_exercicio"]) == (1, 1)

    assert by_code(rows)["ACRC21"]["referencia_ntnb"] == "2035-05-15"
    assert by_code(rows)["KLBNA2"]["pu"] == 10284.66606  # thousands separator


def test_anbima_missing_values_are_none(rows):
    row = by_code(rows)["ORIG21"]
    assert row["indice_correcao"] == "PREFIXADO 14,15%"
    assert all(row[name] is None for name in ("taxa_compra", "taxa_indicativa", "pu", "pct_pu_par", "duration"))
    assert by_code(rows)["ADPA21"]["taxa_compra"] is None  # "--"


def test_anbima_rejects_other_layouts(anbima_text):
    with pytest.raises(ValueError, match="header row not found"):
        anbima.parse("<html>404</html>", DATE)
    with pytest.raises(ValueError, match="unexpected layout"):
        anbima.parse(anbima_text.replace("Taxa Indicativa", "Taxa"), DATE)
    with pytest.raises(ValueError, match="expected 15 fields, got 14"):
        anbima.parse(anbima_text.replace("@45@", "@"), DATE)
    header_only = anbima_text.split("\r\n")[:3]
    with pytest.raises(ValueError, match="no data rows"):
        anbima.parse("\r\n".join(header_only), DATE)


def test_anbima_download_url(monkeypatch):
    seen = []
    monkeypatch.setattr("robobanker_scraper_debentures.http.get_bytes", lambda url: seen.append(url))
    assert anbima.download(datetime.date(2026, 10, 12)) is None
    assert seen == ["https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/db261012.txt"]


def test_snd_maps_codes_to_isins(characteristics):
    assert sorted(characteristics) == ["AALM12", "ACRC21", "ADPA21", "AEGE16", "KLBNA2", "ORIG21"]
    aalm = characteristics["AALM12"]
    assert aalm == snd.Debenture(
        code="AALM12",
        issuer="AURA ALMAS MINERACAO S.A.",
        isin="BRAALMDBS017",
        status="Registrado",
        cnpj="08213823000107",
        issue_date=datetime.date(2024, 10, 2),
        maturity_date=datetime.date(2030, 10, 2),
        nominal_value=1000.0,
        index="DI",
        incentivized=False,
    )
    assert characteristics["ACRC21"].incentivized
    assert characteristics["ORIG21"].index == "PRÉ"  # latin-1
    assert characteristics["KLBNA2"].nominal_value == 10000.0


def test_snd_cnpj_is_14_digits_or_none():
    assert snd._cnpj("33.000.167/0001-01") == "33000167000101"
    assert snd._cnpj(" 08213823000107 ") == "08213823000107"
    for bad in (
        "",
        "--",
        "8213823000107",
        "191",
        "33000167000102",
        "330001670001011",
        "00000000000000",
        "3300016700010A",
    ):
        assert snd._cnpj(bad) is None


def test_snd_rejects_other_layouts():
    with pytest.raises(ValueError, match="header row not found"):
        snd.parse("PARA CONSULTAR ...\r\n")
    with pytest.raises(ValueError, match="columns missing"):
        snd.parse("Codigo do Ativo\tEmpresa\r\nX\tY\r\n")


def _snd(*rows):
    head = "Codigo do Ativo\tEmpresa\tSituacao\tISIN\tData de Vencimento\tCNPJ"
    return "\r\n".join([head, *("\t".join(r) for r in rows)])


A, B = "33000167000101", "08213823000107"


def test_snd_repeated_code_registered_row_wins_whatever_the_order():
    for rows in (
        [("X11", "N", "Excluido", "BRXXXXDBS011", "", A), ("X11", "N", "Registrado", "BRXXXXDBS011", "", B)],
        [("X11", "N", "Registrado", "BRXXXXDBS011", "", B), ("X11", "N", "Excluido", "BRXXXXDBS011", "", A)],
    ):
        assert snd.parse(_snd(*rows))["X11"].cnpj == B


def test_snd_repeated_code_different_cnpjs_at_the_same_rank_give_none():
    for status in ("Registrado", "Excluido"):
        rows = [("X11", "N", status, "BRXXXXDBS011", "", c) for c in (A, B, A)]
        assert snd.parse(_snd(*rows))["X11"].cnpj is None
    same = [("X11", "N", "Registrado", "BRXXXXDBS011", "", c) for c in (A, "", A)]
    assert snd.parse(_snd(*same))["X11"].cnpj == A
