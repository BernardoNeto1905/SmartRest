"""Rotas do módulo de IA: leitura de dados, publicação de resultados e gestão de modelos."""

import hashlib
import json
import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, Response

from .. import domain, twin
from ..config import Settings
from ..db import Db, now
from ..domain import DomainError, need
from ..schemas import (ActiveModelIn, ConfigPatch, DecisionRunIn, ForecastRunIn, JobIn, JobPatch,
                       ModelVersionIn, SimulationResult, TrainingResult)
from .menu import allergens, menu_view, nutrition
from .operations import storages

RunId = Annotated[str, Path(pattern=r"^[A-Za-z0-9._:-]{1,80}$")]
JOB_STEPS = {"queued": {"running", "failed"}, "running": {"succeeded", "failed"},
             "succeeded": set(), "failed": set()}


def digest(body) -> str:
    return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


def audit(tx, action: str, changed_by: str, detail: dict) -> None:
    tx.all("INSERT INTO audit_log (action, changed_by, changed_at, detail) VALUES (?,?,?,?)",
           action, changed_by, now(), json.dumps(detail, ensure_ascii=False))


def no_repeats(keys: list) -> None:
    if len(set(keys)) != len(keys):
        raise DomainError(422, "duplicate_items", "Há linhas repetidas para o mesmo prato.")


