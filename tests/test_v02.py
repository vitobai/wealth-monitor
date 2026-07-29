import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wealth_monitor.database import connect
from wealth_monitor.importers import (
    account_fingerprint,
    holdings_report_date,
    import_manual_ndjson,
    parent_for,
)


class V02Tests(unittest.TestCase):
    def test_parent_rules(self):
        self.assertEqual(parent_for("富国信用债债券A/B(安盈求进)", "x"), "alipay:combo:anying")
        test_account = "synthetic-account"
        with patch.dict(
            "wealth_monitor.importers.ALIPAY_ACCOUNT_PARENTS",
            {account_fingerprint(test_account): "帮你投"},
        ):
            self.assertEqual(parent_for("任意基金", test_account), "alipay:bangnitou")
        self.assertIsNone(parent_for("任意基金", "x"))

    def test_manual_import_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entities = root / "entities.json"
            events = root / "events.ndjson"
            snapshots = root / "snapshots.ndjson"
            entities.write_text(json.dumps({
                "manual:deposit": {
                    "name": "虚构银行稳健理财",
                    "source": "demo-bank",
                    "asset_class": "fixed_income",
                }
            }))
            events.write_text(json.dumps({
                "event_id": "demo-buy",
                "user_id": "demo",
                "entity_id": "manual:deposit",
                "date": "2025-01-01",
                "event_type": "buy",
                "cash_cny": "10000",
            }) + "\n")
            snapshots.write_text(json.dumps({
                "snapshot_id": "demo-snapshot",
                "user_id": "demo",
                "entity_id": "manual:deposit",
                "date": "2026-01-01",
                "market_value_cny": "10300",
                "source": "demo-bank",
            }) + "\n")
            conn = connect(root / "test.sqlite")
            import_manual_ndjson(conn, "demo", events, snapshots, entities)
            first = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            import_manual_ndjson(conn, "demo", events, snapshots, entities)
            self.assertEqual(first, conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            conn.close()

    def test_holding_snapshot_uses_report_date_not_each_fund_nav_date(self):
        rows = [{"date": "2026-03-11"}, {"date": "2026-03-13"}, {"date": "2026-03-15"}]
        self.assertEqual(holdings_report_date(rows, "持仓file.pdf"), "2026-03-13")
        self.assertEqual(holdings_report_date(rows, "持仓-20260728.pdf"), "2026-07-28")


if __name__ == "__main__":
    unittest.main()
