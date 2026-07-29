from __future__ import annotations

import argparse
from datetime import date, timedelta
from math import sin
from pathlib import Path

from wealth_monitor.database import connect
from wealth_monitor.importers import scoped_product_id, stable_id, upsert_product


def add_event(conn, user_id: str, product_id: str, day: str, kind: str, amount: str,
              fee: str = "0") -> None:
    conn.execute(
        """INSERT INTO events(
             id,user_id,product_id,event_date,event_type,cash_cny,fee_cny,source_ref
           ) VALUES(?,?,?,?,?,?,?,?)""",
        (
            stable_id("demo-event", product_id, day, kind, amount),
            user_id,
            product_id,
            day,
            kind,
            amount,
            fee,
            "synthetic-demo",
        ),
    )


def add_snapshot(conn, user_id: str, product_id: str, day: str, value: str) -> None:
    conn.execute(
        """INSERT INTO snapshots(
             id,user_id,product_id,as_of_date,market_value_cny,source,source_ref
           ) VALUES(?,?,?,?,?,?,?)""",
        (
            stable_id("demo-snapshot", product_id, day),
            user_id,
            product_id,
            day,
            value,
            "synthetic-demo",
            "synthetic-demo",
        ),
    )


def create_demo(path: Path) -> None:
    if path.exists():
        raise FileExistsError(f"{path} 已存在；为避免覆盖，请选择新路径")
    conn = connect(path)
    try:
        user_id = "demo"
        conn.execute("INSERT INTO users(id,display_name) VALUES(?,?)", (user_id, "演示用户"))

        fund_id = scoped_product_id(user_id, "demo:fund")
        deposit_id = scoped_product_id(user_id, "demo:deposit")
        bank_id = scoped_product_id(user_id, "demo:bank")

        upsert_product(
            conn,
            product_id=fund_id,
            user_id=user_id,
            name="虚构宽基指数基金",
            platform="支付宝",
            category="权益",
            kind="fund",
            visibility="active",
            classification_source="synthetic-demo",
            classification_confidence=1,
        )
        upsert_product(
            conn,
            product_id=deposit_id,
            user_id=user_id,
            name="虚构六个月稳健理财",
            platform="招商银行",
            category="固收",
            kind="manual",
            visibility="active",
            classification_source="synthetic-demo",
            classification_confidence=1,
        )
        upsert_product(
            conn,
            product_id=bank_id,
            user_id=user_id,
            name="虚构日开固收产品",
            platform="中信银行",
            category="固收",
            kind="manual",
            visibility="active",
            classification_source="synthetic-demo",
            classification_confidence=1,
        )

        add_event(conn, user_id, fund_id, "2025-01-01", "buy", "100000", "100")
        add_event(conn, user_id, fund_id, "2025-04-01", "buy", "20000", "20")
        add_event(conn, user_id, fund_id, "2025-09-01", "现金分红", "1800")
        add_event(conn, user_id, fund_id, "2025-11-01", "sell", "15000", "15")
        add_snapshot(conn, user_id, fund_id, "2025-01-01", "99900")
        add_snapshot(conn, user_id, fund_id, "2025-07-01", "124500")
        add_snapshot(conn, user_id, fund_id, "2026-01-01", "118300")

        nav_day = date(2025, 1, 1)
        while nav_day <= date(2026, 1, 1):
            elapsed = (nav_day - date(2025, 1, 1)).days
            nav = 1 + elapsed * 0.00016 + sin(elapsed / 22) * 0.015
            conn.execute(
                """INSERT INTO nav_quotes(
                     product_id,nav_date,nav,source,quote_kind,confirmed,raw_ref
                   ) VALUES(?,?,?,?,?,?,?)""",
                (
                    fund_id,
                    nav_day.isoformat(),
                    f"{nav:.6f}",
                    "synthetic-demo",
                    "cumulative",
                    1,
                    "synthetic-demo",
                ),
            )
            nav_day += timedelta(days=1)

        add_event(conn, user_id, deposit_id, "2025-04-01", "buy", "80000")
        add_snapshot(conn, user_id, deposit_id, "2025-07-01", "80600")
        add_snapshot(conn, user_id, deposit_id, "2026-01-01", "82400")

        add_event(conn, user_id, bank_id, "2024-10-01", "buy", "50000")
        add_event(conn, user_id, bank_id, "2025-08-01", "sell", "10000")
        add_snapshot(conn, user_id, bank_id, "2025-01-01", "50700")
        add_snapshot(conn, user_id, bank_id, "2025-07-01", "51500")
        add_snapshot(conn, user_id, bank_id, "2026-01-01", "42500")
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="创建完全虚构的 Wealth Monitor 演示账本")
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    create_demo(args.database.expanduser())
    print(f"演示账本已创建：{args.database.expanduser()}")


if __name__ == "__main__":
    main()
