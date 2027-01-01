"""Referências de previsão e avaliação temporal sem dependências externas.

Esta primeira família de modelos é deliberadamente simples. Os resultados sobre
CSV sintéticos medem apenas a capacidade de reproduzir esses CSV.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path

from .common import file_hash, read_csv


METHODS = ("moving_average_7", "weekday_mean_4", "seasonal_naive_7")
REQUIRED = ("dataset_id", "series_id", "sales_date", "quantity_sold", "quality_flag", "data_origin")


def series_fingerprint(dataset_id: str, days: list[date], series: dict[str, list[float]]) -> str:
    payload = {"dataset_id": dataset_id, "days": [day.isoformat() for day in days], "series": series}
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def load_daily_series(path: Path, dataset_id: str = "smartrest_synthetic_demo") -> tuple[list[date], dict[str, list[float]], str]:
    """Lê apenas uma origem e rejeita séries incompletas ou potencialmente parciais."""
    rows = [r for r in read_csv(path, REQUIRED) if r["dataset_id"] == dataset_id]
    if not rows:
        raise ValueError(f"Sem linhas para dataset_id={dataset_id}")
    origins = {r["data_origin"] for r in rows}
    if len(origins) != 1:
        raise ValueError("Uma avaliação não pode misturar proveniências")
    if any(r["quality_flag"] != "complete" for r in rows):
        raise ValueError("A série tem dias parciais ou zeros presumidos; auditar antes do treino")
    by_series: dict[str, dict[date, float]] = defaultdict(dict)
    for row in rows:
        day = date.fromisoformat(row["sales_date"])
        amount = float(row["quantity_sold"])
        if not math.isfinite(amount) or amount < 0:
            raise ValueError(f"Quantidade inválida em {row['series_id']} {day}")
        series = by_series[row["series_id"]]
        if day in series:
            raise ValueError(f"Data duplicada em {row['series_id']} {day}")
        series[day] = amount
    days = sorted({day for series in by_series.values() for day in series})
    expected = [days[0] + timedelta(days=n) for n in range((days[-1] - days[0]).days + 1)]
    if days != expected or any(set(series) != set(days) for series in by_series.values()):
        raise ValueError("Séries sem cobertura diária completa e comum")
    return days, {key: [by_series[key][day] for day in days] for key in sorted(by_series)}, origins.pop()


def forecast_one(values: list[float], days: list[date], origin: int, target: date, method: str) -> float:
    """Usa só observações até `origin`, inclusive."""
    if origin < 0 or origin >= len(values) or target <= days[origin]:
        raise ValueError("A previsão exige histórico anterior ao dia alvo")
    recent = values[max(0, origin - 6): origin + 1]
    if method == "moving_average_7":
        result = sum(recent) / len(recent)
    elif method == "weekday_mean_4":
        matching = [values[i] for i in range(origin, -1, -1) if days[i].weekday() == target.weekday()][:4]
        result = sum(matching) / len(matching) if matching else sum(recent) / len(recent)
    elif method == "seasonal_naive_7":
        matching = [values[i] for i in range(origin, -1, -1) if days[i].weekday() == target.weekday()]
        result = matching[0] if matching else values[origin]
    else:
        raise ValueError(f"Método desconhecido: {method}")
    return max(0.0, result)


def metrics(pairs: list[tuple[float, float]]) -> dict[str, float | int]:
    if not pairs:
        raise ValueError("Sem previsões para avaliar")
    errors = [prediction - actual for prediction, actual in pairs]
    absolute = sum(abs(error) for error in errors)
    actual_total = sum(actual for _, actual in pairs)
    return {
        "mae": round(absolute / len(pairs), 6),
        "rmse": round(math.sqrt(sum(error * error for error in errors) / len(pairs)), 6),
        "wape": round(absolute / actual_total, 6) if actual_total > 0 else None,
        "n_predictions": len(pairs),
    }


def backtest(days: list[date], series: dict[str, list[float]], method: str,
             start: int, end: int, max_horizon: int = 3) -> dict:
    """Origens sucessivas; cada previsão usa somente dias já observados na origem."""
    by_horizon: dict[int, list[tuple[float, float]]] = {h: [] for h in range(1, max_horizon + 1)}
    for origin in range(start - 1, end):
        for horizon in by_horizon:
            target_index = origin + horizon
            if target_index < start or target_index >= end:
                continue
            for values in series.values():
                prediction = forecast_one(values, days, origin, days[target_index], method)
                by_horizon[horizon].append((prediction, values[target_index]))
    return {
        "overall": metrics([pair for pairs in by_horizon.values() for pair in pairs]),
        "by_horizon": {str(h): metrics(pairs) for h, pairs in by_horizon.items() if pairs},
        "from": days[start].isoformat(),
        "to": days[end - 1].isoformat(),
    }


def train_and_evaluate(path: Path, dataset_id: str = "smartrest_synthetic_demo") -> dict:
    days, series, origin = load_daily_series(path, dataset_id)
    if len(days) < 35:
        raise ValueError("São necessários pelo menos 35 dias completos")
    test_start = int(len(days) * 0.8)
    validation_start = int(test_start * 0.75)
    if validation_start < 14 or test_start - validation_start < 3 or len(days) - test_start < 3:
        raise ValueError("Histórico insuficiente para validação e teste temporal")
    validation = {
        method: backtest(days, series, method, validation_start, test_start)
        for method in METHODS
    }
    # Escolha feita antes de olhar para o bloco de teste.
    def selection_key(method: str):
        result = validation[method]["overall"]
        return (result["wape"] if result["wape"] is not None else result["mae"],
                result["mae"], method)
    selected = min(METHODS, key=selection_key)
    test = backtest(days, series, selected, test_start, len(days))
    source_hash = file_hash(path)
    training_hash = series_fingerprint(dataset_id, days, series)
    return {
        "schema_version": 1,
        "model_version": f"{selected}-{training_hash[:12]}",
        "algorithm": selected,
        "dataset_id": dataset_id,
        "data_origin": origin,
        "is_synthetic": origin.startswith("synthetic"),
        "source_sha256": source_hash,
        "training_data_sha256": training_hash,
        "series_count": len(series),
        "data_cutoff": days[-1].isoformat(),
        "split": {
            "train_end": days[validation_start - 1].isoformat(),
            "validation_from": days[validation_start].isoformat(),
            "validation_to": days[test_start - 1].isoformat(),
            "test_from": days[test_start].isoformat(),
            "test_to": days[-1].isoformat(),
        },
        "validation": validation,
        "test": test,
        "limitations": [
            "Avaliação sobre dados sintéticos; não demonstra precisão em vendas reais.",
            "São comparadas apenas referências simples nesta etapa; árvores e PyTorch ainda faltam.",
        ],
    }


def predict(path: Path, artifact: dict, horizons: int = 3) -> list[dict]:
    if horizons < 1 or horizons > 3:
        raise ValueError("Esta referência foi avaliada apenas para 1 a 3 dias")
    days, series, origin = load_daily_series(path, artifact["dataset_id"])
    if origin != artifact["data_origin"]:
        raise ValueError("A origem dos dados não coincide com o modelo")
    cutoff = days[-1]
    if cutoff.isoformat() != artifact["data_cutoff"]:
        raise ValueError("Os dados mudaram desde o treino; atualizar o artefacto antes de prever")
    if series_fingerprint(artifact["dataset_id"], days, series) != artifact["training_data_sha256"]:
        raise ValueError("As vendas mudaram desde o treino; atualizar o artefacto antes de prever")
    return [
        {
            "dish_id": series_id.removeprefix("SMARTREST:") if artifact["dataset_id"] == "smartrest_synthetic_demo" else series_id,
            "forecast_for": (cutoff + timedelta(days=horizon)).isoformat(),
            "horizon_days": horizon,
            "predicted_servings": round(forecast_one(values, days, len(days) - 1,
                                                      cutoff + timedelta(days=horizon), artifact["algorithm"]), 4),
        }
        for series_id, values in series.items()
        for horizon in range(1, horizons + 1)
    ]
