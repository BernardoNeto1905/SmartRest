"""Publica a previsão e reage a eventos da API sem treinar a cada pedido."""

from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256

from .api_client import ApiError
from .decisioning import build_decision
from .forecasting import predict


RECALCULATE_EVENTS = {
    "order.confirmed", "order.cancelled", "batch.received", "batch.discarded",
    "batch.expired", "storage.alert", "config.changed", "model.activated",
}


def identifier(prefix: str, *parts: object) -> str:
    digest = sha256("|".join(map(str, parts)).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}-{digest}"


def validate_forecast_dates(cutoff: str, forecasts: list[dict]) -> None:
    origin = date.fromisoformat(cutoff)
    for row in forecasts:
        if (date.fromisoformat(row["forecast_for"]) - origin).days != row["horizon_days"]:
            raise ValueError("Data prevista e horizonte não coincidem")


def run_once(client, artifact: dict, daily_path, state: dict | None = None) -> dict:
    """Uma iteração. Só devolve cursor novo depois de publicar com sucesso."""
    state = dict(state or {})
    events = client.get("/events", after=int(state.get("cursor", 0)), limit=1000)
    snapshot = client.get_snapshot()
    if snapshot["business_date"] != artifact["data_cutoff"]:
        raise ValueError(
            f"Dados até {artifact['data_cutoff']}, mas a API está em {snapshot['business_date']}; "
            "atualizar a série antes de publicar previsões"
        )
    models = client.get("/ai/model-versions")
    active = models.get("active_version")
    if active and active != artifact["model_version"]:
        raise ValueError(f"A API usa o modelo {active}; não substituir a escolha do gestor")
    version = artifact["model_version"]
    if not any(model["model_version"] == version for model in models["items"]):
        result = artifact["test"]["overall"]
        if result["wape"] is None:
            raise ValueError("WAPE indefinido; não registar métricas incompatíveis com a API")
        client.post("/ai/model-versions", {
            "model_version": version, "algorithm": artifact["algorithm"],
            "artifact_uri": "local:ai/artifacts/forecast_model.json",
            "trained_at": artifact["trained_at"], "data_cutoff": artifact["data_cutoff"],
            "metrics": {key: result[key] for key in ("mae", "rmse", "wape")},
        })
    if not active:
        client.put("/ai/model-versions/active", {"model_version": version, "changed_by": "ai-worker"})

    horizon = int(snapshot["config"]["horizon_days"])
    if horizon < 1 or horizon > 3:
        raise ValueError("Este modelo foi avaliado apenas para horizontes de 1 a 3 dias")
    forecast_id = identifier("forecast", version, artifact["data_cutoff"], horizon)
    forecasts = predict(daily_path, artifact, horizon)
    validate_forecast_dates(artifact["data_cutoff"], forecasts)
    forecast_body = {
        "model_version": version,
        "generated_at": artifact["trained_at"],
        "data_cutoff": artifact["data_cutoff"],
        "forecasts": forecasts,
    }
    # PUT é idempotente na API; repetir também recupera de um reinício da base de dados.
    client.put(f"/ai/forecast-runs/{forecast_id}", forecast_body)

    event_types = {event["type"] for event in events["items"]}
    changed = (events["truncated"] or bool(event_types & RECALCULATE_EVENTS)
               or state.get("inventory_version") != snapshot["inventory_version"]
               or state.get("config_version") != snapshot["config_version"]
               or state.get("catalog_version") != snapshot["catalog_version"]
               or state.get("forecast_run_id") != forecast_id)
    if changed:
        for attempt in range(3):
            decision = build_decision(snapshot, forecasts)
            decision_id = identifier("decision", forecast_id, snapshot["inventory_version"],
                                     snapshot["config_version"], snapshot["catalog_version"])
            stamp = max(datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (
                artifact["trained_at"], snapshot["inventory_updated_at"], snapshot["config_updated_at"]))
            body = {
                "inventory_version": snapshot["inventory_version"],
                "forecast_run_id": forecast_id,
                "generated_at": stamp.isoformat(),
                "recommendations": decision["recommendations"],
                "alerts": decision["alerts"],
            }
            try:
                client.put(f"/ai/decision-runs/{decision_id}", body)
                break
            except ApiError as error:
                if error.code != "stale_inventory" or attempt == 2:
                    raise
                snapshot = client.get_snapshot()
        state["decision_run_id"] = decision_id
    state.update({
        "cursor": events["next_cursor"], "forecast_run_id": forecast_id,
        "inventory_version": snapshot["inventory_version"],
        "config_version": snapshot["config_version"],
        "catalog_version": snapshot["catalog_version"],
    })
    return state
