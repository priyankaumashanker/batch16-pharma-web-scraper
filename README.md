# Batch 16 - Pharma Web Scraper (Task 5)

Scrapes the specialty drug wholesale catalog (page_1.html, page_2.html) with
requests + BeautifulSoup, cleans the values, saves a CSV backup and loads the
table `stg_scraped_drug_catalog` in PostgreSQL (SQLite fallback for testing).

## Setup
1. Create a virtual environment and install packages:
   `pip install -r requirements.txt`
2. Copy `config/settings.example.ini` to `config/settings.ini` and fill in the
   database password (`settings.ini` is git-ignored).

## Run
From the repository root:

    python src/scrape_pharma_catalog.py

Local file mode is the default (`use_local_files = true`).

To test HTTP mode: set `use_local_files = false`, start a static server from
the repository root with `python -m http.server 8000`, then run the script.

## Outputs
- `output/scraped_drug_catalog.csv` - CSV backup (5 records)
- `logs/web_scraper.log` - run log
- Table `stg_scraped_drug_catalog` - 5 rows, 4 cold-chain, 1 ambient
