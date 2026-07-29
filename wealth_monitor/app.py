from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import APP_VERSION, DATA_DIR, DATABASE
from .database import SCHEMA_VERSION, backup_database, connect, transaction
from .importers import (
    PARSER_VERSION,
    import_alipay,
)
from .ledger_entries import ConversationEntry, apply_conversation_entry, parse_conversation
from .market_data import refresh_nav, refresh_policy
from .recommendations import portfolio_review, product_recommendation
from .services import (
    WINDOW_LABELS,
    event_cashflow,
    my_interval_return,
    period,
    preferred_quote_kind,
    product_interval_return,
    product_event_cashflow,
    risk_metrics,
    return_bundle,
    xirr,
)


STATIC = Path(__file__).with_name("static")
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
SAFE_ORIGIN = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$")
app = FastAPI(title="理财收益监控", version=APP_VERSION)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "testserver"],
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
AUTO_REFRESH_ENABLED = os.environ.get("WEALTH_MONITOR_AUTO_REFRESH", "0") == "1"
_refresh_task: asyncio.Task | None = None


def refresh_due_users() -> None:
    for user in rows("SELECT id FROM users ORDER BY id"):
        with transaction(DATABASE) as connection:
            if refresh_policy(connection, user["id"])["due"]:
                refresh_nav(connection, user["id"])


async def periodic_market_refresh() -> None:
    await asyncio.sleep(60)
    while True:
        await asyncio.to_thread(refresh_due_users)
        await asyncio.sleep(6 * 60 * 60)


@app.on_event("startup")
async def start_periodic_refresh() -> None:
    global _refresh_task
    if AUTO_REFRESH_ENABLED:
        _refresh_task = asyncio.create_task(periodic_market_refresh())


@app.on_event("shutdown")
async def stop_periodic_refresh() -> None:
    if _refresh_task:
        _refresh_task.cancel()
        try:
            await _refresh_task
        except asyncio.CancelledError:
            pass


