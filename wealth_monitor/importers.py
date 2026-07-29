from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pdfplumber

from .config import ALIPAY_ACCOUNT_PARENTS, LEGACY_USER_IDS


PARENTS = {
    "安盈求进": "alipay:combo:anying",
    "7日理财+": "alipay:combo:7day",
    "帮你投": "alipay:bangnitou",
}
PARSER_VERSION = "alipay-pdf-v1"


def clean(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "")


def money(value: str | None) -> Decimal:
    value = clean(value)
    return Decimal("0") if value in ("", "/") else Decimal(value.replace(",", ""))


def parse_date(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return datetime.strptime(digits[:8], "%Y%m%d").date().isoformat()


def stable_id(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def scoped_product_id(user_id: str, product_id: str) -> str:
    """Scope product identities by local profile; legacy IDs are configured outside the repository."""
    if user_id in LEGACY_USER_IDS:
        return product_id
    return f"user:{stable_id(user_id)}:{product_id}"


def account_fingerprint(account_ref: str) -> str:
    return f"sha256:{hashlib.sha256(clean(account_ref).encode()).hexdigest()}"


def asset_class(name: str) -> str:
    if "债券" in name or "短债" in name or "货币" in name:
        return "固收"
    if "黄金" in name:
        return "另类"
    if "股票" in name or "指数" in name or "ETF" in name:
        return "权益"
    if "混合" in name or "FOF" in name:
        return "混合"
    return "待分类"


def parent_for(raw_name: str, account_ref: str) -> str | None:
    configured_parent = ALIPAY_ACCOUNT_PARENTS.get(account_fingerprint(account_ref))
    if configured_parent in PARENTS:
        return PARENTS[configured_parent]
    for name, product_id in PARENTS.items():
        if f"({name})" in raw_name:
            return product_id
    return None


def upsert_product(conn: sqlite3.Connection, *, product_id: str, user_id: str, name: str,
                   platform: str, category: str, kind: str, account_ref: str | None = None,
                   parent_id: str | None = None, source_code: str | None = None, visibility: str = "history",
                   classification_source: str = "name-rule", classification_confidence: float = 0.6) -> None:
    owner = conn.execute("SELECT user_id FROM products WHERE id=?", (product_id,)).fetchone()
    if owner and owner["user_id"] != user_id:
        raise ValueError("产品标识已属于其他用户")
    conn.execute(
        """INSERT INTO products(id,user_id,name,platform,asset_class,product_kind,account_ref,parent_id,source_code,visibility,
                                classification_source,classification_confidence)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
           name=excluded.name, asset_class=CASE WHEN products.classification_source='manual' THEN products.asset_class ELSE excluded.asset_class END,
           classification_source=CASE WHEN products.classification_source='manual' THEN products.classification_source ELSE excluded.classification_source END,
           classification_confidence=CASE WHEN products.classification_source='manual' THEN products.classification_confidence ELSE excluded.classification_confidence END,
           visibility=CASE WHEN excluded.visibility='active' THEN 'active' ELSE products.visibility END""",
        (product_id, user_id, name, platform, category, kind, account_ref, parent_id, source_code, visibility,
         classification_source, classification_confidence),
    )


def ensure_parent_products(conn: sqlite3.Connection, user_id: str) -> None:
    for name, product_id in PARENTS.items():
        upsert_product(conn, product_id=scoped_product_id(user_id, product_id), user_id=user_id, name=name, platform="支付宝",
                       category="组合", kind="portfolio", visibility="active",
                       classification_source="confirmed-parent", classification_confidence=1.0)


def table_rows(path: Path, first: int, last: int, header: str, key_index: int):
    result = []
    with pdfplumber.open(path) as pdf:
        for page_no in range(first, last + 1):
            rows = pdf.pages[page_no - 1].extract_table(
                {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
            ) or []
            rows = [row for row in rows if row[0] != header and any(row)]
            if rows and not clean(rows[0][key_index]) and result:
                _, previous = result.pop()
                rows[0] = [clean(left) + clean(right) for left, right in zip(previous, rows[0])]
            result.extend((page_no, row) for row in rows)
    return result


def parse_holdings(path: Path) -> list[dict]:
    with pdfplumber.open(path) as pdf:
        last = len(pdf.pages)
    rows = []
    for _, row in table_rows(path, 2, last, "序号", 3):
        if len(row) != 8 or not clean(row[3]):
            continue
        rows.append({
            "account_ref": clean(row[1]), "name": clean(row[2]), "code": clean(row[3]),
            "shares": money(row[4]), "nav": money(row[5]), "date": parse_date(row[6]), "value": money(row[7]),
        })
    return rows


def parse_details(path: Path) -> list[dict]:
    with pdfplumber.open(path) as pdf:
        last = len(pdf.pages) - 1
    rows = []
    for _, row in table_rows(path, 2, last, "订单号", 2):
        if len(row) != 12 or not clean(row[2]):
            continue
        rows.append({
            "order": clean(row[0]), "date": parse_date(row[1]), "type": clean(row[2]), "name": clean(row[3]),
            "combo": clean(row[4]), "code": clean(row[5]), "amount": money(row[8]), "shares": money(row[9]), "fee": money(row[10]),
        })
    return rows


def holdings_report_date(raw_holdings: list[dict], source_name: str) -> str | None:
    match = re.search(r"(20\d{2})(\d{2})(\d{2})", source_name)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    dates = sorted(row["date"] for row in raw_holdings)
    return dates[len(dates) // 2] if dates else None


def new_batch(conn: sqlite3.Connection, user_id: str, kind: str, payload: bytes, source_name: str, report_date: str | None) -> int | None:
    digest = hashlib.sha256(payload).hexdigest()
    existing = conn.execute("SELECT id FROM import_batches WHERE user_id=? AND kind=? AND content_hash=?", (user_id, kind, digest)).fetchone()
    if existing:
        return None
    cursor = conn.execute(
        """INSERT INTO import_batches(user_id,kind,content_hash,report_date,source_name,parser_version,status)
           VALUES(?,?,?,?,?,?,?)""",
        (user_id, kind, digest, report_date, source_name, PARSER_VERSION, "importing"),
    )
    return cursor.lastrowid


def import_alipay(conn: sqlite3.Connection, user_id: str, holdings_bytes: bytes, holdings_name: str,
                  details_bytes: bytes | None = None, details_name: str | None = None) -> dict:
    ensure_parent_products(conn, user_id)
    with tempfile.TemporaryDirectory() as directory:
        holdings_path = Path(directory) / "holdings.pdf"
        holdings_path.write_bytes(holdings_bytes)
        raw_holdings = parse_holdings(holdings_path)
        if not raw_holdings:
            raise ValueError("持仓 PDF 中没有识别到有效记录")
        report_date = holdings_report_date(raw_holdings, holdings_name)
        if not report_date:
            raise ValueError("无法确定持仓报告日")
        holding_batch = new_batch(conn, user_id, "alipay-holdings", holdings_bytes, holdings_name, report_date)
        if holding_batch is not None:
            grouped: dict[tuple[str, str], dict] = {}
            for row in raw_holdings:
                parent_key = parent_for(row["name"], row["account_ref"])
                parent_id = scoped_product_id(user_id, parent_key) if parent_key else None
                product_id = parent_id or scoped_product_id(user_id, f"alipay:fund:direct:{row['code']}")
                display_name = next((name for name, identifier in PARENTS.items() if identifier == parent_key), row["name"])
                category = "组合" if parent_id else asset_class(row["name"])
                upsert_product(conn, product_id=product_id, user_id=user_id, name=display_name, platform="支付宝",
                               category=category, kind="portfolio" if parent_id else "fund",
                               account_ref=account_fingerprint(row["account_ref"]) if parent_id else None,
                               parent_id=parent_id, source_code=None if parent_id else row["code"], visibility="active")
                key = (product_id, report_date)
                total = grouped.setdefault(key, {"value": Decimal("0"), "shares": Decimal("0"), "nav": None, "source_ref": holdings_name})
                total["value"] += row["value"]
                total["shares"] += row["shares"]
                total["nav"] = row["nav"]
            for (product_id, as_of), value in grouped.items():
                snapshot_id = stable_id("snapshot", user_id, product_id, as_of, holdings_name)
                conn.execute(
                    "INSERT OR IGNORE INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,shares,nav,source,source_ref,import_batch_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (snapshot_id, user_id, product_id, as_of, str(value["value"]), str(value["shares"]), str(value["nav"] or ""), "alipay", value["source_ref"], holding_batch),
                )
            raw_total = sum((row["value"] for row in raw_holdings), Decimal("0"))
            grouped_total = sum((value["value"] for value in grouped.values()), Decimal("0"))
            if raw_total != grouped_total:
                raise ValueError(f"持仓对账失败：原始总额 {raw_total}，归属后总额 {grouped_total}")
            conn.execute(
                """UPDATE import_batches SET status='completed',records_parsed=?,records_skipped=0,
                   warnings_json='[]',completed_at=CURRENT_TIMESTAMP WHERE id=?""",
                (len(raw_holdings), holding_batch),
            )

        detail_events = 0
        detail_batch = None
        if details_bytes:
            details_path = Path(directory) / "details.pdf"
            details_path.write_bytes(details_bytes)
            raw_details = parse_details(details_path)
            if not raw_details:
                raise ValueError("明细 PDF 中没有识别到有效记录")
            detail_batch = new_batch(conn, user_id, "alipay-details", details_bytes, details_name or "details.pdf", None)
            if detail_batch is not None:
                for row in raw_details:
                    parent_key = next((identifier for name, identifier in PARENTS.items() if name in row["combo"]), None)
                    parent_id = scoped_product_id(user_id, parent_key) if parent_key else None
                    product_id = parent_id or scoped_product_id(user_id, f"alipay:fund:direct:{row['code']}")
                    display_name = next((name for name, identifier in PARENTS.items() if identifier == parent_key), row["name"])
                    upsert_product(conn, product_id=product_id, user_id=user_id, name=display_name, platform="支付宝",
                                   category="组合" if parent_id else asset_class(row["name"]), kind="portfolio" if parent_id else "fund",
                                   parent_id=parent_id, source_code=None if parent_id else row["code"], visibility="history")
                    event_id = f"alipay:{row['order']}:{product_id}"
                    conn.execute(
                        "INSERT OR IGNORE INTO events(id,user_id,product_id,event_date,event_type,cash_cny,shares,fee_cny,source_ref,import_batch_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (event_id, user_id, product_id, row["date"], row["type"], str(row["amount"]), str(row["shares"]), str(row["fee"]), row["order"], detail_batch),
                    )
                    detail_events += 1
                conn.execute(
                    """UPDATE import_batches SET status='completed',records_parsed=?,records_skipped=0,
                       warnings_json='[]',completed_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (len(raw_details), detail_batch),
                )
    return {"holdings_imported": holding_batch is not None, "details_imported": detail_batch is not None, "events": detail_events, "report_date": report_date}


def import_manual_ndjson(conn: sqlite3.Connection, user_id: str, events_path: Path, snapshots_path: Path, entities_path: Path) -> dict:
    conn.execute("INSERT OR IGNORE INTO users(id,display_name) VALUES(?,?)", (user_id, user_id))
    ensure_parent_products(conn, user_id)
    entities = json.loads(entities_path.read_text())
    event_items = [json.loads(line) for line in events_path.read_text().splitlines() if line.strip()]
    snapshot_items = [json.loads(line) for line in snapshots_path.read_text().splitlines() if line.strip()]
    event_items = [item for item in event_items if item.get("user_id") == user_id]
    snapshot_items = [item for item in snapshot_items if item.get("user_id") == user_id]
    referenced = {item["entity_id"] for item in event_items + snapshot_items}
    for product_id, item in entities.items():
        if product_id not in referenced:
            continue
        upsert_product(conn, product_id=scoped_product_id(user_id, product_id), user_id=user_id, name=item["name"],
                       platform={"cmb": "招商银行", "citic": "中信银行"}.get(item["source"], item["source"]),
                       category={"fixed_income": "固收", "portfolio": "组合"}.get(item.get("asset_class"), "待分类"),
                       kind="manual", visibility="active", classification_source="manual", classification_confidence=1.0)
    count = 0
    for item in event_items:
        event_id = (
            item["event_id"]
            if user_id in LEGACY_USER_IDS
            else stable_id("manual-event", user_id, item["event_id"])
        )
        conn.execute("INSERT OR IGNORE INTO events(id,user_id,product_id,event_date,event_type,cash_cny,shares,fee_cny,source_ref) VALUES(?,?,?,?,?,?,?,?,?)",
                     (event_id, user_id, scoped_product_id(user_id, item["entity_id"]), item["date"], item["event_type"], item["cash_cny"], item.get("shares"), item.get("fee_cny", "0"), item.get("source_ref")))
        count += 1
    for item in snapshot_items:
        snapshot_id = (
            item["snapshot_id"]
            if user_id in LEGACY_USER_IDS
            else stable_id("manual-snapshot", user_id, item["snapshot_id"])
        )
        conn.execute("INSERT OR IGNORE INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,shares,nav,source,source_ref) VALUES(?,?,?,?,?,?,?,?,?)",
                     (snapshot_id, user_id, scoped_product_id(user_id, item["entity_id"]), item["date"], item["market_value_cny"], item.get("shares"), item.get("nav"), item["source"], item.get("source_ref")))
        count += 1
    return {"records": count}
