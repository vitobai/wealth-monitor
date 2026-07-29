from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.request import Request, urlopen


SOURCE_NAME = "东方财富公开基金数据"
AUTO_REFRESH_HOUR = 20


def nav_history_url(code: str, end: str) -> str:
    return f"https://fund.eastmoney.com/pingzhongdata/{code}.js?v={end.replace('-', '')}"


def fetch_public_nav(code: str, start: str, end: str) -> list[dict]:
    url = nav_history_url(code, end)
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://fund.eastmoney.com/",
    })
    with urlopen(request, timeout=12) as response:  # nosec B310: fixed public endpoint
        payload = response.read().decode("utf-8", errors="replace")
    unit_match = re.search(r"var\s+Data_netWorthTrend\s*=\s*(\[.*?\]);", payload, re.S)
    cumulative_match = re.search(r"var\s+Data_ACWorthTrend\s*=\s*(\[.*?\]);", payload, re.S)
    if not unit_match and not cumulative_match:
        raise ValueError(f"公开净值源未返回 {code} 的历史净值序列")
    start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    series: list[tuple[str, object]] = []
    if unit_match:
        series.append(("unit", ((item["x"], item["y"]) for item in json.loads(unit_match.group(1)))))
    if cumulative_match:
        series.append(("cumulative", json.loads(cumulative_match.group(1))))
    result = []
    for quote_kind, records in series:
        for timestamp, nav in records:
            nav_day = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).date()
            if start_day <= nav_day <= end_day and nav is not None:
                result.append({
                    "nav_date": nav_day.isoformat(),
                    "nav": str(nav),
                    "quote_kind": quote_kind,
                    "published_at": None,
                    "raw_ref": url,
                })
    return result


def refresh_policy(conn: sqlite3.Connection, user_id: str, now: datetime | None = None) -> dict:
    now = now or datetime.now().astimezone()
    latest_job = conn.execute(
        """SELECT requested_at,status,success_count,failure_count
           FROM refresh_jobs WHERE user_id=? ORDER BY requested_at DESC LIMIT 1""",
        (user_id,),
    ).fetchone()
    attempted_today = bool(latest_job and latest_job["requested_at"][:10] == now.date().isoformat())
    active_funds = conn.execute(
        """SELECT COUNT(*) FROM products
           WHERE user_id=? AND visibility='active' AND product_kind='fund' AND source_code IS NOT NULL""",
        (user_id,),
    ).fetchone()[0]
    due = active_funds > 0 and now.hour >= AUTO_REFRESH_HOUR and not attempted_today
    return {
        "enabled": True,
        "mode": "service_background",
        "local_time_after": f"{AUTO_REFRESH_HOUR:02d}:00",
        "page_load_network": False,
        "active_public_funds": active_funds,
        "attempted_today": attempted_today,
        "due": due,
        "latest_job": dict(latest_job) if latest_job else None,
    }


