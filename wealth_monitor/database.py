from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


SCHEMA_VERSION = 1
SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, display_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL,
  platform TEXT NOT NULL, asset_class TEXT NOT NULL, product_kind TEXT NOT NULL,
  account_ref TEXT, parent_id TEXT REFERENCES products(id), source_code TEXT,
  visibility TEXT NOT NULL DEFAULT 'history',
  classification_source TEXT NOT NULL DEFAULT 'name-rule',
  classification_confidence REAL NOT NULL DEFAULT 0.6,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS product_identity
  ON products(user_id, platform, COALESCE(account_ref,''), COALESCE(parent_id,''), COALESCE(source_code,''), name);
CREATE TABLE IF NOT EXISTS import_batches (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), kind TEXT NOT NULL,
  content_hash TEXT NOT NULL, report_date TEXT, source_name TEXT,
  parser_version TEXT, status TEXT NOT NULL DEFAULT 'completed',
  records_parsed INTEGER NOT NULL DEFAULT 0, records_skipped INTEGER NOT NULL DEFAULT 0,
  warnings_json TEXT, error_text TEXT, completed_at TEXT,
  imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, kind, content_hash)
);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), product_id TEXT NOT NULL REFERENCES products(id),
  event_date TEXT NOT NULL, event_type TEXT NOT NULL, cash_cny TEXT NOT NULL, shares TEXT,
  fee_cny TEXT NOT NULL DEFAULT '0', source_ref TEXT, import_batch_id INTEGER REFERENCES import_batches(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS snapshots (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), product_id TEXT NOT NULL REFERENCES products(id),
  as_of_date TEXT NOT NULL, market_value_cny TEXT NOT NULL, shares TEXT, nav TEXT,
  source TEXT NOT NULL, source_ref TEXT, import_batch_id INTEGER REFERENCES import_batches(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, product_id, as_of_date, source_ref)
);
CREATE TABLE IF NOT EXISTS remarks (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), product_id TEXT NOT NULL REFERENCES products(id),
  body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS nav_quotes (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), nav_date TEXT NOT NULL,
  nav TEXT NOT NULL, source TEXT NOT NULL, quote_kind TEXT NOT NULL DEFAULT 'unit',
  published_at TEXT, fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  confirmed INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1, raw_ref TEXT,
  UNIQUE(product_id, nav_date, source, revision)
);
CREATE INDEX IF NOT EXISTS nav_quotes_lookup ON nav_quotes(product_id, quote_kind, nav_date DESC);
CREATE TABLE IF NOT EXISTS refresh_jobs (
  id TEXT PRIMARY KEY, requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, completed_at TEXT,
  user_id TEXT NOT NULL REFERENCES users(id), status TEXT NOT NULL, requested_products TEXT NOT NULL,
  result_json TEXT, error_text TEXT,
  total_products INTEGER NOT NULL DEFAULT 0, success_count INTEGER NOT NULL DEFAULT 0,
  failure_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS product_refresh_status (
  product_id TEXT PRIMARY KEY REFERENCES products(id), status TEXT NOT NULL DEFAULT 'never',
  last_attempt_at TEXT, last_success_at TEXT, last_quote_date TEXT, source TEXT,
  quotes_count INTEGER NOT NULL DEFAULT 0, last_error TEXT
);
CREATE TABLE IF NOT EXISTS product_mappings (
  id INTEGER PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), mapping_type TEXT NOT NULL,
  mapping_value TEXT NOT NULL, source TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(product_id, mapping_type, mapping_value)
);
CREATE TABLE IF NOT EXISTS conversation_entries (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), message TEXT NOT NULL,
  parsed_json TEXT NOT NULL, applied_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _add_columns(connection: sqlite3.Connection, table: str, definitions: dict[str, str]) -> None:
    existing = _columns(connection, table)
    for name, definition in definitions.items():
        if name not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def migrate(connection: sqlite3.Connection) -> None:
    _add_columns(connection, "products", {
        "visibility": "TEXT NOT NULL DEFAULT 'history'",
        "classification_source": "TEXT NOT NULL DEFAULT 'name-rule'",
        "classification_confidence": "REAL NOT NULL DEFAULT 0.6",
    })
    _add_columns(connection, "import_batches", {
        "parser_version": "TEXT",
        "status": "TEXT NOT NULL DEFAULT 'completed'",
        "records_parsed": "INTEGER NOT NULL DEFAULT 0",
        "records_skipped": "INTEGER NOT NULL DEFAULT 0",
        "warnings_json": "TEXT",
        "error_text": "TEXT",
        "completed_at": "TEXT",
    })
    _add_columns(connection, "nav_quotes", {"quote_kind": "TEXT NOT NULL DEFAULT 'unit'"})
    _add_columns(connection, "refresh_jobs", {
        "total_products": "INTEGER NOT NULL DEFAULT 0",
        "success_count": "INTEGER NOT NULL DEFAULT 0",
        "failure_count": "INTEGER NOT NULL DEFAULT 0",
        "skipped_count": "INTEGER NOT NULL DEFAULT 0",
    })
    for row in connection.execute("SELECT id,account_ref FROM products WHERE account_ref IS NOT NULL"):
        value = row["account_ref"]
        if not value.startswith("sha256:"):
            digest = hashlib.sha256(value.encode()).hexdigest()
            connection.execute("UPDATE products SET account_ref=? WHERE id=?", (f"sha256:{digest}", row["id"]))
    connection.execute(
        "INSERT INTO schema_meta(key,value) VALUES('schema_version',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),),
    )


def connect(path: Path) -> sqlite3.Connection:
    parent_was_missing = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt" and parent_was_missing:
        os.chmod(path.parent, 0o700)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA)
    migrate(connection)
    connection.commit()
    if os.name != "nt":
        os.chmod(path, 0o600)
    return connection


def backup_database(source: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(source)) as source_connection, closing(
        sqlite3.connect(destination)
    ) as destination_connection:
        source_connection.backup(destination_connection)
        destination_connection.commit()
    if os.name != "nt":
        os.chmod(destination, 0o600)
    return destination


@contextmanager
def transaction(path: Path):
    connection = connect(path)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
