from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .importers import asset_class, scoped_product_id, stable_id, upsert_product


class ConversationEntry(BaseModel):
    product_id: str | None = None
    product_name: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=40)
    asset_class: str = Field(min_length=1, max_length=20)
    source_code: str | None = Field(default=None, max_length=20)
    event_date: date
    kind: Literal["buy", "sell", "dividend", "fee", "snapshot", "remark"]
    amount_cny: Decimal | None = Field(default=None, ge=0)
    shares: Decimal | None = Field(default=None, ge=0)
    fee_cny: Decimal = Field(default=Decimal("0"), ge=0)
    post_market_value_cny: Decimal | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=1000)


def parse_conversation(conn, user_id: str, message: str) -> dict:
    products = [dict(row) for row in conn.execute(
        """SELECT p.id,p.name,p.platform,p.asset_class,p.source_code,p.visibility,
                  COALESCE((
                    SELECT s.market_value_cny FROM snapshots s
                    WHERE s.product_id=p.id AND s.user_id=p.user_id
                    ORDER BY s.as_of_date DESC,s.created_at DESC,s.id DESC LIMIT 1
                  ), '0') AS market_value_cny,
                  (
                    SELECT s.as_of_date FROM snapshots s
                    WHERE s.product_id=p.id AND s.user_id=p.user_id
                    ORDER BY s.as_of_date DESC,s.created_at DESC,s.id DESC LIMIT 1
                  ) AS as_of_date
           FROM products p WHERE p.user_id=?""",
        (user_id,),
    )]
    code_match = re.search(
        r"(?<![A-Za-z0-9])(\d{6}|[A-Za-z]\d{5,7}|\d[A-Za-z]\d{4,6})(?![A-Za-z0-9])",
        message,
        re.I,
    )
    source_code = code_match.group(1).upper() if code_match else None
    product = next(
        (item for item in sorted(products, key=lambda item: len(item["name"]), reverse=True)
         if item["name"] in message or (source_code and item["source_code"] == source_code)),
        None,
    )
    if not product:
        candidate = re.split(r"[，,:：]", message, maxsplit=1)[0].strip()
        candidate = re.sub(r"^(我|新增|记录|补充)(今天)?", "", candidate).strip()
        if source_code:
            candidate = re.sub(re.escape(source_code) + r"\s*$", "", candidate, flags=re.I).strip()
        if 2 <= len(candidate) <= 80 and not re.search(r"(买入|购入|卖出|赎回|市值|余额|持仓)", candidate):
            platform = (
                "支付宝" if "支付宝" in message else
                "招商银行" if "招行" in message or "招商" in message else
                "中信银行" if "中信" in message else "手工补录"
            )
            product = {
                "id": None,
                "name": candidate,
                "platform": platform,
                "asset_class": "固收" if re.search(r"封闭式?理财|纯债|债券", message) else asset_class(candidate),
                "source_code": source_code,
            }
    date_match = re.search(r"(20\d{2}|\d{2})[.年/-](\d{1,2})[.月/-](\d{1,2})", message)
    event_date = date.today().isoformat()
    if date_match:
        year = int(date_match.group(1))
        year += 2000 if year < 100 else 0
        event_date = date(year, int(date_match.group(2)), int(date_match.group(3))).isoformat()
    amount_match = re.search(
        r"(?:市值|余额|持仓|买入|购入|申购|卖出|赎回|转入|转出|分红|手续费|费用)"
        r"[^\d]{0,8}(\d+(?:\.\d+)?)\s*(万|元|w)?",
        message,
        re.I,
    )
    amount = None
    if amount_match:
        amount = float(amount_match.group(1)) * (
            10000 if (amount_match.group(2) or "").lower() in ("万", "w") else 1
        )
    shares_match = re.search(r"(\d+(?:\.\d+)?)\s*份", message)
    fee_match = re.search(r"(?:手续费|费用)[^\d]{0,5}(\d+(?:\.\d+)?)", message)
    market_match = re.search(
        r"(?:当前市值|交易后市值|剩余市值|余额|当前持仓)[^\d]{0,8}"
        r"(\d+(?:\.\d+)?)\s*(万|元|w)?",
        message,
        re.I,
    )
    if re.search(r"分红", message):
        kind = "dividend"
    elif re.search(r"手续费|费用", message) and not re.search(r"买入|购入|申购|卖出|赎回", message):
        kind = "fee"
    elif re.search(r"买入|购入|申购|转入", message):
        kind = "buy"
    elif re.search(r"卖出|赎回|转出", message):
        kind = "sell"
    elif re.search(r"市值|余额|当前持仓|当前", message):
        kind = "snapshot"
    else:
        kind = "remark"
    post_market_value = None
    if market_match and kind != "snapshot":
        post_market_value = float(market_match.group(1)) * (
            10000 if (market_match.group(2) or "").lower() in ("万", "w") else 1
        )
    return {
        "product": product,
        "event_date": event_date,
        "amount_cny": amount,
        "kind": kind,
        "shares": float(shares_match.group(1)) if shares_match else None,
        "fee_cny": float(fee_match.group(1)) if fee_match else 0,
        "post_market_value_cny": post_market_value,
        "can_apply": bool(product and (amount is not None or kind == "remark")),
        "instruction": "请核对结构化字段；交易后市值可与买卖一次写入。",
    }


