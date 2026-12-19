################################################################################
# Script Name   : scrape_pharma_catalog.py
# Objective     : Scrape specialty drug catalog pages (page_1.html, page_2.html)
#                 from a wholesale portal, normalize the extracted fields,
#                 save a CSV backup and load the data idempotently into the
#                 PostgreSQL table stg_scraped_drug_catalog.
# Created By    : Priyanka U
# Created Date  : 18-Dec-2026
# Modified By   :
# Modified Date :
#################################################################################
# PSEUDO CODE
#   1. Read settings from config/settings.ini and set up logging.
#   2. Connect to the database and create the target table if missing.
#   3. Fetch each catalog page (local file or HTTP request).
#   4. Parse the HTML and extract and clean the fields of each drug card.
#   5. Remove duplicate SKUs and save the data as a CSV backup.
#   6. Truncate and reload the table in one transaction, then log a summary.


import configparser
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

# Project root = parent of the src/ folder, so paths work from any directory
ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config" / "settings.ini"
TABLE = "stg_scraped_drug_catalog"
SQLITE_FALLBACK_URL = "sqlite:///pharma_catalog.db"
LOG_FORMAT = "%(asctime)s | %(levelname)s | %(message)s"
SCRIPT_NAME = Path(__file__).name
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

logger = logging.getLogger("web_scraper")


# =============================================================================
# PART A: Configuration, Logging & Schema Verification
# =============================================================================
def load_config(path: Path = CONFIG_FILE) -> configparser.ConfigParser:
    # Read settings.ini; fail early with a clear message if it is missing
    config = configparser.ConfigParser()
    if not config.read(path, encoding="utf-8"):
        raise FileNotFoundError(f"Config file not found: {path}")
    return config


def setup_logging(log_file: Path) -> None:
    # Send every log line to both the console and the log file
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()  # avoid duplicate lines if called twice
    for handler in (logging.StreamHandler(sys.stdout),
                    logging.FileHandler(log_file, encoding="utf-8")):
        handler.setFormatter(formatter)
        logger.addHandler(handler)


def log_step(number: int, status: str, description: str) -> None:
    # Write a uniform "step_N started/completed" line to the log
    logger.info("step_%d %s: %s", number, status, description)


def build_engine(config: configparser.ConfigParser) -> Engine:
    # Try PostgreSQL first; use the SQLite fallback if the server is unreachable
    db = config["database"]
    # URL.create handles special characters in the password safely
    url = URL.create(
        "postgresql+psycopg2",
        username=db["user"], password=db["password"],
        host=db["host"], port=int(db["port"]), database=db["dbname"],
    )
    try:
        engine = create_engine(url)
        with engine.connect():  # test the connection immediately
            pass
        logger.info("Connected to PostgreSQL at %s:%s/%s",
                    db["host"], db["port"], db["dbname"])
        return engine
    except Exception as exc:  # driver missing or server down
        logger.warning("PostgreSQL unavailable (%s); using SQLite fallback",
                       str(exc).splitlines()[0])
        return create_engine(SQLITE_FALLBACK_URL)


def ensure_schema(engine: Engine, sql_file: Path) -> None:
    # Run the CREATE TABLE IF NOT EXISTS script so the target table is present
    sql = sql_file.read_text(encoding="utf-8")
    with engine.begin() as conn:
        # Split on ';' so each statement is executed separately
        for statement in filter(None, (s.strip() for s in sql.split(";"))):
            conn.execute(text(statement))
    logger.info("Schema verified using %s", sql_file)


# =============================================================================
# PART B: Multi-Page HTML Fetching
# =============================================================================
def fetch_page(filename: str, scraping: configparser.SectionProxy) -> str | None:
    # Return raw HTML for one page, or None if it cannot be retrieved

    # Offline mode: read the file straight from disk
    if scraping.getboolean("use_local_files"):
        path = ROOT / scraping["local_html_dir"] / filename
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.error("Cannot read local file %s: %s", path, exc)
            return None

    # HTTP mode: timeout prevents hanging, raise_for_status flags non-200 codes
    url = f"{scraping['base_url'].rstrip('/')}/{filename}"
    try:
        response = requests.get(url, timeout=scraping.getint("request_timeout_sec"))
        response.raise_for_status()
        return response.text
    except requests.RequestException as exc:
        logger.error("HTTP fetch failed for %s: %s", url, exc)
        return None


# =============================================================================
# PART C: DOM Parsing, Cleansing & Normalization
# =============================================================================
def safe_text(card, tag: str, css_class: str, default: str = "") -> str:
    # Defensive lookup: return stripped text, or default if the tag is absent
    # (avoids AttributeError on None)
    element = card.find(tag, class_=css_class)
    return element.get_text(strip=True) if element else default


def parse_price(raw_price: str) -> float:
    # Remove $ and commas (anything except digits and '.') and cast to float
    cleaned = re.sub(r"[^0-9.]", "", raw_price)
    return round(float(cleaned), 2) if cleaned else 0.0


