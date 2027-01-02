"""Valida as regras do relato e a exportação para a previsão diária."""

from collections import Counter
import csv
from pathlib import Path
from statistics import mean
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartrest_ai.beach_simulation import DATASET_ID, generate_beach_dataset  # noqa: E402
from smartrest_ai.forecasting import load_daily_series  # noqa: E402


def rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


class BeachSimulationTests(unittest.TestCase):
    def test_weather_changes_water_and_coffee_in_opposite_directions(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            generate_beach_dataset(output)
            sundays = [r for r in rows(output / "services.csv")
                       if (r["outlet"], r["service"], r["weekday"]) == ("room", "lunch", "7")]
            coffees = {r["sales_date"]: int(r["quantity_sold"]) for r in rows(output / "daily_sales.csv")
                       if r["source_entity_id"] == "coffee"}
            sunny = [r for r in sundays if r["weather"] == "sunny"]
            rainy = [r for r in sundays if r["weather"] == "rain"]
            self.assertLess(mean(int(r["diners"]) for r in rainy), mean(int(r["diners"]) for r in sunny))
            self.assertLess(mean(int(r["tables_accepting_water"]) / int(r["tables_served"]) for r in rainy),
                            mean(int(r["tables_accepting_water"]) / int(r["tables_served"]) for r in sunny))
            self.assertGreater(mean(coffees[r["sales_date"]] for r in rainy),
                               mean(coffees[r["sales_date"]] for r in sunny))

    def test_service_sales_reconcile_with_forecast_input(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            generate_beach_dataset(output)
            services = {(r["sales_date"], r["outlet"], r["service"]): r
                        for r in rows(output / "services.csv")}
            totals = Counter()
            sardine_stockout_seen = False
            for sale in rows(output / "sales_by_service.csv"):
                day, outlet, slot = (sale[field] for field in ("sales_date", "outlet", "service"))
                service = services[day, outlet, slot]
                self.assertEqual(service["is_open"], "1")
                self.assertNotEqual(service["weekday"], "1")
                self.assertNotEqual((service["weekday"], slot), ("7", "dinner"))
                if outlet == "beach":
                    self.assertEqual(sale["product_type"], "drink")
                sold = int(sale["quantity_sold"])
                totals[day, sale["product_id"]] += sold
                if sale["product_id"] == "sardines":
                    self.assertEqual((service["weekday"], slot), ("7", "lunch"))
                    self.assertLessEqual(sold, int(sale["available_doses"]))
                    unserved = int(sale["unserved_doses"])
                    self.assertEqual(sold + unserved, int(sale["requested_doses"]))
                    repeats = int(sale["repeat_doses"])
                    self.assertLessEqual(repeats, sold)
                    self.assertIn(int(sale["sardines_used"]), range(3 * (sold + repeats), 4 * (sold + repeats) + 1))
                    sardine_stockout_seen |= unserved > 0
            self.assertTrue(sardine_stockout_seen)

            days, series, _ = load_daily_series(output / "daily_sales.csv", DATASET_ID)
            for series_id, quantities in series.items():
                product = series_id.removeprefix("PENA_AREIA:")
                self.assertEqual(quantities, [totals[day.isoformat(), product] for day in days])