def apply_conversation_entry(conn, user_id: str, message: str, entry: ConversationEntry) -> dict:
    product = None
    if entry.product_id:
        product = conn.execute(
            "SELECT * FROM products WHERE id=? AND user_id=?", (entry.product_id, user_id)
        ).fetchone()
        if not product:
            raise HTTPException(404, "所选产品不属于当前用户")
    if not product:
        source_code = (entry.source_code or "").strip().upper() or None
        base_id = (
            f"alipay:fund:direct:{source_code}"
            if entry.platform == "支付宝" and source_code
            else f"manual:{stable_id(entry.platform, source_code or '', entry.product_name)}"
        )
        product_id = scoped_product_id(user_id, base_id)
        upsert_product(
            conn,
            product_id=product_id,
            user_id=user_id,
            name=entry.product_name.strip(),
            platform=entry.platform.strip(),
            category=entry.asset_class.strip(),
            kind="fund" if source_code and source_code.isdigit() else "manual",
            source_code=source_code,
            visibility="active",
            classification_source="manual",
            classification_confidence=1.0,
        )
        product = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    else:
        entry = entry.model_copy(update={
            "product_name": product["name"],
            "platform": product["platform"],
            "asset_class": product["asset_class"],
            "source_code": product["source_code"],
        })
    product_id = product["id"]
    if entry.kind != "remark" and entry.amount_cny is None:
        raise HTTPException(422, "该记录需要填写金额")

    entry_data = entry.model_dump(mode="json")
    cursor = conn.execute(
        "INSERT INTO conversation_entries(user_id,message,parsed_json,applied_at) VALUES(?,?,?,CURRENT_TIMESTAMP)",
        (user_id, "[structured-entry]", json.dumps(entry_data, ensure_ascii=False)),
    )
    source_ref = f"conversation:{cursor.lastrowid}"
    if entry.kind == "remark":
        conn.execute(
            "INSERT INTO remarks(user_id,product_id,body) VALUES(?,?,?)",
            (user_id, product_id, (entry.note or message).strip()),
        )
    elif entry.kind == "snapshot":
        duplicate = conn.execute(
            """SELECT 1 FROM snapshots WHERE user_id=? AND product_id=? AND as_of_date=?
               AND CAST(market_value_cny AS REAL)=?""",
            (user_id, product_id, entry.event_date.isoformat(), float(entry.amount_cny)),
        ).fetchone()
        if duplicate:
            raise HTTPException(409, "相同日期和金额的持仓快照已存在")
        conn.execute(
            """INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source,source_ref)
               VALUES(?,?,?,?,?,?,?)""",
            (
                stable_id(
                    "conversation-snapshot", user_id, product_id, entry.event_date.isoformat(),
                    str(entry.amount_cny), str(cursor.lastrowid),
                ),
                user_id, product_id, entry.event_date.isoformat(), str(entry.amount_cny),
                "conversation", source_ref,
            ),
        )
        conn.execute(
            "UPDATE products SET visibility=? WHERE id=?",
            ("active" if float(entry.amount_cny) > 0 else "closed", product_id),
        )
    else:
        event_type = {
            "buy": "用户买入",
            "sell": "用户卖出",
            "dividend": "现金分红",
            "fee": "单独费用",
        }[entry.kind]
        duplicate = conn.execute(
            """SELECT 1 FROM events WHERE user_id=? AND product_id=? AND event_date=?
               AND event_type=? AND CAST(cash_cny AS REAL)=?""",
            (user_id, product_id, entry.event_date.isoformat(), event_type, float(entry.amount_cny)),
        ).fetchone()
        if duplicate:
            raise HTTPException(409, "相同日期、类型和金额的交易已存在")
        conn.execute(
            """INSERT INTO events(
                 id,user_id,product_id,event_date,event_type,cash_cny,shares,fee_cny,source_ref
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                stable_id(
                    "conversation-event", user_id, product_id, entry.event_date.isoformat(),
                    event_type, str(entry.amount_cny), str(cursor.lastrowid),
                ),
                user_id, product_id, entry.event_date.isoformat(), event_type,
                str(entry.amount_cny), str(entry.shares) if entry.shares is not None else None,
                str(entry.fee_cny), source_ref,
            ),
        )
        if entry.kind == "buy":
            conn.execute("UPDATE products SET visibility='active' WHERE id=?", (product_id,))
        if entry.post_market_value_cny is not None:
            conn.execute(
                """INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source,source_ref)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    stable_id(
                        "conversation-post-trade-snapshot", user_id, product_id,
                        entry.event_date.isoformat(), str(entry.post_market_value_cny), str(cursor.lastrowid),
                    ),
                    user_id, product_id, entry.event_date.isoformat(), str(entry.post_market_value_cny),
                    "conversation", source_ref,
                ),
            )
            conn.execute(
                "UPDATE products SET visibility=? WHERE id=?",
                ("active" if float(entry.post_market_value_cny) > 0 else "closed", product_id),
            )
    if entry.note and entry.kind != "remark":
        conn.execute(
            "INSERT INTO remarks(user_id,product_id,body) VALUES(?,?,?)",
            (user_id, product_id, entry.note.strip()),
        )
    return {"conversation_id": cursor.lastrowid, "product_id": product_id, "entry": entry_data}
