"""Testes de contrato entre os dados da IA e uma cópia local da API.

Definir SMARTREST_API_DIR para o diretório api da branch a testar. Sem essa
variável, estes testes não interferem com a suite autónoma da branch ia.
"""

import csv
from datetime import date, timedelta
import importlib.util
import os
from pathlib import Path
import sys
import unittest


AI_DIR = Path(__file__).resolve().parents[1]
API_DIR = Path(os.environ["SMARTREST_API_DIR"]).resolve() if os.environ.get("SMARTREST_API_DIR") else None
BASE = "/api/v1/restaurants/smartrest"


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


@unittest.skipUnless(API_DIR, "Definir SMARTREST_API_DIR para testar a integração com a API")
class ApiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if API_DIR is None:
            return
        sys.path[:0] = [str(API_DIR / "src"), str(API_DIR)]
        spec = importlib.util.spec_from_file_location("smartrest_api_test_harness", API_DIR / "tests" / "test_api.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.make_client = staticmethod(module.make_client)
        cls.api_test = module

    def test_api_sales_match_all_prepared_smartrest_days(self):
        expected = csv_rows(AI_DIR / "data" / "processed" / "smartrest_daily.csv")
        with self.make_client() as client:
            observed, cursor = [], ""
            while cursor is not None:
                response = client.get(f"{BASE}/sales/daily", params={"cursor": cursor, "limit": 5000})
                self.assertEqual(response.status_code, 200, response.text)
                page = response.json()
                observed.extend(page["items"])
                cursor = page["next_cursor"]
        self.assertEqual(len(observed), len(expected))
        by_key = {(row["sales_date"], row["dish_id"]): row for row in observed}
        self.assertEqual(len(by_key), len(expected))
        for row in expected:
            key = row["sales_date"], row["source_entity_id"]
            actual = by_key[key]
            self.assertEqual(actual["quantity_sold"], int(row["quantity_sold"]))
            self.assertEqual(actual["transaction_count"], int(row["transaction_count"]))
            self.assertEqual(actual["series_id"], row["series_id"])
            self.assertEqual(actual["data_origin"], row["data_origin"])
            self.assertEqual(actual["dataset_id"], row["dataset_id"])
            self.assertEqual(actual["quality_flag"], row["quality_flag"])

    def test_api_catalogue_and_recipes_match_ia_sources(self):
        raw = AI_DIR / "data" / "raw" / "smartrest"
        dishes = csv_rows(raw / "dishes.csv")
        ingredients = csv_rows(raw / "ingredients.csv")
        recipes = csv_rows(raw / "dish_ingredients.csv")
        with self.make_client() as client:
            api_dishes = client.get(f"{BASE}/dishes").json()["items"]
            api_ingredients = client.get(f"{BASE}/ingredients").json()["items"]
            api_recipes = client.get(f"{BASE}/recipes").json()["items"]
        self.assertEqual({d["dish_id"]: d["name"] for d in api_dishes},
                         {d["dish_id"]: d["dish_name"] for d in dishes})
        self.assertEqual({i["ingredient_id"]: i["unit"] for i in api_ingredients},
                         {i["ingredient_id"]: i["base_unit"] for i in ingredients})
        actual_lines = sorted((r["dish_id"], line["ingredient_id"], line["unit"],
                               float(line["quantity_per_serving"]))
                              for r in api_recipes for line in r["lines"])
        source_lines = sorted((r["dish_id"], r["ingredient_id"], r["unit"],
                               float(r["quantity_per_serving"])) for r in recipes)
        self.assertEqual(actual_lines, source_lines)

    def test_publish_ia_forecast_and_decision_then_reject_stale_inventory(self):
        daily = csv_rows(AI_DIR / "data" / "processed" / "smartrest_daily.csv")
        with self.make_client() as client:
            today = date.fromisoformat(client.get("/api/health").json()["business_date"])
            dishes = {d["dish_id"] for d in client.get(f"{BASE}/dishes").json()["items"]}
            inventory_version = client.get(f"{BASE}/inventory/batches").json()["version"]
            start = today - timedelta(days=6)
            totals = {dish_id: 0 for dish_id in dishes}
            for row in daily:
                if start.isoformat() <= row["sales_date"] <= today.isoformat():
                    totals[row["source_entity_id"]] += int(row["quantity_sold"])
            body = {"model_version": "integration-sma7", "generated_at": today.isoformat() + "T20:00:00Z",
                    "data_cutoff": today.isoformat(),
                    "forecasts": [{"dish_id": dish_id, "forecast_for": (today + timedelta(days=1)).isoformat(),
                                   "horizon_days": 1, "predicted_servings": round(total / 7, 2)}
                                  for dish_id, total in sorted(totals.items())]}
            model = {"model_version": body["model_version"], "artifact_uri": "test/sma7",
                     "trained_at": body["generated_at"], "data_cutoff": body["data_cutoff"],
                     "metrics": {"mae": 0, "rmse": 0, "wape": 0}}
            self.assertEqual(client.post(f"{BASE}/ai/model-versions", json=model).status_code, 201)
            self.assertEqual(client.put(f"{BASE}/ai/model-versions/active", json={
                "model_version": body["model_version"], "changed_by": "integration-test"}).status_code, 200)
            url = f"{BASE}/ai/forecast-runs/integration-forecast"
            self.assertEqual(client.put(url, json=body).status_code, 201)
            self.assertEqual(client.put(url, json=body).status_code, 200)
            forecasts = client.get(f"{BASE}/ai/forecasts", params={"date": body["forecasts"][0]["forecast_for"]}).json()
            self.assertEqual(len(forecasts["items"]), len(dishes))
            self.assertEqual({f["dish_id"]: f["predicted_servings"] for f in forecasts["items"]},
                             {f["dish_id"]: f["predicted_servings"] for f in body["forecasts"]})
            self.assertTrue(forecasts["ingredient_needs"])
            decision = {"inventory_version": inventory_version, "forecast_run_id": "integration-forecast",
                        "generated_at": today.isoformat() + "T20:01:00Z",
                        "recommendations": [{"dish_id": "DISH001", "eligible": True, "score": 0.9,
                                             "reasons": ["integration-test"], "is_featured": True}], "alerts": []}
            decision_url = f"{BASE}/ai/decision-runs/integration-decision"
            self.assertEqual(client.put(decision_url, json=decision).status_code, 201)
            self.assertEqual(client.put(decision_url, json=decision).status_code, 200)
            self.assertEqual(client.get("/api/menu").json()["recommendation_source"], "ai")
            self.assertEqual(client.get(f"{BASE}/ai/recommendations").json()["decision"]["run_id"],
                             "integration-decision")
            order = client.post(f"{BASE}/orders", json={"table_id": 1, "confirm": True,
                                                       "items": [{"dish_id": "DISH001", "quantity": 1}]})
            self.assertEqual(order.status_code, 201, order.text)
            self.assertTrue(client.get(f"{BASE}/ai/recommendations").json()["decision"]["is_stale"])
            stale = dict(decision, inventory_version=inventory_version)
            stale["recommendations"] = [{"dish_id": "DISH002", "eligible": True, "score": 0.8}]
            response = client.put(f"{BASE}/ai/decision-runs/new-decision", json=stale)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"], "stale_inventory")

    def test_forecast_horizon_matches_target_date(self):
        with self.make_client() as client:
            body = {"model_version": "test", "generated_at": "2026-12-02T20:00:00Z",
                    "data_cutoff": "2026-12-02", "forecasts": [{"dish_id": "DISH001",
                    "forecast_for": "2026-12-10", "horizon_days": 1, "predicted_servings": 3}]}
            response = client.put(f"{BASE}/ai/forecast-runs/mismatched-horizon", json=body)
            self.assertEqual(response.status_code, 422, response.text)

    def test_ai_alert_cannot_reference_unknown_batch(self):
        with self.make_client() as client:
            version = client.get(f"{BASE}/inventory/batches").json()["version"]
            body = {"inventory_version": version, "generated_at": "2026-12-02T20:00:00Z",
                    "recommendations": [{"dish_id": "DISH001", "eligible": True, "score": 1}],
                    "alerts": [{"type": "purchase_needed", "severity": "warning",
                                "batch_id": "NOT-A-BATCH", "reason": "test"}]}
            response = client.put(f"{BASE}/ai/decision-runs/unknown-batch", json=body)
            self.assertIn(response.status_code, (404, 422), response.text)

    def test_activation_hides_decisions_without_active_model(self):
        with self.make_client() as client:
            for name in ("a", "b"):
                self.assertEqual(self.api_test.register(client, name).status_code, 201)
            self.api_test.activate(client, "a")
            self.assertEqual(self.api_test.decide(client).status_code, 201)
            self.assertEqual(client.get(f"{BASE}/ai/recommendations").json()["source"], "ai")
            self.api_test.activate(client, "b")
            self.assertEqual(client.get(f"{BASE}/ai/recommendations").json()["source"], "baseline")


if __name__ == "__main__":
    unittest.main()
