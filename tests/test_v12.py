import tempfile
import unittest
import inspect
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from wealth_monitor import app as app_module
from wealth_monitor.database import connect
from wealth_monitor.importers import scoped_product_id, upsert_product


class V12GlobalUserTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "test.sqlite"
        self.database_patch = patch.object(app_module, "DATABASE", self.path)
        self.database_patch.start()
        with closing(connect(self.path)) as connection:
            connection.execute("INSERT INTO users(id,display_name) VALUES('alice','Alice')")
            connection.execute("INSERT INTO users(id,display_name) VALUES('bob','Bob')")
            connection.commit()

    def tearDown(self):
        self.database_patch.stop()
        self.directory.cleanup()

    def test_user_is_required_in_dashboard_api(self):
        user_param = inspect.signature(app_module.dashboard).parameters["user_id"]
        self.assertIs(user_param.default, inspect.Parameter.empty)

    def test_unknown_user_is_rejected(self):
        with self.assertRaises(HTTPException) as context:
            app_module.require_user("missing")
        self.assertEqual(context.exception.status_code, 404)

    def test_user_is_created_explicitly(self):
        result = app_module.create_user(app_module.UserInput(id="third", display_name="Third"))
        self.assertEqual(result, {"id": "third", "display_name": "Third"})
        self.assertEqual(app_module.require_user("third"), "third")

    def test_same_fund_is_isolated_between_users(self):
        base_id = "alipay:fund:direct:000001"
        first_id = scoped_product_id("alice", base_id)
        second_id = scoped_product_id("bob", base_id)
        self.assertNotEqual(first_id, second_id)
        with closing(connect(self.path)) as connection:
            for user_id, product_id, value in (
                ("alice", first_id, "100"),
                ("bob", second_id, "250"),
            ):
                upsert_product(
                    connection, product_id=product_id, user_id=user_id, name="同一基金",
                    platform="支付宝", category="权益", kind="fund", source_code="000001",
                    visibility="active",
                )
                connection.execute(
                    """INSERT INTO snapshots(
                         id,user_id,product_id,as_of_date,market_value_cny,source
                       ) VALUES(?,?,?,?,?,?)""",
                    (f"snapshot-{user_id}", user_id, product_id, "2026-07-28", value, "test"),
                )
            connection.commit()
        self.assertEqual(app_module.dashboard("alice")["current_value_cny"], 100)
        self.assertEqual(app_module.dashboard("bob")["current_value_cny"], 250)

    def test_unscoped_cross_user_product_is_rejected(self):
        with closing(connect(self.path)) as connection:
            upsert_product(
                connection, product_id="shared", user_id="alice", name="基金",
                platform="支付宝", category="权益", kind="fund",
            )
            with self.assertRaisesRegex(ValueError, "其他用户"):
                upsert_product(
                    connection, product_id="shared", user_id="bob", name="基金",
                    platform="支付宝", category="权益", kind="fund",
                )


if __name__ == "__main__":
    unittest.main()