def routes(db: Db, settings: Settings) -> APIRouter:
    api = APIRouter()

    def day_of(tx):
        return domain.today(tx, settings)

    def listing(tx, area: str, items: list, **extra) -> dict:
        return domain.envelope(tx, settings, area, items, **extra)

    # --- 1. Dados que a IA lê -------------------------------------------------

    @api.get("/sales/daily", tags=["IA: dados"])
    def daily_sales(from_: date | None = Query(None, alias="from"), to: date | None = None,
                    cursor: str | None = None, limit: int = Query(1000, ge=1, le=5000)):
        """Vendas confirmadas por prato e dia. Repetir com `cursor=next_cursor` até este vir nulo.

        O histórico do dataset e os pedidos feitos na API vêm em linhas separadas, distinguidas
        por `data_origin`. O dia corrente vem como `partial`. Dias sem vendas não têm linha.
        """
        after = tuple((cursor or "||").split("|"))
        if len(after) != 3:
            raise DomainError(422, "invalid_cursor", "Cursor inválido.")
        start, end = from_.isoformat() if from_ else "", to.isoformat() if to else "9999"

        def work(tx):
            today = day_of(tx).isoformat()
            since = max(start, after[0])
            rows = tx.bulk(
                "day, dish_id, origin, quantity, transactions, revenue",
                "SELECT * FROM (SELECT sales_date AS day, dish_id, 'synthetic_demo' AS origin, quantity,"
                " 1 AS transactions, revenue_eur AS revenue FROM sales WHERE sales_date BETWEEN ? AND ?"
                " UNION ALL SELECT o.business_date, i.dish_id, 'api_orders', SUM(i.quantity),"
                " COUNT(DISTINCT o.order_id), ROUND(SUM(i.quantity * i.unit_price_eur), 2)"
                " FROM orders o JOIN order_items i USING (order_id)"
                " WHERE o.confirmed_at IS NOT NULL AND o.status != 'cancelled'"
                " AND o.business_date BETWEEN ? AND ? GROUP BY o.business_date, i.dish_id)"
                " WHERE (day, dish_id, origin) > (?, ?, ?) ORDER BY day, dish_id, origin LIMIT ?",
                since, end, since, end, *after, limit + 1)
            page = rows[:limit]
            items = [{
                "dish_id": r["dish_id"], "sales_date": r["day"], "quantity_sold": r["quantity"],
                "transaction_count": r["transactions"], "revenue_eur": r["revenue"],
                "series_id": f"SMARTREST:{r['dish_id']}", "data_origin": r["origin"],
                "dataset_id": "smartrest_synthetic_demo" if r["origin"] == "synthetic_demo" else "smartrest_api",
                "quality_flag": "partial" if r["origin"] == "api_orders" and r["day"] >= today else "complete",
            } for r in page]
            last = page[-1] if len(rows) > limit else None
            return listing(tx, "sales", items,
                           next_cursor=last and "|".join((last["day"], last["dish_id"], last["origin"])))
        return db.read(work)

    @api.get("/dishes", tags=["IA: dados"])
    def dishes():
        return db.read(lambda tx: listing(tx, "catalog", [
            {"dish_id": d["dish_id"], "name": d["name"], "category": d["category"],
             "price_eur": d["price_eur"], "kcal": d["kcal"], "allergens": allergens(d),
             "active": bool(d["enabled"])} for d in domain.dishes(tx).values()]))

    @api.get("/recipes", tags=["IA: dados"])
    def recipes(dish_id: list[str] = Query([])):
        """Todas as fichas técnicas, ou só as pedidas: `?dish_id=DISH001&dish_id=DISH002`."""
        return db.read(lambda tx: listing(tx, "catalog", [
            {"dish_id": dish, "recipe_version": 1, "lines": [
                {"ingredient_id": r["ingredient_id"], "quantity_per_serving": r["quantity"],
                 "unit": r["unit"]} for r in lines]}
            for dish, lines in domain.recipes(tx).items() if not dish_id or dish in dish_id]))

    @api.get("/ingredients", tags=["IA: dados"])
    def ingredients():
        return db.read(lambda tx: listing(tx, "catalog", [
            {"ingredient_id": i["ingredient_id"], "name": i["name"], "unit": i["unit"],
             "unit_cost_eur": i["unit_cost_eur"], "reorder_threshold": i["reorder_threshold"],
             "target_stock": i["target_stock"], "storage_type": i["storage_type"],
             "storage_id": storages(tx).get(i["storage_type"]), "allergens": allergens(i),
             "nutrition": nutrition(i)} for i in domain.ingredients(tx).values()]))

    @api.get("/events", tags=["IA: dados"])
    def events(after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000)):
        """O que mudou desde o evento `after`. Guardar `next_cursor` para a chamada seguinte.

        `truncated` diz que já foram apagados eventos posteriores a `after`: reler o estado todo.
        """
        def work(tx):
            rows = tx.all("SELECT * FROM events WHERE event_id > ? ORDER BY event_id LIMIT ?", after, limit)
            oldest = tx.value("SELECT MIN(event_id) FROM events")
            return {"restaurant_id": settings.restaurant_id,
                    "next_cursor": rows[-1]["event_id"] if rows else after,
                    "truncated": bool(oldest and after + 1 < oldest),
                    "items": [{**r, "data": json.loads(r["data"])} for r in rows]}
        return db.read(work)

    def config_view(tx) -> dict:
        return {"restaurant_id": settings.restaurant_id, **domain.state(tx, "config"), **domain.config(tx)}

    @api.get("/ai/config", tags=["IA: gestão"])
    def get_config():
        return db.read(config_view)

    @api.patch("/ai/config", tags=["IA: gestão"])
    def patch_config(body: ConfigPatch):
        """Muda só os campos enviados. Fica registado quem alterou e o valor anterior."""
        def work(tx):
            before = domain.config(tx)
            changes = {k: v for k, v in body.model_dump(exclude={"changed_by"}, exclude_none=True).items()
                       if v != before[k]}
            if changes:
                tx.all("UPDATE meta SET value = ? WHERE key = 'ai_config'", json.dumps({**before, **changes}))
                tx.forget("config", "demand")
                domain.bump(tx, "config")
                audit(tx, "config", body.changed_by, {
                    "before": {k: before[k] for k in changes}, "after": changes})
                domain.record(tx, settings, "config.changed", {"fields": sorted(changes)})
                tx.emit("menu.changed", {"cause": "config.changed"})
                domain.sync_alerts(tx, settings)
            return config_view(tx)
        return db.write(work)

    @api.get("/ai/audit", tags=["IA: gestão"])
    def audit_entries(limit: int = Query(100, ge=1, le=500)):
        """Quem alterou a configuração e o modelo ativo."""
        return db.read(lambda tx: listing(tx, "config", [
            {**r, "detail": json.loads(r["detail"])}
            for r in tx.all("SELECT * FROM audit_log ORDER BY audit_id DESC LIMIT ?", limit)]))

    # --- 2. Resultados que a IA publica -----------------------------------------

    def store_run(tx, kind: str, run_id: str, body, **columns) -> bool:
        """Regista a publicação. Devolve False se já existia, igual; falha se existia diferente."""
        known = tx.one("SELECT body_hash FROM ai_runs WHERE kind = ? AND run_id = ?", kind, run_id)
        if known:
            if known["body_hash"] != digest(body):
                raise DomainError(409, "run_conflict", "Este runId já foi usado com outro conteúdo.")
            return False
        values = {"kind": kind, "run_id": run_id, "body_hash": digest(body),
                  "business_date": day_of(tx).isoformat(), "generated_at": body.generated_at.isoformat(),
                  "received_at": now(), **columns}
        tx.all(f"INSERT INTO ai_runs ({', '.join(values)}) VALUES ({','.join('?' * len(values))})",
               *values.values())
        return True

    def check_dishes(tx, items: list) -> None:
        for item in items:
            need(domain.dishes(tx).get(item.dish_id), f"Prato {item.dish_id} não encontrado.")

    def published(tx, kind: str, run_id: str) -> dict:
        run = tx.one("SELECT run_id, model_version, forecast_run_id, inventory_version, business_date,"
                     " data_cutoff, generated_at, received_at FROM ai_runs WHERE kind = ? AND run_id = ?",
                     kind, run_id)
        return {k: v for k, v in run.items() if v is not None}

    @api.put("/ai/forecast-runs/{run_id}", status_code=201, tags=["IA: publicação"],
             responses={200: {"description": "Já tinha sido recebida; nada mudou."}})
    def put_forecasts(run_id: RunId, body: ForecastRunIn, response: Response):
        """Guarda de uma vez as previsões por prato. Repetir a chamada não duplica nada."""
        def work(tx):
            check_dishes(tx, body.forecasts)
            no_repeats([(f.dish_id, f.forecast_for) for f in body.forecasts])
            if not store_run(tx, "forecast", run_id, body, model_version=body.model_version,
                             data_cutoff=body.data_cutoff.isoformat()):
                response.status_code = 200
            else:
                tx.all("INSERT INTO forecasts SELECT ?, json_extract(value, '$[0]'), json_extract(value, '$[1]'),"
                       " json_extract(value, '$[2]'), json_extract(value, '$[3]') FROM json_each(?)", run_id,
                       json.dumps([[f.dish_id, f.forecast_for.isoformat(), f.horizon_days, f.predicted_servings]
                                   for f in body.forecasts]))
                tx.forget("forecast_run", "demand")
                domain.bump(tx, "ai")
                tx.emit("menu.changed", {"cause": "forecast"})
                domain.sync_alerts(tx, settings)
            return {**published(tx, "forecast", run_id), "stored": len(body.forecasts)}
        return db.write(work)

    @api.put("/ai/decision-runs/{run_id}", status_code=201, tags=["IA: publicação"],
             responses={200: {"description": "Já tinha sido recebida; nada mudou."},
                        409: {"description": "`stale_inventory`: o stock mudou entretanto; recalcular."}})
    def put_decisions(run_id: RunId, body: DecisionRunIn, response: Response):
        """Guarda pontuações, elegibilidade, motivos e alertas calculados sobre uma versão do stock."""
        def work(tx):
            check_dishes(tx, body.recommendations)
            no_repeats([r.dish_id for r in body.recommendations])
            if body.forecast_run_id and not tx.one(
                    "SELECT 1 FROM ai_runs WHERE kind = 'forecast' AND run_id = ?", body.forecast_run_id):
                raise DomainError(422, "unknown_forecast_run", "O forecast_run_id não foi publicado.")
            if not store_run(tx, "decision", run_id, body, inventory_version=body.inventory_version,
                             forecast_run_id=body.forecast_run_id,
                             # Sem previsões associadas, a decisão pertence ao modelo que estava ativo.
                             model_version=None if body.forecast_run_id else domain.active_model(tx)):
                response.status_code = 200
                return {**published(tx, "decision", run_id), "stored": len(body.recommendations)}
            current = domain.state(tx, "inventory")["version"]
            if body.inventory_version != current:
                raise DomainError(409, "stale_inventory", "O stock mudou desde que a decisão foi calculada.",
                                  inventory_version=body.inventory_version, current_version=current)
            tx.all("INSERT INTO menu_recommendations SELECT ?, json_extract(value, '$[0]'),"
                   " json_extract(value, '$[1]'), json_extract(value, '$[2]'), json_extract(value, '$[3]'),"
                   " json_extract(value, '$[4]'), json_extract(value, '$[5]') FROM json_each(?)", run_id,
                   json.dumps([[r.dish_id, int(r.eligible), r.score, json.dumps(r.reasons, ensure_ascii=False),
                                None if r.is_featured is None else int(r.is_featured), r.recommendation_type]
                               for r in body.recommendations]))
            tx.forget("decision")
            store_alerts(tx, body.alerts)
            domain.bump(tx, "ai")
            tx.emit("menu.changed", {"cause": "ai", "run_id": run_id})
            return {**published(tx, "decision", run_id), "stored": len(body.recommendations)}
        return db.write(work)

    def store_alerts(tx, alerts: list) -> None:
        """Os alertas da IA são os da última decisão. Os que o backend já abriu não se repetem."""
        active = {r["alert_key"]: r for r in tx.all("SELECT * FROM alerts WHERE resolved_at IS NULL")}
        wanted = {}
        for a in alerts:
            if a.ingredient_id:
                need(domain.ingredients(tx).get(a.ingredient_id), f"Ingrediente {a.ingredient_id} não encontrado.")
            if a.batch_id:
                domain.batch(tx, a.batch_id)
            if a.storage_id:
                twin.fridge(tx, a.storage_id)
            key = f"{a.type}:{a.batch_id or a.ingredient_id or a.storage_id}"
            if key not in active:
                wanted[f"ai:{key}"] = a
        stamp = now()
        for key, row in active.items():
            if row["source"] == "ai" and key not in wanted:
                tx.all("UPDATE alerts SET resolved_at = ? WHERE alert_id = ?", stamp, row["alert_id"])
                tx.emit("alert.resolved", {**row, "resolved_at": stamp})
        for key, a in wanted.items():
            if key in active:
                tx.all("UPDATE alerts SET severity = ?, reason = ? WHERE alert_id = ?",
                       a.severity, a.reason, active[key]["alert_id"])
            else:
                tx.emit("alert.opened", tx.one(
                    "INSERT INTO alerts (source, alert_key, type, severity, ingredient_id, batch_id,"
                    " storage_id, reason, observed_at) VALUES ('ai',?,?,?,?,?,?,?,?) RETURNING *",
                    key, a.type, a.severity, a.ingredient_id, a.batch_id, a.storage_id, a.reason, stamp))

    @api.post("/ai/model-versions", status_code=201, tags=["IA: publicação"])
    def post_model(body: ModelVersionIn, response: Response):
        """Regista uma versão treinada. Não a ativa."""
        def work(tx):
            known = tx.one("SELECT body_hash FROM model_versions WHERE model_version = ?", body.model_version)
            if known and known["body_hash"] != digest(body):
                raise DomainError(409, "model_exists", "Esta versão já está registada com outros dados.")
            if known:
                response.status_code = 200
            else:
                m = body.metrics
                tx.all("INSERT INTO model_versions VALUES (?,?,?,?,?,?,?,?,?,?,?)", body.model_version,
                       digest(body), body.algorithm, body.artifact_uri, m.mae, m.rmse, m.wape,
                       body.trained_at.isoformat(), body.data_cutoff.isoformat(), body.training_run_id, now())
                domain.bump(tx, "ai")
            return model(tx, body.model_version)
        return db.write(work)

    def models(tx) -> list[dict]:
        active = domain.active_model(tx)
        return [{"model_version": m["model_version"], "active": m["model_version"] == active,
                 "algorithm": m["algorithm"], "artifact_uri": m["artifact_uri"],
                 "metrics": {k: m[k] for k in ("mae", "rmse", "wape")}, "trained_at": m["trained_at"],
                 "data_cutoff": m["data_cutoff"], "training_run_id": m["training_run_id"],
                 "registered_at": m["registered_at"]}
                for m in tx.all("SELECT * FROM model_versions ORDER BY registered_at DESC, model_version")]

    def model(tx, version: str) -> dict:
        return need(next((m for m in models(tx) if m["model_version"] == version), None),
                    "Versão do modelo não encontrada.")

    @api.put("/ai/model-versions/active", tags=["IA: publicação"])
    def activate_model(body: ActiveModelIn):
        """Escolhe o modelo em uso, incluindo voltar a um anterior.

        A partir daqui só contam as previsões e decisões deste modelo.
        """
        def work(tx):
            model(tx, body.model_version)
            before = domain.active_model(tx)
            if before != body.model_version:
                tx.all("INSERT OR REPLACE INTO meta (key, value) VALUES ('active_model', ?)", body.model_version)
                tx.forget("forecast_run", "demand", "decision")
                domain.bump(tx, "ai")
                audit(tx, "active_model", body.changed_by, {"before": before, "after": body.model_version})
                domain.record(tx, settings, "model.activated", {"model_version": body.model_version})
                tx.emit("menu.changed", {"cause": "model.activated"})
                domain.sync_alerts(tx, settings)
            return model(tx, body.model_version)
        return db.write(work)

    # --- 3. Consultas -------------------------------------------------------------

    @api.get("/menu", tags=["menu"])
    def menu(request: Request):
        """Igual a `/api/menu`."""
        return db.read(lambda tx: menu_view(tx, settings, str(request.base_url)))

    @api.get("/ai/forecasts", tags=["IA: consultas"])
    def get_forecasts(date_: date | None = Query(None, alias="date"), horizon: int | None = Query(None, ge=1),
                      dish_id: str | None = None):
        """Procura prevista e ingredientes necessários para a servir."""
        def work(tx):
            day, names = day_of(tx), domain.ingredients(tx)
            items = [f for f in domain.forecast(tx, day)
                     if (date_ is None or f["forecast_for"] == date_.isoformat())
                     and (horizon is None or f["horizon_days"] == horizon) and dish_id in (None, f["dish_id"])]
            stock = domain.usable_stock(tx, day)
            needs = []
            for ing, needed in sorted(domain.demand_of(tx, items).items()):
                have = stock[ing]["stock"] if ing in stock else 0
                needs.append({"ingredient_id": ing, "name": names[ing]["name"], "unit": names[ing]["unit"],
                              "needed": round(needed, 1), "usable_stock": round(have, 1),
                              "shortfall": round(max(0, needed - have), 1)})
            return listing(tx, "ai", items, ingredient_needs=needs)
        return db.read(work)

    @api.get("/ai/recommendations", tags=["IA: consultas"])
    def get_recommendations():
        """Pontuação e explicação da posição de cada prato.

        `terms` são os termos E, Q e M do índice Si, só quando é o backend a calcular.
        """
        def work(tx):
            day = day_of(tx)
            run, version = domain.decision(tx, day), domain.state(tx, "inventory")["version"]
            items = [{**r, "name": domain.dishes(tx)[r["dish_id"]]["name"]}
                     for r in domain.recommendations(tx, day)]
            return listing(tx, "ai", items, source="ai" if run else "baseline", inventory_version=version,
                           decision=run and {
                               "run_id": run["run_id"], "forecast_run_id": run["forecast_run_id"],
                               "inventory_version": run["inventory_version"],
                               "generated_at": run["generated_at"],
                               "is_stale": run["inventory_version"] != version})
        return db.read(work)

    @api.get("/ai/model-versions", tags=["IA: consultas"])
    def get_models():
        return db.read(lambda tx: listing(tx, "ai", models(tx), active_version=domain.active_model(tx)))

    # --- 4. Treino e simulações -----------------------------------------------------

    def job_view(row: dict) -> dict:
        return {**{k: v for k, v in row.items() if k not in ("seq", "kind")},
                "parameters": json.loads(row["parameters"]),
                "result": row["result"] and json.loads(row["result"])}

    def job_routes(path: str, kind: str, result_type) -> None:
        """O backend guarda os pedidos; quem os executa é o módulo de IA, noutro computador."""
        def job(tx, run_id: str) -> dict:
            return need(tx.one("SELECT * FROM ai_jobs WHERE kind = ? AND run_id = ?", kind, run_id),
                        "Execução não encontrada.")

        @api.post(path, status_code=202, tags=["IA: gestão"], name=f"request_{kind}")
        def request_job(body: JobIn):
            """Fica em `queued` até o módulo de IA a executar. Com `run_id`, repetir não duplica."""
            def work(tx):
                run_id = body.run_id or f"{kind}-{uuid.uuid4().hex[:12]}"
                if not tx.one("SELECT 1 FROM ai_jobs WHERE kind = ? AND run_id = ?", kind, run_id):
                    tx.all("INSERT INTO ai_jobs (kind, run_id, status, requested_by, reason, parameters,"
                           " requested_at) VALUES (?,?,'queued',?,?,?,?)", kind, run_id, body.requested_by,
                           body.reason, json.dumps(body.parameters, ensure_ascii=False), now())
                    domain.record(tx, settings, f"{kind}.requested", {"run_id": run_id})
                return job_view(job(tx, run_id))
            return db.write(work)

        @api.get(path, tags=["IA: gestão"], name=f"list_{kind}")
        def list_jobs(status: Literal["queued", "running", "succeeded", "failed"] | None = None,
                      limit: int = Query(50, ge=1, le=500)):
            """`?status=queued` dá ao módulo de IA o que falta executar."""
            return db.read(lambda tx: listing(tx, "ai", [job_view(r) for r in tx.all(
                "SELECT * FROM ai_jobs WHERE kind = ? AND (? IS NULL OR status = ?) ORDER BY seq DESC LIMIT ?",
                kind, status, status, limit)]))

        @api.get(path + "/{run_id}", tags=["IA: gestão"], name=f"get_{kind}")
        def get_job(run_id: RunId):
            return db.read(lambda tx: job_view(job(tx, run_id)))

        def patch_job(run_id: RunId, body):
            """O módulo de IA indica que começou, acabou (com `result`) ou falhou (com `error`)."""
            def work(tx):
                row = job(tx, run_id)
                result = body.result and body.result.model_dump_json()
                if (row["status"], row["result"], row["error"]) == (body.status, result, body.error):
                    return job_view(row)
                if body.status not in JOB_STEPS[row["status"]]:
                    raise DomainError(409, "invalid_transition",
                                      f"Uma execução {row['status']} não pode passar a {body.status}.")
                tx.all("UPDATE ai_jobs SET status = ?, result = ?, error = ?, started_at = COALESCE(started_at, ?),"
                       " finished_at = ? WHERE seq = ?", body.status, result, body.error, now(),
                       None if body.status == "running" else now(), row["seq"])
                return job_view(job(tx, run_id))
            return db.write(work)

        patch_job.__annotations__["body"] = JobPatch[result_type]
        api.patch(path + "/{run_id}", tags=["IA: gestão"], name=f"update_{kind}")(patch_job)

    job_routes("/ai/training-runs", "training", TrainingResult)
    job_routes("/ai/simulations", "simulation", SimulationResult)
    return api