def parse_page(html: str, source_page: str) -> list[dict]:
    # Extract and normalize every drug card on one page
    soup = BeautifulSoup(html, "html.parser")
    records = []
    for card in soup.select("div.drug-card"):
        # SKU comes from the data-sku attribute, not from inner text
        sku = (card.get("data-sku") or "").strip().upper()
        if not sku:  # SKU is the primary key, so a card without one is unusable
            logger.warning("Skipping card without data-sku on %s", source_page)
            continue
        records.append({
            "sku_code": sku,
            "drug_name": safe_text(card, "h2", "drug-name"),
            "therapeutic_area": safe_text(card, "span", "therapeutic-area"),
            "dosage_form": safe_text(card, "span", "dosage-form"),
            "unit_price_usd": parse_price(safe_text(card, "span", "unit-price")),
            # True when the storage tag contains "cold-chain" (case-insensitive)
            "requires_cold_chain": "cold-chain" in safe_text(card, "span", "storage-tag").lower(),
            "stock_status": safe_text(card, "span", "stock-status").upper(),
            # Missing manufacturer tag (e.g. SKU-NEU-104) falls back to UNKNOWN
            "manufacturer": safe_text(card, "span", "manufacturer", default="UNKNOWN") or "UNKNOWN",
            "source_page": source_page,
        })
    logger.info("Parsed %d records from %s", len(records), source_page)
    return records


# =============================================================================
# PART D: CSV Backup, Idempotent Load & Summary
# =============================================================================
def load_to_db(df: pd.DataFrame, engine: Engine) -> None:
    # Truncate and reload inside one transaction, so reruns give identical
    # results and a failure rolls back without leaving the table empty
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text(f"TRUNCATE TABLE {TABLE}"))
        else:  # SQLite has no TRUNCATE
            conn.execute(text(f"DELETE FROM {TABLE}"))
        df.to_sql(TABLE, con=conn, if_exists="append", index=False)
    logger.info("Loaded %d rows into %s", len(df), TABLE)


def main() -> int:
    # Config and logging come first so that every later step can be logged
    config = load_config()
    paths = config["paths"]
    setup_logging(ROOT / paths["log_file"])
    logger.info("%s started at %s", SCRIPT_NAME, datetime.now().strftime(TIME_FORMAT))

    # ---- Part A: config, logging, DB engine and schema ----
    log_step(1, "started", "Load configuration and set up logging")
    scraping = config["scraping"]
    page_files = [p.strip() for p in scraping["page_files"].split(",") if p.strip()]
    log_step(1, "completed", f"Configuration loaded, {len(page_files)} page(s) to scrape")

    log_step(2, "started", "Connect to database and verify target table")
    engine = build_engine(config)
    ensure_schema(engine, ROOT / paths["sql_init_file"])
    log_step(2, "completed", f"Table {TABLE} is ready")

    # ---- Part B: fetch each page ----
    log_step(3, "started", "Fetch catalog pages")
    pages = {}
    for filename in page_files:
        html = fetch_page(filename, scraping)
        if html is None:  # failed page is logged and skipped, not fatal
            continue
        pages[filename] = html
        logger.info("Fetched %s", filename)
    log_step(3, "completed", f"{len(pages)} of {len(page_files)} page(s) fetched")

    # ---- Part C: parse and normalize ----
    log_step(4, "started", "Parse HTML and normalize drug records")
    all_records = []
    for filename, html in pages.items():
        all_records.extend(parse_page(html, filename))
    log_step(4, "completed", f"{len(all_records)} record(s) extracted")

    if not all_records:  # stop before touching the DB if nothing was scraped
        logger.error("No records extracted; aborting before touching the database")
        return 1

    # ---- Part D: dedupe, CSV backup, DB load, summary ----
    log_step(5, "started", "Remove duplicates and write CSV backup")
    df = pd.DataFrame(all_records).drop_duplicates(subset=["sku_code"], keep="first")
    df["unit_price_usd"] = df["unit_price_usd"].round(2)
    csv_path = ROOT / paths["output_csv"]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(csv_path, index=False)
    log_step(5, "completed", f"CSV backup written to {csv_path}")

    log_step(6, "started", f"Load data into {TABLE}")
    load_to_db(df, engine)
    log_step(6, "completed", f"{len(df)} row(s) loaded")

    logger.info("SUMMARY | html_files_parsed=%d | records_loaded=%d | cold_chain_items=%d",
                len(pages), len(df), int(df["requires_cold_chain"].sum()))
    logger.info("%s completed at %s", SCRIPT_NAME, datetime.now().strftime(TIME_FORMAT))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Log the full traceback, then exit with a failure code
        logger.exception("%s failed at %s", SCRIPT_NAME, datetime.now().strftime(TIME_FORMAT))
        sys.exit(1)