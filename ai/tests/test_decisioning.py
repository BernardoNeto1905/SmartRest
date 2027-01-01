"""Testes das barreiras de segurança e do cálculo de necessidades."""

import copy
import csv
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartrest_ai.decisioning import build_decision  # noqa: E402


def snapshot():
    return {
        "business_date": "2026-12-02", "inventory_version": 7,
        "dishes": [
            {"dish_id": "D1", "active": True, "price_eur": 10},
            {"dish_id": "D2", "active": True, "price_eur": 11},
        ],
        "ingredients": [
            {"ingredient_id": "I1", "unit": "g", "unit_cost_eur": 0.01},
            {"ingredient_id": "I2", "unit": "g", "unit_cost_eur": 0.01},
        ],
        "recipes": [
            {"dish_id": "D1", "lines": [{"ingredient_id": "I1", "unit": "g", "quantity_per_serving": 10}]},
            {"dish_id": "D2", "lines": [{"ingredient_id": "I2", "unit": "g", "quantity_per_serving": 10}]},
        ],
        "batches": [
            {"batch_id": "B1", "ingredient_id": "I1", "unit": "g", "quantity_remaining": 50,
             "expiry_date": "2026-12-03", "thermal_status": "ok", "usable": True},
            {"batch_id": "B2", "ingredient_id": "I2", "unit": "g", "quantity_remaining": 100,
             "expiry_date": "2026-12-01", "thermal_status": "ok", "usable": True},
        ],
        "config": {"weights": {"w1": 0.4, "w2": 0.3, "w3": 0.3},
                   "expiry_window_days": 7, "expiring_days": 3, "featured_count": 1},
    }


class DecisionTests(unittest.TestCase):
    def test_expired_lot_cannot_make_dish_eligible(self):
        predictions = [{"dish_id": "D1", "forecast_for": "2026-12-03", "predicted_servings": 2},
                       {"dish_id": "D2", "forecast_for": "2026-12-03", "predicted_servings": 3}]
        result = build_decision(snapshot(), predictions)
        by_dish = {row["dish_id"]: row for row in result["recommendations"]}
        self.assertTrue(by_dish["D1"]["eligible"])
        self.assertFalse(by_dish["D2"]["eligible"])
        self.assertIn("out_of_stock:I2", by_dish["D2"]["reasons"])
        self.assertEqual(result["ingredient_needs"][0]["needed"], 20)
        self.assertEqual(result["ingredient_needs"][1]["shortfall"], 30)
        self.assertEqual(result["alerts"][0]["ingredient_id"], "I2")
        self.assertNotIn("batch_id", result["alerts"][0])

    def test_thermal_quarantine_is_excluded_and_stock_version_is_kept(self):
        state = copy.deepcopy(snapshot())
        state["batches"][0]["thermal_status"] = "quarantine"
        result = build_decision(state, [{"dish_id": "D1", "forecast_for": "2026-12-03",
                                         "predicted_servings": 1}])
        self.assertFalse(next(r for r in result["recommendations"] if r["dish_id"] == "D1")["eligible"])
        self.assertEqual(result["inventory_version"], 7)

    def test_future_expiry_creates_shortfall_even_when_stock_is_enough_today(self):
        result = build_decision(snapshot(), [
            {"dish_id": "D1", "forecast_for": "2026-12-03", "predicted_servings": 2},
            {"dish_id": "D1", "forecast_for": "2026-12-04", "predicted_servings": 2},
        ])
        need = next(row for row in result["ingredient_needs"] if row["ingredient_id"] == "I1")
        self.assertEqual(need["usable_stock"], 50)
        self.assertEqual(need["needed"], 40)
        self.assertEqual(need["shortfall"], 20)
        self.assertEqual(result["alerts"][0]["ingredient_id"], "I1")

    def test_complete_demo_catalogue_produces_publishable_decision(self):
        root = Path(__file__).resolve().parents[1]

        def rows(name):
            with (root / "data" / "raw" / "smartrest" / name).open(encoding="utf-8-sig", newline="") as handle:
                return list(csv.DictReader(handle))

        dishes = [{"dish_id": r["dish_id"], "active": r["availability_status"] == "available",
                   "price_eur": float(r["price_eur"])} for r in rows("dishes.csv")]
        ingredients = [{"ingredient_id": r["ingredient_id"], "unit": r["base_unit"],
                        "unit_cost_eur": float(r["estimated_unit_cost_eur"])}
                       for r in rows("ingredients.csv")]
        recipes = {dish["dish_id"]: {"dish_id": dish["dish_id"], "lines": []} for dish in dishes}
        for r in rows("dish_ingredients.csv"):
            recipes[r["dish_id"]]["lines"].append({
                "ingredient_id": r["ingredient_id"], "unit": r["unit"],
                "quantity_per_serving": float(r["quantity_per_serving"]),
            })
        batches = [{"batch_id": r["batch_id"], "ingredient_id": r["ingredient_id"],
                    "unit": r["unit"], "quantity_remaining": float(r["quantity_remaining"]),
                    "expiry_date": r["expiry_date"], "thermal_status": "ok", "usable": True}
                   for r in rows("ingredient_batches.csv")]
        state = {"business_date": "2026-12-02", "inventory_version": 1,
                 "dishes": dishes, "ingredients": ingredients, "recipes": list(recipes.values()),
                 "batches": batches, "config": {"weights": {"w1": 0.4, "w2": 0.3, "w3": 0.3},
                 "expiry_window_days": 7, "expiring_days": 3, "featured_count": 6}}
        forecasts = json.loads((root / "data" / "processed" / "forecast_next_days.json").read_text(
            encoding="utf-8"))["forecasts"]
        result = build_decision(state, forecasts)
        self.assertEqual(len(result["recommendations"]), len(dishes))
        self.assertEqual({row["dish_id"] for row in result["recommendations"]},
                         {row["dish_id"] for row in dishes})
        self.assertTrue(all(len(row["reasons"]) <= 20 for row in result["recommendations"]))
        self.assertTrue(all(alert["ingredient_id"] in {row["ingredient_id"] for row in ingredients}
                            for alert in result["alerts"]))


if __name__ == "__main__":
    unittest.main()