def refresh_nav(
    conn: sqlite3.Connection,
    user_id: str,
    product_ids: list[str] | None = None,
    force: bool = False,
) -> dict:
    if product_ids:
        query = (
            "SELECT * FROM products WHERE user_id=? AND product_kind='fund' AND source_code IS NOT NULL "
            "AND id IN (%s)" % ",".join("?" * len(product_ids))
        )
        parameters = (user_id, *product_ids)
    else:
        query = """SELECT p.* FROM products p
                   WHERE p.user_id=? AND p.visibility='active' AND p.product_kind='fund'
                     AND p.source_code IS NOT NULL
                     AND EXISTS (
                       SELECT 1 FROM snapshots s WHERE s.product_id=p.id
                       AND s.as_of_date>=date((SELECT MAX(as_of_date) FROM snapshots WHERE user_id=?),'-7 days')
                     )"""
        parameters = (user_id, user_id)
    candidates = [dict(row) for row in conn.execute(query, parameters)]
    job_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO refresh_jobs(id,user_id,status,requested_products,total_products)
           VALUES(?,?,?,?,?)""",
        (job_id, user_id, "running", json.dumps([p["id"] for p in candidates]), len(candidates)),
    )
    end_day = date.today()
    results = []
    success_count = failure_count = skipped_count = 0
    for product in candidates:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO product_refresh_status(product_id,status,last_attempt_at)
               VALUES(?,?,?) ON CONFLICT(product_id) DO UPDATE SET status=excluded.status,
               last_attempt_at=excluded.last_attempt_at,last_error=NULL""",
            (product["id"], "running", now),
        )
        try:
            state = conn.execute(
                "SELECT * FROM product_refresh_status WHERE product_id=?", (product["id"],)
            ).fetchone()
            if state and state["last_success_at"] and state["last_success_at"][:10] == date.today().isoformat() and not force:
                skipped_count += 1
                conn.execute(
                    "UPDATE product_refresh_status SET status='fresh' WHERE product_id=?", (product["id"],)
                )
                results.append({
                    "product_id": product["id"],
                    "product_name": product["name"],
                    "source_code": product["source_code"],
                    "status": "fresh",
                    "last_success_at": state["last_success_at"],
                    "last_quote_date": state["last_quote_date"],
                })
                continue
            oldest = conn.execute(
                "SELECT MIN(nav_date) FROM nav_quotes WHERE product_id=? AND quote_kind='cumulative'",
                (product["id"],),
            ).fetchone()[0]
            start_day = date.fromisoformat(oldest) - timedelta(days=35) if oldest else end_day - timedelta(days=400)
            quotes = fetch_public_nav(product["source_code"], start_day.isoformat(), end_day.isoformat())
            if not quotes:
                raise ValueError("公开数据源返回空序列")
            inserted = revised = 0
            for quote in quotes:
                source = f"eastmoney-{quote['quote_kind']}-nav"
                previous = conn.execute(
                    """SELECT nav,revision FROM nav_quotes WHERE product_id=? AND nav_date=? AND source=?
                       ORDER BY revision DESC LIMIT 1""",
                    (product["id"], quote["nav_date"], source),
                ).fetchone()
                if previous and previous["nav"] == quote["nav"]:
                    continue
                revision = previous["revision"] + 1 if previous else 1
                conn.execute(
                    """INSERT INTO nav_quotes(product_id,nav_date,nav,source,quote_kind,published_at,
                                              fetched_at,confirmed,revision,raw_ref)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        product["id"], quote["nav_date"], quote["nav"], source, quote["quote_kind"],
                        quote["published_at"], now, 0, revision, quote["raw_ref"],
                    ),
                )
                inserted += 1
                revised += int(previous is not None)
            last_quote_date = max(quote["nav_date"] for quote in quotes)
            quote_count = conn.execute(
                "SELECT COUNT(*) FROM nav_quotes WHERE product_id=? AND quote_kind='cumulative'",
                (product["id"],),
            ).fetchone()[0]
            conn.execute(
                """UPDATE product_refresh_status SET status='success',last_success_at=?,last_quote_date=?,
                   source=?,quotes_count=?,last_error=NULL WHERE product_id=?""",
                (now, last_quote_date, SOURCE_NAME, quote_count, product["id"]),
            )
            success_count += 1
            results.append({
                "product_id": product["id"],
                "product_name": product["name"],
                "source_code": product["source_code"],
                "status": "success",
                "quotes_added": inserted,
                "revisions": revised,
                "last_success_at": now,
                "last_quote_date": last_quote_date,
            })
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
            failure_count += 1
            conn.execute(
                "UPDATE product_refresh_status SET status='failed',last_error=? WHERE product_id=?",
                (error, product["id"]),
            )
            results.append({
                "product_id": product["id"],
                "product_name": product["name"],
                "source_code": product["source_code"],
                "status": "failed",
                "error": error,
            })
    job_status = "completed_with_errors" if failure_count else "completed"
    conn.execute(
        """UPDATE refresh_jobs SET status=?,completed_at=CURRENT_TIMESTAMP,result_json=?,
           success_count=?,failure_count=?,skipped_count=?,error_text=? WHERE id=?""",
        (
            job_status, json.dumps(results, ensure_ascii=False), success_count, failure_count, skipped_count,
            f"{failure_count} 个产品获取失败" if failure_count else None, job_id,
        ),
    )
    return {
        "job_id": job_id,
        "status": job_status,
        "success_count": success_count,
        "failure_count": failure_count,
        "skipped_count": skipped_count,
        "results": results,
    }
