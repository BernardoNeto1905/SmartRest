"""Verifica publicação, vínculo ao modelo e recuperação de stock alterado."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartrest_ai.api_client import ApiError  # noqa: E402
from smartrest_ai.forecasting import train_and_evaluate  # noqa: E402
from smartrest_ai.worker import run_once  # noqa: E402
from test_forecasting import write_daily  # noqa: E402


def make_snapshot(business_date, version=1):
    return {
        "business_date": business_date,
        "inventory_version": version,
        "inventory_updated_at": "2026-02-19T12:00:00+00:00",
        "catalog_version": 1,
        "config_version": 1,
        "config_updated_at": "2026-02-19T12:00:00+00:00",
        "dishes": [{"dish_id": "DISH001", "active": True, "price_eur": 10}],
        "ingredients": [{"ingredient_id": "ING001", "unit": "g", "unit_cost_eur": 0.01}],
        "recipes": [{"dish_id": "DISH001", "lines": [
            {"ingredient_id": "ING001", "unit": "g", "quantity_per_serving": 10}]}],
        "batches": [{"batch_id": "B1", "ingredient_id": "ING001", "unit": "g",
                     "quantity_remaining": 100, "expiry_date": "2026-02-26",
                     "thermal_status": "ok", "usable": True}],
        "config": {"horizon_days": 3, "weights": {"w1": 0.4, "w2": 0.3, "w3": 0.3},
                   "expiry_window_days": 7, "expiring_days": 3, "featured_count": 1},
    }


class FakeClient:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.models = []
        self.active = None
        self.published = []
        self.stale_once = False
        self.events = [{"type": "order.confirmed", "event_id": 4}]

    def get(self, path, **params):
        if path == "/events":
            return {"next_cursor": 4, "truncated": False,
                    "items": self.events}
        if path == "/ai/model-versions":
            return {"active_version": self.active, "items": self.models}
        raise AssertionError(path)

    def get_snapshot(self):
        return copy.deepcopy(self.snapshot)

    def post(self, path, body):
        self.models.append({"model_version": body["model_version"]})
        return {}

    def put(self, path, body):
        self.published.append((path, copy.deepcopy(body)))
        if path == "/ai/model-versions/active":
            self.active = body["model_version"]
        if "/ai/decision-runs/" in path and self.stale_once:
            self.stale_once = False
            self.snapshot["inventory_version"] = 2
            raise ApiError(409, "stale_inventory", "stock changed")
        return {}


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "sales.csv"
        write_daily(self.path)
        self.artifact = train_and_evaluate(self.path)
        self.artifact["trained_at"] = "2026-02-19T13:00:00+00:00"
        self.client = FakeClient(make_snapshot(self.artifact["data_cutoff"]))

    def tearDown(self):
        self.temp.cleanup()

    def test_publishes_forecast_and_decision_linked_to_model(self):
        state = run_once(self.client, self.artifact, self.path)
        forecasts = [body for path, body in self.client.published if "/ai/forecast-runs/" in path]
        decisions = [body for path, body in self.client.published if "/ai/decision-runs/" in path]
        self.assertEqual(len(forecasts), 1)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["forecast_run_id"], state["forecast_run_id"])
        self.assertEqual(decisions[0]["inventory_version"], 1)
        self.assertEqual(len(forecasts[0]["forecasts"]), 3)
        self.assertEqual(state["cursor"], 4)

    def test_retries_stale_inventory_with_new_version(self):
        self.client.stale_once = True
        state = run_once(self.client, self.artifact, self.path)
        attempts = [body for path, body in self.client.published if "/ai/decision-runs/" in path]
        self.assertEqual([body["inventory_version"] for body in attempts], [1, 2])
        self.assertEqual(state["inventory_version"], 2)

    def test_never_overrides_another_active_model(self):
        self.client.active = "manager-choice"
        with self.assertRaisesRegex(ValueError, "não substituir"):
            run_once(self.client, self.artifact, self.path)
        self.assertEqual(self.client.published, [])

    def test_horizon_change_creates_another_forecast_run(self):
        state = run_once(self.client, self.artifact, self.path)
        self.client.events = []
        self.client.snapshot["config"]["horizon_days"] = 2
        self.client.snapshot["config_version"] = 2
        next_state = run_once(self.client, self.artifact, self.path, state)
        self.assertNotEqual(state["forecast_run_id"], next_state["forecast_run_id"])
        forecasts = [(path, body) for path, body in self.client.published if "/ai/forecast-runs/" in path]
        self.assertEqual(len(forecasts[-1][1]["forecasts"]), 2)

    def test_catalogue_change_recalculates_decision(self):
        state = run_once(self.client, self.artifact, self.path)
        self.client.events = []
        self.client.snapshot["catalog_version"] = 2
        next_state = run_once(self.client, self.artifact, self.path, state)
        self.assertNotEqual(state["decision_run_id"], next_state["decision_run_id"])


if __name__ == "__main__":
    unittest.main()
