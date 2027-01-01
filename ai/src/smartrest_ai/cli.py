"""Comandos para auditar e preparar os dados copiados para ai/."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import time

from .api_client import ApiClient
from .audit import audit_all
from .forecasting import predict, train_and_evaluate
from .prepare import prepare_all
from .worker import run_once


AI_ROOT = Path(__file__).resolve().parents[2]


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Auditoria e preparação de dados SmartRest-AR")
    subcommands = parser.add_subparsers(dest="command", required=True)
    audit_parser = subcommands.add_parser("audit", help="Auditoria superficial das fontes")
    audit_parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(),
                              help="Data de referência para validades (YYYY-MM-DD)")
    subcommands.add_parser("prepare", help="Preparar e unir séries diárias com proveniência")
    train_parser = subcommands.add_parser("train", help="Comparar referências com validação temporal")
    train_parser.add_argument("--dataset-id", default="smartrest_synthetic_demo")
    predict_parser = subcommands.add_parser("predict", help="Prever 1 a 3 dias com o modelo selecionado")
    predict_parser.add_argument("--horizons", type=int, default=3)
    worker_parser = subcommands.add_parser("worker", help="Ler eventos e publicar resultados na API")
    worker_parser.add_argument("--watch", action="store_true", help="Continuar a consultar a API")
    worker_parser.add_argument("--interval", type=int, default=15, help="Segundos entre consultas")
    args = parser.parse_args()
    cafe = AI_ROOT / "data" / "raw" / "cafe" / "dirty_cafe_sales.csv"
    smartrest = AI_ROOT / "data" / "raw" / "smartrest"
    if args.command == "audit":
        result = audit_all(cafe, smartrest, args.as_of)
        path = AI_ROOT / "reports" / "audit.json"
        write_json(path, result)
        print(f"Auditoria escrita em {path}")
        print(f"Café: {result['cafe']['rows']} linhas; "
              f"{result['cafe']['usable_for_quantity_series']} utilizáveis para quantidades")
        print(f"SmartRest: {result['smartrest']['dish_count']} pratos; "
              f"{result['smartrest']['files']['sales_history.csv']['rows']} linhas de vendas")
    elif args.command == "prepare":
        output = AI_ROOT / "data" / "processed"
        result = prepare_all(cafe, smartrest, output)
        path = output / "manifest.json"
        write_json(path, result)
        print(f"Preparação escrita em {output}")
        print(f"Café: {result['cafe']['clean_transactions']} transações válidas; "
              f"{result['cafe']['daily_rows']} linhas diárias")
        print(f"SmartRest: {result['smartrest']['daily_rows']} linhas diárias")
        print(f"União: {result['combined_daily_rows']} linhas diárias")
    elif args.command == "train":
        source = AI_ROOT / "data" / "processed" / "sales_daily_combined.csv"
        result = train_and_evaluate(source, args.dataset_id)
        artifact = AI_ROOT / "artifacts" / "forecast_model.json"
        if artifact.exists():
            previous = json.loads(artifact.read_text(encoding="utf-8"))
            if previous.get("model_version") == result["model_version"] and previous.get("trained_at"):
                result["trained_at"] = previous["trained_at"]
        result.setdefault("trained_at", datetime.now(timezone.utc).isoformat())
        write_json(artifact, result)
        print(f"Modelo selecionado: {result['algorithm']}")
        print(f"Avaliação temporal: {artifact}")
        print("Resultados sintéticos; não representam desempenho em vendas reais.")
    elif args.command == "predict":
        artifact = AI_ROOT / "artifacts" / "forecast_model.json"
        model = json.loads(artifact.read_text(encoding="utf-8"))
        source = AI_ROOT / "data" / "processed" / "sales_daily_combined.csv"
        result = {
            "model_version": model["model_version"],
            "data_cutoff": model["data_cutoff"],
            "data_origin": model["data_origin"],
            "is_synthetic": model["is_synthetic"],
            "forecasts": predict(source, model, args.horizons),
        }
        path = AI_ROOT / "data" / "processed" / "forecast_next_days.json"
        write_json(path, result)
        print(f"Previsões escritas em {path}")
    else:
        api_url = os.environ.get("SMARTREST_API_URL", "")
        api_key = os.environ.get("SMARTREST_API_KEY", "")
        client = ApiClient(api_url, api_key, os.environ.get("SMARTREST_RESTAURANT_ID", "smartrest"))
        artifact = json.loads((AI_ROOT / "artifacts" / "forecast_model.json").read_text(encoding="utf-8"))
        daily = AI_ROOT / "data" / "processed" / "sales_daily_combined.csv"
        state_path = AI_ROOT / "state" / "worker.json"
        if args.interval < 1:
            raise ValueError("O intervalo deve ser pelo menos 1 segundo")
        while True:
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
            next_state = run_once(client, artifact, daily, state)
            write_json(state_path, next_state)
            print(f"Cursor {next_state['cursor']}; decisão {next_state.get('decision_run_id', 'sem alteração')}")
            if not args.watch:
                break
            time.sleep(args.interval)