@app.middleware("http")
async def local_security(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and not SAFE_ORIGIN.match(origin):
        return JSONResponse({"detail": "本地账本拒绝来自非本机页面的写入请求"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


class RemarkInput(BaseModel):
    user_id: str
    body: str = Field(min_length=1, max_length=1000)


class RefreshInput(BaseModel):
    user_id: str
    product_ids: list[str] | None = None
    force: bool = False


class ConversationInput(BaseModel):
    user_id: str
    message: str = Field(min_length=2, max_length=2000)
    apply: bool = False
    entry: ConversationEntry | None = None


class UserInput(BaseModel):
    id: str
    display_name: str = Field(min_length=1, max_length=80)


def valid_user_id(user_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", user_id):
        raise HTTPException(422, "user_id 格式无效")
    return user_id


def require_user(user_id: str) -> str:
    user_id = valid_user_id(user_id)
    if not rows("SELECT 1 FROM users WHERE id=?", (user_id,)):
        raise HTTPException(404, "用户不存在，请先选择或创建用户")
    return user_id


def validate_pdf(payload: bytes, name: str) -> None:
    if not payload:
        raise HTTPException(422, f"{name} 为空")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"{name} 必须小于 30MB")
    if not payload.startswith(b"%PDF"):
        raise HTTPException(422, f"{name} 不是有效 PDF")


def rows(query: str, params: tuple = ()) -> list[dict]:
    connection = connect(DATABASE)
    try:
        return [dict(row) for row in connection.execute(query, params)]
    finally:
        connection.close()


def latest_report_date(user_id: str) -> str | None:
    result = rows("SELECT MAX(as_of_date) AS date FROM snapshots WHERE user_id=?", (user_id,))
    return result[0]["date"] if result and result[0]["date"] else None


def product_rows(user_id: str, as_of: str | None = None) -> tuple[str | None, list[dict]]:
    cutoff = as_of or latest_report_date(user_id)
    if not cutoff:
        return None, []
    return cutoff, rows(
        """WITH ranked AS (
             SELECT *, ROW_NUMBER() OVER (
               PARTITION BY product_id ORDER BY as_of_date DESC, created_at DESC, id DESC
             ) AS rank
             FROM snapshots WHERE user_id=? AND as_of_date<=?
           )
           SELECT p.id,p.name,p.platform,p.asset_class,p.product_kind,p.visibility,p.source_code,p.parent_id,
                  p.classification_source,p.classification_confidence,
                  COALESCE(s.market_value_cny, '0') AS market_value_cny,s.as_of_date,s.import_batch_id,
                  rs.status AS refresh_status,rs.last_attempt_at AS refresh_last_attempt_at,
                  rs.last_success_at AS refresh_last_success_at,rs.last_quote_date AS refresh_last_quote_date,
                  rs.source AS refresh_source,rs.quotes_count AS refresh_quotes_count,rs.last_error AS refresh_last_error,
                  (SELECT event_date FROM events e WHERE e.product_id=p.id AND e.user_id=p.user_id
                   ORDER BY event_date DESC, created_at DESC LIMIT 1) AS last_event_date,
                  (SELECT event_type FROM events e WHERE e.product_id=p.id AND e.user_id=p.user_id
                   ORDER BY event_date DESC, created_at DESC LIMIT 1) AS last_event_type,
                  (SELECT cash_cny FROM events e WHERE e.product_id=p.id AND e.user_id=p.user_id
                   ORDER BY event_date DESC, created_at DESC LIMIT 1) AS last_event_cash_cny
           FROM products p
           LEFT JOIN ranked s ON s.product_id=p.id AND s.rank=1
           LEFT JOIN product_refresh_status rs ON rs.product_id=p.id
           WHERE p.user_id=? AND (
             p.visibility='closed' OR (p.visibility='active' AND s.as_of_date>=date(?, '-7 days'))
           )
           ORDER BY CAST(COALESCE(s.market_value_cny, '0') AS REAL) DESC, p.name""",
        (user_id, cutoff, user_id, cutoff),
    )


def enrich_products(products: list[dict], window: str, as_of: str | None, start: str | None, end: str | None,
                    snapshot_start: str | None = None, snapshot_end: str | None = None) -> list[dict]:
    connection = connect(DATABASE)
    try:
        for product in products:
            product["returns"] = return_bundle(connection, product["id"], window, as_of, start, end)
            product["market_windows"] = {
                key: (
                    product["returns"]["product_interval"]
                    if key == window and not start and not end
                    else product_interval_return(connection, product["id"], key, as_of)
                )
                for key in ("1m", "3m", "6m", "1y")
            }
            product["risk_windows"] = {
                "6m": (
                    product["returns"]["risk"]
                    if window == "6m" and not start and not end
                    else risk_metrics(connection, product["id"], "6m", as_of)
                )
            }
            product["my_snapshot_return"] = (
                my_interval_return(connection, product["id"], "custom", snapshot_end, snapshot_start, snapshot_end)
                if snapshot_start and snapshot_end else None
            )
            product["public_data"] = {
                "status": (
                    product.pop("refresh_status") or "never"
                    if product["product_kind"] == "fund" and product["source_code"]
                    else "not_supported"
                ),
                "last_attempt_at": product.pop("refresh_last_attempt_at"),
                "last_success_at": product.pop("refresh_last_success_at"),
                "last_quote_date": product.pop("refresh_last_quote_date"),
                "source": product.pop("refresh_source"),
                "quotes_count": product.pop("refresh_quotes_count") or 0,
                "last_error": product.pop("refresh_last_error"),
            }
        return products
    finally:
        connection.close()


def aggregate(products: list[dict], key: str) -> list[dict]:
    values: dict[str, dict] = {}
    for product in products:
        label = product[key]
        item = values.setdefault(label, {"name": label, "market_value_cny": 0.0, "product_count": 0})
        item["market_value_cny"] += float(product["market_value_cny"])
        item["product_count"] += 1
    return sorted(values.values(), key=lambda item: item["market_value_cny"], reverse=True)


def snapshot_ranges(user_id: str) -> list[dict]:
    dates = [
        date.fromisoformat(row["as_of_date"])
        for row in rows("SELECT DISTINCT as_of_date FROM snapshots WHERE user_id=? ORDER BY as_of_date", (user_id,))
    ]
    groups: list[list[date]] = []
    for snapshot_day in dates:
        if not groups or (snapshot_day - groups[-1][-1]).days > 7:
            groups.append([snapshot_day])
        else:
            groups[-1].append(snapshot_day)
    anchors = [group[len(group) // 2] for group in groups]
    return [
        {"start": anchors[index].isoformat(), "end": anchors[index + 1].isoformat(),
         "label": f"{anchors[index].isoformat()} → {anchors[index + 1].isoformat()}（实际快照）"}
        for index in range(len(anchors) - 1)
    ]


def lifetime_summary(products: list[dict]) -> dict:
    items = [item for item in products if item["returns"]["lifetime_xirr"].get("available")]
    contributions = sum(item["returns"]["lifetime_xirr"]["contributions_cny"] for item in items)
    profit = sum(item["returns"]["lifetime_xirr"]["cumulative_profit_cny"] for item in items)
    covered_value = sum(float(item["market_value_cny"]) for item in items)
    total_value = sum(float(item["market_value_cny"]) for item in products)
    cashflows: list[tuple[date, float]] = []
    connection = connect(DATABASE)
    try:
        for item in items:
            lifetime = item["returns"]["lifetime_xirr"]
            events = connection.execute(
                "SELECT event_date,event_type,cash_cny,shares FROM events WHERE product_id=? AND event_date<=?",
                (item["id"], lifetime["actual_end"]),
            )
            cashflows.extend(
                (date.fromisoformat(event["event_date"]), -product_event_cashflow(dict(event))) for event in events
            )
            cashflows.append((date.fromisoformat(lifetime["actual_end"]), lifetime["current_value_cny"]))
    finally:
        connection.close()
    annualized_rate = xirr(cashflows) if cashflows else None
    return {
        "available": bool(items),
        "annualized_available": annualized_rate is not None,
        "product_count": len(items),
        "covered_market_value_cny": round(covered_value, 2),
        "coverage_ratio": covered_value / total_value if total_value else 0,
        "cumulative_profit_cny": round(profit, 2),
        "cumulative_rate": profit / contributions if contributions else None,
        "annualized_rate": annualized_rate,
    }


def snapshot_summary(products: list[dict]) -> dict:
    items = [
        item["my_snapshot_return"] for item in products
        if (item.get("my_snapshot_return") or {}).get("available")
    ]
    capital = sum(item["adjusted_capital_cny"] for item in items)
    profit = sum(item["end_value"] - item["start_value"] - item["recorded_cashflow_cny"] for item in items)
    return {"available": bool(items), "product_count": len(items), "profit_cny": round(profit, 2),
            "rate": profit / capital if capital else None}


@app.get("/api/health")
def health():
    connection = connect(DATABASE)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        connection.close()
    return {"status": "ok" if integrity == "ok" else "degraded", "version": APP_VERSION,
            "schema_version": SCHEMA_VERSION, "storage": "local-sqlite", "network_on_page_load": False}


USER_AVATARS = ("🐼", "🦊", "🐯", "🐨", "🐳", "🦁", "🐙", "🦉")
USER_COLORS = ("#e8f0ff", "#fff0df", "#e8f7ef", "#f1eaff", "#ffeaea", "#e9f7fb")


def user_avatar(user_id: str) -> tuple[str, str]:
    digest = hashlib.sha256(user_id.encode()).digest()
    return USER_AVATARS[digest[0] % len(USER_AVATARS)], USER_COLORS[digest[1] % len(USER_COLORS)]


@app.get("/api/users")
def users():
    items = rows(
        """SELECT u.id,u.display_name,
                  (SELECT COUNT(*) FROM products p WHERE p.user_id=u.id) AS product_count,
                  (SELECT MAX(as_of_date) FROM snapshots s WHERE s.user_id=u.id) AS latest_report_date
           FROM users u ORDER BY u.display_name,u.id"""
    )
    for item in items:
        item["avatar"], item["avatar_color"] = user_avatar(item["id"])
    return {"users": items}


@app.get("/api/refresh-policy")
def market_refresh_policy(user_id: str):
    user_id = require_user(user_id)
    connection = connect(DATABASE)
    try:
        policy = refresh_policy(connection, user_id)
        if not AUTO_REFRESH_ENABLED:
            policy |= {"enabled": False, "due": False}
        return policy
    finally:
        connection.close()


@app.post("/api/users", status_code=201)
def create_user(payload: UserInput):
    user_id = valid_user_id(payload.id)
    display_name = payload.display_name.strip()
    if not display_name:
        raise HTTPException(422, "用户名称不能为空")
    with transaction(DATABASE) as connection:
        if connection.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(409, "用户 ID 已存在")
        connection.execute("INSERT INTO users(id,display_name) VALUES(?,?)", (user_id, display_name))
    return {"id": user_id, "display_name": display_name}


@app.get("/api/products")
def products(user_id: str, as_of: str | None = None, window: str = "1y",
             start: str | None = None, end: str | None = None,
             snapshot_start: str | None = None, snapshot_end: str | None = None):
    user_id = require_user(user_id)
    try:
        period(window, as_of, start, end)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    cutoff, items = product_rows(user_id, as_of)
    enriched = enrich_products(items, window, as_of or cutoff, start, end, snapshot_start, snapshot_end)
    total_value = sum(float(item["market_value_cny"]) for item in enriched)
    for item in enriched:
        item["recommendation"] = product_recommendation(item, total_value)
    return {"user_id": user_id, "as_of_date": cutoff, "window": window, "window_label": WINDOW_LABELS.get(window),
            "products": enriched}


@app.get("/api/dashboard")
def dashboard(user_id: str, as_of: str | None = None, window: str = "1y",
              start: str | None = None, end: str | None = None,
              snapshot_start: str | None = None, snapshot_end: str | None = None):
    user_id = require_user(user_id)
    ranges = snapshot_ranges(user_id)
    snapshot_start = snapshot_start or (ranges[-1]["start"] if ranges else None)
    snapshot_end = snapshot_end or (ranges[-1]["end"] if ranges else None)
    payload = products(user_id, as_of, window, start, end, snapshot_start, snapshot_end)
    items = payload["products"]
    dates = [item["as_of_date"] for item in items if item["as_of_date"]]
    lifetime = lifetime_summary(items)
    snapshot = snapshot_summary(items)
    asset_rows = aggregate(items, "asset_class")
    for row in asset_rows:
        summary = lifetime_summary([item for item in items if item["asset_class"] == row["name"]])
        row["annualized_rate"] = summary["annualized_rate"]
        row["return_coverage_ratio"] = summary["coverage_ratio"]
    return payload | {
        "report_as_of": payload["as_of_date"],
        "coverage_start": min(dates, default=None),
        "coverage_end": max(dates, default=None),
        "current_value_cny": round(sum(float(item["market_value_cny"]) for item in items), 2),
        "product_count": len(items),
        "by_platform": aggregate(items, "platform"),
        "by_asset_class": asset_rows,
        "portfolio_review": portfolio_review(items, lifetime, snapshot),
        "snapshot_ranges": ranges,
        "selected_snapshot_range": {"start": snapshot_start, "end": snapshot_end}
        if snapshot_start and snapshot_end else None,
        "lifetime_summary": lifetime,
        "snapshot_summary": snapshot,
    }


@app.get("/api/returns")
def returns(user_id: str, window: str = "1y", as_of: str | None = None,
            start: str | None = None, end: str | None = None,
            snapshot_start: str | None = None, snapshot_end: str | None = None):
    return products(user_id, as_of, window, start, end, snapshot_start, snapshot_end)


@app.get("/api/products/{product_id}/returns")
def product_returns(product_id: str, user_id: str, window: str = "1y",
                    as_of: str | None = None, start: str | None = None, end: str | None = None,
                    snapshot_start: str | None = None, snapshot_end: str | None = None):
    user_id = require_user(user_id)
    connection = connect(DATABASE)
    try:
        if not connection.execute(
            "SELECT 1 FROM products WHERE id=? AND user_id=?", (product_id, user_id)
        ).fetchone():
            raise HTTPException(404, "产品不存在")
        result = return_bundle(connection, product_id, window, as_of or latest_report_date(user_id), start, end)
        result["my_snapshot_return"] = (
            my_interval_return(connection, product_id, "custom", snapshot_end, snapshot_start, snapshot_end)
            if snapshot_start and snapshot_end else None
        )
        return result
    finally:
        connection.close()


@app.get("/api/products/{product_id}/timeline")
def timeline(product_id: str, user_id: str):
    user_id = require_user(user_id)
    connection = connect(DATABASE)
    try:
        product = connection.execute(
            "SELECT * FROM products WHERE id=? AND user_id=?", (product_id, user_id)
        ).fetchone()
        if not product:
            raise HTTPException(404, "产品不存在")
        quote_kind = preferred_quote_kind(connection, product_id)
        nav_quotes = [
            dict(row) for row in connection.execute(
                """WITH ranked AS (
                     SELECT *,ROW_NUMBER() OVER (PARTITION BY nav_date ORDER BY revision DESC) AS rank
                     FROM nav_quotes WHERE product_id=? AND quote_kind=?
                   ) SELECT nav_date,nav,source,quote_kind,published_at,fetched_at,confirmed
                     FROM ranked WHERE rank=1 ORDER BY nav_date""",
                (product_id, quote_kind),
            )
        ]
        refresh_status = connection.execute(
            "SELECT * FROM product_refresh_status WHERE product_id=?", (product_id,)
        ).fetchone()
        return {
            "product": dict(product),
            "snapshots": [dict(row) for row in connection.execute(
                """SELECT as_of_date,market_value_cny,shares,nav,source FROM snapshots
                   WHERE product_id=? AND user_id=? ORDER BY as_of_date""", (product_id, user_id)
            )],
            "events": [dict(row) for row in connection.execute(
                """SELECT event_date,event_type,cash_cny,shares,fee_cny,source_ref FROM events
                   WHERE product_id=? AND user_id=? ORDER BY event_date""", (product_id, user_id)
            )],
            "nav_quotes": nav_quotes,
            "quote_kind": quote_kind,
            "refresh_status": dict(refresh_status) if refresh_status else None,
            "remarks": [dict(row) for row in connection.execute(
                "SELECT id,body,created_at FROM remarks WHERE product_id=? AND user_id=? ORDER BY created_at DESC",
                (product_id, user_id),
            )],
        }
    finally:
        connection.close()


@app.get("/api/products/{product_id}")
def product(product_id: str, user_id: str):
    return timeline(product_id, user_id)


@app.get("/api/data-status")
def data_status(user_id: str):
    user_id = require_user(user_id)
    connection = connect(DATABASE)
    try:
        imports = [dict(row) for row in connection.execute(
            """SELECT id,kind,report_date,source_name,parser_version,status,records_parsed,records_skipped,
                      warnings_json,error_text,imported_at,completed_at
               FROM import_batches WHERE user_id=? ORDER BY imported_at DESC LIMIT 20""", (user_id,)
        )]
        jobs = [dict(row) for row in connection.execute(
            """SELECT id,requested_at,completed_at,status,total_products,success_count,failure_count,skipped_count,error_text
               FROM refresh_jobs WHERE user_id=? ORDER BY requested_at DESC LIMIT 10""", (user_id,)
        )]
        funds = [dict(row) for row in connection.execute(
            """SELECT p.id,p.name,p.source_code,s.status,s.last_attempt_at,s.last_success_at,s.last_quote_date,
                      s.source,s.quotes_count,s.last_error
               FROM products p LEFT JOIN product_refresh_status s ON s.product_id=p.id
               WHERE p.user_id=? AND p.visibility='active' AND p.product_kind='fund' AND p.source_code IS NOT NULL
                 AND EXISTS (
                   SELECT 1 FROM snapshots h WHERE h.product_id=p.id
                   AND h.as_of_date>=date((SELECT MAX(as_of_date) FROM snapshots WHERE user_id=?),'-7 days')
                 )
               ORDER BY COALESCE(s.status,'never'),p.name""", (user_id, user_id)
        )]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        version = connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
        policy = refresh_policy(connection, user_id)
        if not AUTO_REFRESH_ENABLED:
            policy |= {"enabled": False, "due": False}
        return {"schema_version": int(version), "integrity": integrity, "database_bytes": DATABASE.stat().st_size,
                "imports": imports, "refresh_jobs": jobs, "funds": funds, "refresh_policy": policy}
    finally:
        connection.close()


@app.post("/api/products/{product_id}/remarks")
def add_remark(product_id: str, payload: RemarkInput):
    user_id = require_user(payload.user_id)
    with transaction(DATABASE) as connection:
        if not connection.execute(
            "SELECT 1 FROM products WHERE id=? AND user_id=?", (product_id, user_id)
        ).fetchone():
            raise HTTPException(404, "产品不存在")
        cursor = connection.execute(
            "INSERT INTO remarks(user_id,product_id,body) VALUES(?,?,?)",
            (user_id, product_id, payload.body.strip()),
        )
        return {"id": cursor.lastrowid, "status": "saved"}


def record_failed_import(user_id: str, payload: bytes, source_name: str, error: str) -> None:
    digest = hashlib.sha256(payload).hexdigest()
    with transaction(DATABASE) as connection:
        connection.execute(
            """INSERT INTO import_batches(user_id,kind,content_hash,source_name,parser_version,status,error_text,completed_at)
               VALUES(?,?,?,?,?,'failed',?,CURRENT_TIMESTAMP)
               ON CONFLICT(user_id,kind,content_hash) DO UPDATE SET status='failed',
               error_text=excluded.error_text,completed_at=CURRENT_TIMESTAMP""",
            (user_id, "alipay-upload", digest, source_name, PARSER_VERSION, error[:500]),
        )


@app.post("/api/imports/alipay")
async def upload_alipay(user_id: str = Form(...), holdings: UploadFile = File(...),
                        details: UploadFile | None = File(None)):
    user_id = require_user(user_id)
    holdings_bytes = await holdings.read(MAX_UPLOAD_BYTES + 1)
    details_bytes = await details.read(MAX_UPLOAD_BYTES + 1) if details else None
    validate_pdf(holdings_bytes, holdings.filename or "持仓文件")
    if details_bytes is not None:
        validate_pdf(details_bytes, details.filename or "明细文件")
    try:
        with transaction(DATABASE) as connection:
            return import_alipay(
                connection, user_id, holdings_bytes, holdings.filename or "holdings.pdf",
                details_bytes, details.filename if details else None,
            )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        record_failed_import(user_id, holdings_bytes + (details_bytes or b""), holdings.filename or "holdings.pdf", error)
        raise HTTPException(422, f"导入失败：{exc}") from exc


@app.post("/api/backup")
def backup(user_id: str):
    require_user(user_id)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = backup_database(DATABASE, DATA_DIR / "backups" / f"wealth-monitor-{stamp}.sqlite")
    return {"status": "created", "filename": destination.name}



@app.post("/api/conversations")
def conversation(payload: ConversationInput):
    user_id = require_user(payload.user_id)
    with transaction(DATABASE) as connection:
        parsed = parse_conversation(connection, user_id, payload.message)
        if not payload.apply:
            return {"parsed": parsed, "applied": False}
        if not payload.entry:
            raise HTTPException(422, "请先核对结构化字段再写入")
        return apply_conversation_entry(connection, user_id, payload.message, payload.entry) | {
            "parsed": parsed, "applied": True
        }


@app.post("/api/refresh")
def refresh(payload: RefreshInput):
    user_id = require_user(payload.user_id)
    with transaction(DATABASE) as connection:
        return refresh_nav(connection, user_id, payload.product_ids, payload.force)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


def run():
    parser = argparse.ArgumentParser(description="本地优先的多渠道理财收益监控")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--version", action="version", version=APP_VERSION)
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost"}:
        parser.error("本地账本只允许监听 127.0.0.1 或 localhost")
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    run()
