Scraper for ANBIMA's daily secondary market rates for debentures
("Mercado Secundário de Debêntures - Taxas Médias"). It runs on
[Morph](https://morph.io) ([documentation](https://morph.io/documentation)) or locally:

    python3 scraper.py                # save recent days not yet in data.sqlite
    python3 scraper.py 2026-10-08     # (re)download specific reference dates
    python3 scraper.py --days 10      # only look 10 calendar days back (default 35)

It downloads `https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/dbYYMMDD.txt`
for each weekday in the lookback window. ANBIMA only keeps about the last three to four
weeks of files online, so run it daily to build up history.

Data is saved to the `data` table in `data.sqlite`, one row per debenture per
reference date (primary key `data_referencia`, `codigo`). Dates are ISO (`YYYY-MM-DD`),
numbers use a decimal point, and `--`/`N/D` in the source are stored as NULL.

| column | source column |
| --- | --- |
| `data_referencia` | reference date (from the file name) |
| `codigo` | Código |
| `nome` | Nome, without the `(*)`/`(**)` markers |
| `resgate_antecipado` | 1 if marked `(*)`: has an early redemption/amortization clause |
| `clausula_em_exercicio` | 1 if marked `(**)`: that clause is in its exercise period |
| `repac_vencimento` | Repac./ Venc. |
| `indice_correcao` | Índice/ Correção, as published (e.g. `DI + 1,6%`, `IPCA + 7,4%`, `108% do DI`) |
| `taxa_compra`, `taxa_venda`, `taxa_indicativa` | Taxa de Compra / de Venda / Indicativa |
| `desvio_padrao` | Desvio Padrão |
| `intervalo_indicativo_minimo`, `intervalo_indicativo_maximo` | Intervalo Indicativo Mínimo / Máximo |
| `pu` | PU |
| `pct_pu_par` | % PU Par / % VNE |
| `duration` | Duration (business days) |
| `pct_reune` | % Reune |
| `referencia_ntnb` | Referência NTN-B (maturity of the reference NTN-B) |

## GitLab CI

`.gitlab-ci.yml` runs a smoke test on every push: it scrapes the last 7 days into a
throwaway database, to check that downloading and parsing still work. It doesn't
schedule runs or keep data; that happens in Kestra, which runs the Docker image Jenkins
builds from this project.

The scraper reads and writes `data.sqlite` in its working directory and uses it to
skip days already saved, so each Kestra run needs the previous run's `data.sqlite`.
Without it, the history is limited to the few weeks ANBIMA still has online.
