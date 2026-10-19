Scraper for ANBIMA's daily secondary market rates for debentures
("Mercado Secundário de Debêntures - Taxas Médias"). It runs on GitLab CI (see
[below](#running-on-gitlab)), on [Morph](https://morph.io) ([documentation](https://morph.io/documentation)),
or locally:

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

## Running on GitLab

`.gitlab-ci.yml` defines two jobs:

- `smoke-test` runs on every push: it scrapes the last 7 days into a throwaway
  database, to check that downloading and parsing still work.
- `scrape` runs from a pipeline schedule, or from **Build > Pipelines > Run pipeline**
  on the default branch. A CI job starts from a clean checkout, so the database is
  kept in the project's package registry: the job downloads the newest `data.sqlite`
  snapshot, adds the days not yet saved, and uploads the result as a new version of
  the generic package `anbima-debentures` (`ci/package_registry.py`). The newest 10
  snapshots are kept; set the CI/CD variable `SNAPSHOTS_TO_KEEP` to change that. It
  authenticates with the job token, so no access token is needed.

To run it daily, add a schedule under **Build > Pipeline schedules > New schedule**:
interval `0 21 * * 1-5`, cron timezone `America/Sao_Paulo`, target branch `main`.
ANBIMA publishes each day's file at about 19:45 Brasília time, and a missed day is
picked up by the next run as long as ANBIMA still has the file.

To get the data, open **Deploy > Package registry > anbima-debentures**, pick the
newest version and download `data.sqlite`.
