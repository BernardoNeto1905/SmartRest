"""Testes de separação temporal e proveniência da previsão."""

import csv
from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartrest_ai.forecasting import load_daily_series, predict, train_and_evaluate  # noqa: E402


def write_daily(path: Path, *, future_shift: int = 0, partial: bool = False) -> None:
    fields = ["dataset_id", "series_id", "sales_date", "quantity_sold", "quality_flag", "data_origin"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for offset in range(50):
            writer.writerow({
                "dataset_id": "smartrest_synthetic_demo",
                "series_id": "SMARTREST:DISH001",
                "sales_date": (date(2026, 1, 1) + timedelta(days=offset)).isoformat(),
                "quantity_sold": 2 + offset % 7 + (future_shift if offset >= 40 else 0),
                "quality_flag": "partial" if partial and offset == 4 else "complete",
                "data_origin": "synthetic_demo",
            })


class ForecastingTests(unittest.TestCase):
    def test_test_block_cannot_change_model_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.csv"
            changed = Path(directory) / "changed.csv"
            write_daily(first)
            write_daily(changed, future_shift=100)
            base = train_and_evaluate(first)
            altered = train_and_evaluate(changed)
            self.assertEqual(base["algorithm"], altered["algorithm"])
            self.assertEqual(base["validation"], altered["validation"])
            self.assertNotEqual(base["test"], altered["test"])

    def test_prediction_dates_match_horizons_and_source_is_synthetic(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sales.csv"
            write_daily(path)
            model = train_and_evaluate(path)
            forecasts = predict(path, model, 3)
            self.assertTrue(model["is_synthetic"])
            self.assertEqual([f["horizon_days"] for f in forecasts], [1, 2, 3])
            cutoff = date.fromisoformat(model["data_cutoff"])
            self.assertEqual([f["forecast_for"] for f in forecasts],
                             [(cutoff + timedelta(days=h)).isoformat() for h in (1, 2, 3)])
            self.assertTrue(all(f["predicted_servings"] >= 0 for f in forecasts))

    def test_partial_cafe_data_cannot_enter_training_silently(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sales.csv"
            write_daily(path, partial=True)
            with self.assertRaisesRegex(ValueError, "parciais"):
                load_daily_series(path)

    def test_changed_sales_require_retraining_before_prediction(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sales.csv"
            write_daily(path)
            model = train_and_evaluate(path)
            write_daily(path, future_shift=1)
            with self.assertRaisesRegex(ValueError, "vendas mudaram"):
                predict(path, model)

    def test_unvalidated_horizon_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sales.csv"
            write_daily(path)
            model = train_and_evaluate(path)
            with self.assertRaisesRegex(ValueError, "avaliada apenas"):
                predict(path, model, 4)


if __name__ == "__main__":
    unittest.main()
