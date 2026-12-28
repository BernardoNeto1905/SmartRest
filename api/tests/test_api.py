import json
import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import RLock
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from smartrest import domain, twin
from smartrest.app import create_app
from smartrest.config import Settings
from smartrest.db import Db, initialise
from smartrest.seed_data import SEED
from tools import build_seed

KEY = "chave-de-teste"
V1 = "/api/v1/restaurants/smartrest"
DISH = "DISH001"  # Bruschetta


class LocalDb(Db):
    """O mesmo SQL sobre o sqlite3 do Python, um pedido de cada vez como no Durable Object."""

    def __init__(self):
        super().__init__(lambda events: self.published.extend(events))
        self.published, self.lock = [], RLock()
        self.con = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.con.execute("PRAGMA foreign_keys = ON")

    def run(self, sql, params):
        cursor = self.con.execute(sql, params)
        return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor.fetchall()]

    def transaction(self, work):
        self.con.execute("BEGIN")
        try:
            result = work()
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")
        return result

    def read(self, work):
        with self.lock:
            return super().read(work)

    def write(self, work):
        with self.lock:
            return super().write(work)


@contextmanager
def make_client(simulator=False, **options):
    db, settings, traces = LocalDb(), Settings(api_key=KEY, simulator=simulator, **options), []
    initialise(db, settings)
    db.write(lambda tx: domain.new_day(tx, settings))
    db.published.clear()
    with TestClient(create_app(db, settings, traces.append),
                    headers={"Authorization": f"Bearer {KEY}"}) as client:
        client.db, client.settings, client.traces = db, settings, traces
        yield client


@pytest.fixture
def client():
    with make_client() as c:
        yield c


def order(client, dish=DISH, quantity=1, confirm=True, table=1):
    return client.post(f"{V1}/orders", json={
        "table_id": table, "confirm": confirm, "items": [{"dish_id": dish, "quantity": quantity}]})


def items(client, path):
    r = client.get(path if path.startswith("/api") else f"{V1}/{path}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def usable(client):
    return {i["ingredient_id"]: i["usable_stock_quantity"] for i in items(client, "/api/inventory")}


def heat(client, fridge="FRIDGE-FRESCO", temperature=12.0, times=1):
    for _ in range(times):
        r = client.post(f"{V1}/storage/readings", json={
            "storage_id": fridge, "temperature_c": temperature, "humidity_pct": 80})
        assert r.status_code == 201


def deliver_expiring(client):
    return client.post(f"{V1}/inventory/batches", json={
        "ingredient_id": "ING001", "quantity": 5, "expiry_date": "2026-12-04"}).json()["batch_id"]


def test_dataset_is_loaded(client):
    assert client.get("/api/health").json()["business_date"] == "2026-12-02"
    assert len(items(client, "/api/menu")) == 80
    assert len(items(client, "/api/inventory")) == 113
    assert len(items(client, "inventory/batches")) == 226
    history = client.get(f"{V1}/dashboard/sales?days=90").json()["history"]
    assert len(history) == 90


def test_menu_is_ranked_and_score_matches_formula(client):
    ranked = items(client, "ai/recommendations")
    scores = [d["score"] for d in ranked if d["available"]]
    assert scores == sorted(scores, reverse=True) and len(scores) == 80
    for d in ranked:
        t = d["terms"]
        assert all(0 <= t[k] <= 1 for k in "EQM")
        assert d["score"] == pytest.approx(0.4 * t["E"] + 0.3 * t["Q"] + 0.3 * t["M"], abs=2e-4)
    menu = client.get("/api/menu").json()
    assert [d["id"] for d in menu["items"]] == [d["dish_id"] for d in ranked]
    assert menu["recommendation_source"] == "baseline" and menu == client.get(f"{V1}/menu").json()


def test_menu_has_what_the_ar_client_needs_and_no_internal_data(client):
    menu = items(client, "/api/menu")
    assert [d["priority"] for d in menu] == list(range(1, 81))
    assert [d["is_featured"] for d in menu] == [True] * 6 + [False] * 74
    assert {d["recommendation_type"] for d in menu} == {"special", "popular", "normal"}
    dish = client.get(f"/api/dishes/{DISH}").json()
    assert dish["calories"] == 784 and dish["allergens"] == ["glúten"] and dish["model3D"].endswith(".glb")
    assert dish["ingredients"][0]["nutrition"]["kcal_100g"] > 0
    ingredients = items(client, "/api/ingredients")
    assert len(ingredients) == 113 and sum(i["nutrition"] is None for i in ingredients) == 6
    for path in ("/api/menu", f"/api/dishes/{DISH}", "/api/ingredients", "/api/inventory",
                 f"/api/dishes/{DISH}/alternatives", f"{V1}/menu"):
        text = client.get(path).text
        assert not any(word in text for word in ("cost", "batch", "supplier", "score", "expiry")), path
    assert client.get("/api/dishes/NOPE").status_code == 404


def test_alternatives_are_managed_in_the_database(client):
    path = f"/api/dishes/{DISH}/alternatives"
    recipe = items(client, path)
    assert recipe and all(i["alternatives"] == [] for i in recipe)
    ing = recipe[0]["id"]
    body = [{"ingredient_id": ing, "alternative_id": "ING001", "quantity": 50}]
    assert client.put(path, json=body).status_code == 200
    assert items(client, path)[0]["alternatives"][0]["name"] == "Abacate"
    for wrong in ({"ingredient_id": "ING001", "alternative_id": "ING002", "quantity": 1},
                  {"ingredient_id": ing, "alternative_id": recipe[1]["id"], "quantity": 1}):
        assert client.put(path, json=[wrong]).status_code == 422
    assert len(items(client, path)[0]["alternatives"]) == 1


def test_confirming_consumes_recipe_and_cancelling_restores(client):
    recipe = client.get(f"/api/dishes/{DISH}").json()["ingredients"]
    before = usable(client)
    pending = order(client, confirm=False, quantity=2).json()
    assert usable(client) == before
    oid = pending["order_id"]
    assert client.patch(f"{V1}/orders/{oid}", json={"status": "confirmed"}).status_code == 200
    after = usable(client)
    for line in recipe:
        assert before[line["id"]] - after[line["id"]] == pytest.approx(2 * line["quantity"], abs=0.01)
    assert client.post(f"{V1}/orders/{oid}/items", json=[{"dish_id": DISH}]).status_code == 409
    client.patch(f"{V1}/orders/{oid}", json={"status": "cancelled"})
    assert usable(client) == pytest.approx(before)
    assert client.get(f"{V1}/tables/1").json()["status"] == "free"


def test_fefo_uses_earliest_expiry_first(client):
    ing = client.get(f"/api/dishes/{DISH}").json()["ingredients"][0]["id"]
    first, second = items(client, f"inventory/batches?ingredient_id={ing}")
    order(client, quantity=1)
    now_first, now_second = items(client, f"inventory/batches?ingredient_id={ing}")
    assert now_first["quantity_remaining"] < first["quantity_remaining"]
    assert now_second["quantity_remaining"] == second["quantity_remaining"]


def test_insufficient_stock_changes_nothing(client):
    before = usable(client)
    r = order(client, quantity=50)
    assert r.status_code == 409 and r.json()["error"] == "insufficient_stock" and r.json()["missing"]
    assert usable(client) == before
    assert items(client, "orders") == []


def test_order_lifecycle_rejects_invalid_jump(client):
    oid = order(client).json()["order_id"]
    assert client.patch(f"{V1}/orders/{oid}", json={"status": "paid"}).status_code == 409
    for status in ("preparing", "ready", "delivered", "paid"):
        assert client.patch(f"{V1}/orders/{oid}", json={"status": status}).status_code == 200
    summary = client.get(f"{V1}/dashboard/summary").json()
    assert summary["orders"]["revenue_today_eur"] == 6.5


def test_concurrent_orders_never_oversell(client):
    """Protocolo 3 do artigo: 100 pedidos concorrentes sem condições de corrida."""
    dish = client.get(f"/api/dishes/{DISH}").json()
    before = usable(client)
    with ThreadPoolExecutor(20) as pool:
        codes = [r.status_code for r in pool.map(lambda n: order(client, table=n % 12 + 1), range(100))]
    sold = codes.count(201)
    assert sold == dish["available_servings"] and codes.count(409) == 100 - sold
    after = usable(client)
    for line in dish["ingredients"]:
        assert before[line["id"]] - after[line["id"]] == pytest.approx(sold * line["quantity"], abs=0.05)
    assert not client.get(f"/api/dishes/{DISH}").json()["available"]


def test_overheating_quarantines_batches_until_release(client):
    heat(client, times=2)
    assert client.get(f"/api/dishes/{DISH}").json()["available"]
    heat(client)
    dish = client.get(f"/api/dishes/{DISH}").json()
    assert not dish["available"] and dish["available_servings"] == 0
    why = next(r for r in items(client, "ai/recommendations") if r["dish_id"] == DISH)
    assert why["score"] is None and any(r.startswith("thermal_quarantine:") for r in why["reasons"])
    assert order(client).status_code == 409
    types = {a["type"] for a in items(client, "alerts?severity=critical")}
    assert {"temperature_critical", "thermal_quarantine"} <= types
    assert client.post(f"{V1}/twin/fridges/FRIDGE-FRESCO/release").status_code == 409
    heat(client, temperature=3.0)
    assert client.post(f"{V1}/twin/fridges/FRIDGE-FRESCO/release").status_code == 200
    assert client.get(f"/api/dishes/{DISH}").json()["available"]
    assert items(client, "alerts?severity=critical") == []


def test_expired_stock_is_unusable_and_can_be_discarded():
    with make_client(today="2026-12-27") as client:
        expired = items(client, "alerts?type=expired")
        assert len(expired) == 118  # mesmo número da auditoria do módulo de IA
        batch = expired[0]["batch_id"]
        assert client.post(f"{V1}/inventory/batches/{batch}/discard", json={"reason": "expired"}).status_code == 200
        assert len(items(client, "alerts?type=expired")) == 117
        assert client.get(f"{V1}/dashboard/summary").json()["stock"]["waste_today_eur"] > 0


def test_received_batch_restocks(client):
    ing = client.get(f"/api/dishes/{DISH}").json()["ingredients"][0]["id"]
    before = usable(client)[ing]
    r = client.post(f"{V1}/inventory/batches", json={"ingredient_id": ing, "quantity": 500, "expiry_date": "2026-12-20"})
    assert r.status_code == 201 and usable(client)[ing] == pytest.approx(before + 500)
    r = client.post(f"{V1}/inventory/batches", json={"ingredient_id": ing, "quantity": 5, "expiry_date": "2026-01-01"})
    assert r.status_code == 422


def forecast_run(client, run="f1", model="lstm-1", servings=42, dish=DISH, **extra):
    return client.put(f"{V1}/ai/forecast-runs/{run}", json={
        "model_version": model, "generated_at": "2026-12-02T20:00:00Z", "data_cutoff": "2026-12-02",
        "forecasts": [{"dish_id": dish, "forecast_for": "2026-12-03", "horizon_days": 1,
                       "predicted_servings": servings}], **extra})


def stock_version(client):
    return client.get(f"{V1}/inventory/batches").json()["version"]


def decide(client, run="d1", version=None, alerts=(), recommendations=None, **extra):
    return client.put(f"{V1}/ai/decision-runs/{run}", json={
        "inventory_version": version or stock_version(client), "generated_at": "2026-12-02T20:01:00Z",
        "recommendations": recommendations or [
            {"dish_id": DISH, "eligible": False, "reasons": ["regra da casa"]},
            {"dish_id": "DISH050", "eligible": True, "score": 0.9, "is_featured": True, "reasons": ["procura"]},
            {"dish_id": "DISH040", "eligible": True, "score": 0.5, "recommendation_type": "seasonal"}],
        "alerts": list(alerts), **extra})


def register(client, version, **extra):
    return client.post(f"{V1}/ai/model-versions", json={
        "model_version": version, "artifact_uri": f"ai/models/{version}.pkl", "data_cutoff": "2026-12-02",
        "trained_at": "2026-12-02T19:00:00Z", "metrics": {"mae": 1.2, "rmse": 1.9, "wape": 0.31}, **extra})


def activate(client, version):
    return client.put(f"{V1}/ai/model-versions/active", json={"model_version": version, "changed_by": "teste"})


def test_forecast_runs_replace_the_baseline_and_are_idempotent(client):
    assert {f["model_version"] for f in items(client, "ai/forecasts")} == {"baseline-sma7"}
    assert forecast_run(client).status_code == 201
    assert forecast_run(client).status_code == 200
    assert forecast_run(client, servings=1).json()["error"] == "run_conflict"
    assert forecast_run(client, "f2", dish="NOPE").status_code == 404
    assert forecast_run(client, "f2", unknown=1).status_code == 422
    first, second, _ = items(client, f"ai/forecasts?dish_id={DISH}")
    assert first["predicted_servings"] == 42 and first["forecast_run_id"] == "f1"
    assert second["model_version"] == "baseline-sma7"
    r = client.get(f"{V1}/ai/forecasts?date=2026-12-03&horizon=1&dish_id={DISH}").json()
    line = client.get(f"/api/dishes/{DISH}").json()["ingredients"][0]
    need = next(n for n in r["ingredient_needs"] if n["ingredient_id"] == line["id"])
    assert len(r["items"]) == 1 and need["needed"] == pytest.approx(42 * line["quantity"], abs=0.1)
    assert need["shortfall"] == pytest.approx(max(0, need["needed"] - need["usable_stock"]), abs=0.2)


def test_decisions_drive_the_menu_and_reject_stale_stock(client):
    old = stock_version(client)
    order(client)
    r = decide(client, version=old)
    assert r.status_code == 409 and r.json()["current_version"] == stock_version(client) > old
    assert client.get("/api/menu").json()["recommendation_source"] == "baseline"
    assert decide(client).status_code == 201
    menu = client.get("/api/menu").json()
    assert menu["recommendation_source"] == "ai"
    assert [d["id"] for d in menu["items"][:2]] == ["DISH050", "DISH040"]
    assert menu["items"][0]["recommendation_type"] == "special" and menu["items"][0]["is_featured"]
    assert menu["items"][1]["recommendation_type"] == "seasonal"
    assert sum(d["is_featured"] for d in menu["items"]) == 1
    assert menu["items"][-1]["id"] == DISH and not menu["items"][-1]["available"]
    # Depois de um pedido a decisão continua a valer, mas fica marcada, e a repetição não é recusada.
    version = client.get(f"{V1}/ai/recommendations").json()["decision"]["inventory_version"]
    order(client, dish="DISH002")
    recommendations = client.get(f"{V1}/ai/recommendations").json()
    assert recommendations["decision"]["is_stale"] and recommendations["items"][0]["reasons"][0] == "procura"
    assert decide(client, version=version).status_code == 200


def test_stock_overrides_an_ai_decision(client):
    assert decide(client, recommendations=[{"dish_id": DISH, "eligible": True, "score": 9}]).status_code == 201
    assert items(client, "/api/menu")[0]["id"] == DISH
    heat(client, times=3)
    dish = client.get(f"/api/dishes/{DISH}").json()
    assert not dish["available"] and not dish["is_featured"] and dish["available_servings"] == 0


def test_ai_alerts_follow_the_last_decision(client):
    alert = {"type": "purchase_needed", "severity": "warning", "ingredient_id": "ING001", "reason": "Faltam 3 kg."}
    decide(client, alerts=[alert])
    decide(client, "d2", alerts=[{**alert, "severity": "critical"}])
    mine = [a for a in items(client, "alerts") if a["source"] == "ai"]
    assert [a["severity"] for a in mine] == ["critical"]
    order(client)  # a avaliação do backend não fecha os alertas da IA
    assert any(a["source"] == "ai" for a in items(client, "alerts"))
    batch = deliver_expiring(client)
    assert [a["batch_id"] for a in items(client, "alerts?type=expiring")] == [batch]
    decide(client, "d3", alerts=[{"type": "expiring", "severity": "warning", "batch_id": batch,
                                  "reason": "repetido"}])
    assert not any(a["source"] == "ai" for a in items(client, "alerts"))
    assert decide(client, "d4", alerts=[{"type": "x", "severity": "info", "reason": "sem alvo"}]).status_code == 422


def test_activating_a_model_selects_its_runs_and_allows_rollback(client):
    assert activate(client, "a").status_code == 404
    assert register(client, "a").status_code == 201 and register(client, "a").status_code == 200
    assert register(client, "a", artifact_uri="outro").status_code == 409
    register(client, "b")
    models = client.get(f"{V1}/ai/model-versions").json()
    assert models["active_version"] is None and len(models["items"]) == 2
    forecast_run(client, "fa", "a", 10)
    forecast_run(client, "fb", "b", 20)
    decide(client, "da", forecast_run_id="fa")

    def current():
        return (items(client, f"ai/forecasts?dish_id={DISH}")[0]["predicted_servings"],
                client.get(f"{V1}/ai/recommendations").json()["source"])

    assert current() == (20, "ai")
    assert activate(client, "b").json()["active"] and current() == (20, "baseline")
    activate(client, "a")
    assert current() == (10, "ai")
    assert items(client, "ai/audit")[0]["detail"] == {"before": "b", "after": "a"}
    assert decide(client, "dx", forecast_run_id="nope").status_code == 422


def test_config_changes_are_partial_and_audited(client):
    before = client.get(f"{V1}/ai/config").json()
    r = client.patch(f"{V1}/ai/config", json={
        "changed_by": "gestor", "weights": {"w1": 0, "w2": 0, "w3": 1}, "featured_count": 2})
    assert r.json()["version"] == before["version"] + 1 and r.json()["expiring_days"] == 3
    assert items(client, "ai/recommendations")[0]["terms"]["M"] == 1
    assert sum(d["is_featured"] for d in items(client, "/api/menu")) == 2
    entry = items(client, "ai/audit")[0]
    assert entry["changed_by"] == "gestor" and entry["detail"]["before"]["featured_count"] == 6
    assert client.patch(f"{V1}/ai/config", json={"featured_count": 1}).status_code == 422
    deliver_expiring(client)
    assert len(items(client, "alerts?type=expiring")) == 1
    client.patch(f"{V1}/ai/config", json={"changed_by": "gestor", "expiring_days": 1})
    assert items(client, "alerts?type=expiring") == []


def test_daily_sales_are_paginated_and_keep_their_origin(client):
    order(client, quantity=2)
    order(client, quantity=1)
    cancelled = order(client, dish="DISH002").json()["order_id"]
    client.patch(f"{V1}/orders/{cancelled}", json={"status": "cancelled"})
    order(client, dish="DISH003", confirm=False)
    seen, cursor = [], ""
    while cursor is not None:
        page = client.get(f"{V1}/sales/daily", params={"from": "2026-12-01", "limit": 50, "cursor": cursor}).json()
        seen += page["items"]
        cursor = page["next_cursor"]
    assert len(seen) == 161 == len({(s["sales_date"], s["dish_id"], s["data_origin"]) for s in seen})
    mine, = [s for s in seen if s["data_origin"] == "api_orders"]
    assert (mine["dish_id"], mine["quantity_sold"], mine["transaction_count"]) == (DISH, 3, 2)
    assert mine["quality_flag"] == "partial"
    assert len(items(client, "sales/daily?from=2026-11-30&to=2026-11-30")) == 80
    assert client.get(f"{V1}/sales/daily?cursor=x").status_code == 422


def test_reads_for_the_ai_have_versions(client):
    for path in ("sales/daily", "dishes", "recipes", "ingredients", "inventory/batches", "storage/state"):
        r = client.get(f"{V1}/{path}").json()
        assert r["version"] >= 1 and r["updated_at"] and r["items"], path
    assert len(items(client, "recipes")) == 80
    assert [r["dish_id"] for r in items(client, "recipes?dish_id=DISH001&dish_id=DISH002")] == ["DISH001", "DISH002"]
    assert items(client, "ingredients")[0]["unit_cost_eur"] > 0
    heat(client, times=3)
    fresh = next(s for s in items(client, "storage/state") if s["storage_id"] == "FRIDGE-FRESCO")
    held = [b["batch_id"] for b in items(client, "inventory/batches?storage_id=FRIDGE-FRESCO")
            if b["thermal_status"] == "quarantined"]
    assert sorted(held) == fresh["affected_batches"] and len(held) == 74
    assert client.get("/api/v1/restaurants/outro/dishes").status_code == 404


def test_confirm_is_idempotent_and_the_ai_reads_the_events(client):
    oid = order(client, confirm=False).json()["order_id"]
    cursor = client.get(f"{V1}/events").json()["next_cursor"]
    assert client.post(f"{V1}/orders/{oid}/confirm").json()["status"] == "confirmed"
    after = usable(client)
    assert client.post(f"{V1}/orders/{oid}/confirm").status_code == 200 and usable(client) == after
    batch = {"batch_id": "ENTREGA-1", "ingredient_id": "ING001", "quantity": 500, "expiry_date": "2026-12-20"}
    for _ in range(2):
        assert client.post(f"{V1}/inventory/batches", json=batch).status_code == 201
    heat(client)
    page = client.get(f"{V1}/events?after={cursor}").json()
    assert [e["type"] for e in page["items"]] == ["order.confirmed", "batch.received", "storage.alert"]
    assert page["items"][0]["data"]["items"] == [{"dish_id": DISH, "quantity": 1}]
    assert page["items"][1]["data"]["inventory_version"] == stock_version(client)
    assert client.get(f"{V1}/events?after={page['next_cursor']}").json()["items"] == []


def test_events_history_is_limited():
    with make_client(events_keep=2) as client:
        for _ in range(4):
            order(client)
        r = client.get(f"{V1}/events").json()
        assert len(r["items"]) == 2 and r["truncated"]
        assert not client.get(f"{V1}/events?after={r['items'][0]['event_id'] - 1}").json()["truncated"]


@pytest.mark.parametrize("path, result", [
    ("training-runs", {"mae": 1, "rmse": 2, "wape": 0.3, "model_version": "a"}),
    ("simulations", {k: {"stockouts": 1, "expired_mass_g": 10, "expired_cost_eur": 2}
                     for k in ("fixed_restock", "assisted")})])
def test_jobs_wait_for_the_ai_module(client, path, result):
    url = f"{V1}/ai/{path}"
    body = {"run_id": "semana-49", "requested_by": "gestor", "reason": "scheduled", "parameters": {"seed": 1}}
    assert client.post(url, json=body).status_code == 202 and client.post(url, json=body).status_code == 202
    assert [j["run_id"] for j in items(client, f"ai/{path}?status=queued")] == ["semana-49"]
    job = f"{url}/semana-49"
    assert client.patch(job, json={"status": "succeeded", "result": result}).status_code == 409
    assert client.patch(job, json={"status": "running"}).json()["started_at"]
    assert client.patch(job, json={"status": "succeeded"}).status_code == 422
    for _ in range(2):
        assert client.patch(job, json={"status": "succeeded", "result": result}).status_code == 200
    done = client.get(job).json()
    assert done["result"] == result and done["finished_at"] and done["parameters"] == {"seed": 1}
    assert client.get(f"{url}/outro").status_code == 404


def test_events_are_published_only_after_commit(client):
    assert order(client, quantity=50).status_code == 409
    assert client.db.published == []
    order(client)
    names = [name for name, _ in client.db.published]
    assert names[:4] == ["order.created", "table.updated", "inventory.changed", "menu.changed"]
    assert client.db.published[0][1]["status"] == "confirmed"
    heat(client)
    opened = [data["type"] for name, data in client.db.published if name == "alert.opened"]
    assert "temperature_critical" in opened


def test_simulator_is_stable_and_door_open_reaches_critical():
    with make_client(simulator=True) as client:
        rng = random.Random(1)

        def run(n):
            for _ in range(n):
                active = twin.tick(client.db, client.settings, rng)
            return active, client.get(f"{V1}/twin/fridges/FRIDGE-FRESCO").json()

        run(200)
        readings = items(client, "twin/fridges/FRIDGE-FRESCO/telemetry")
        assert {r["status"] for r in readings} == {"normal"} and len(readings) == 200
        assert client.post(f"{V1}/twin/fridges/FRIDGE-FRESCO/anomaly",
                           json={"type": "door_open", "minutes": 30}).status_code == 200
        active, fridge = run(29)
        assert active and fridge["status"] == "critical"
        active, fridge = run(60)
        assert not active and fridge["status"] == "normal" and fridge["anomaly"] is None
        assert fridge["batches_quarantined"] == fridge["batches"] == 74


def test_telemetry_history_is_limited():
    with make_client(telemetry_keep=5) as client:
        heat(client, temperature=3.0, times=8)
        heat(client, fridge="FRIDGE-FRIO", temperature=4.0, times=2)
        assert len(items(client, "twin/fridges/FRIDGE-FRESCO/telemetry")) == 5
        assert len(items(client, "twin/fridges/FRIDGE-FRIO/telemetry")) == 2


def test_access_key_protects_everything_but_the_menu(client):
    del client.headers["Authorization"]
    for path in ("/api/health", "/api/menu", f"{V1}/menu", f"/api/dishes/{DISH}",
                 f"/api/dishes/{DISH}/alternatives", "/api/ingredients", "/api/inventory", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 200, path
    for method, path in (("GET", f"{V1}/orders"), ("GET", f"{V1}/dashboard/summary"), ("POST", f"{V1}/orders"),
                         ("POST", "/api/menu"), ("PATCH", f"{V1}/ai/config"),
                         ("GET", "/api/dishes/a/b"),
                         ("PUT", f"/api/dishes/{DISH}/alternatives"), ("GET", f"{V1}/ingredients"),
                         ("GET", f"{V1}/ai/recommendations")):
        assert client.request(method, path).status_code == 401, path
    for value in ("Bearer errada", "Bearer ", KEY, "Bearer é"):
        assert client.get(f"{V1}/orders", headers={"Authorization": value.encode()}).status_code == 401
    client.settings.api_key = ""
    assert client.get(f"{V1}/orders", headers={"Authorization": "Bearer "}).status_code == 401


def test_only_known_origins_are_allowed():
    with make_client(allowed_origins=("https://menu.example",)) as client:
        def allowed(origin):
            r = client.options(f"{V1}/orders", headers={
                "Origin": origin, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization"})
            return r.headers.get("access-control-allow-origin") == origin

        assert all(map(allowed, ("https://menu.example", "http://localhost:5173", "http://192.168.1.20:8080")))
        assert not any(map(allowed, ("https://evil.example", "https://localhost.evil.example",
                                     "http://192.168.1.20.evil.example")))
        # O browser precisa destes cabeçalhos para conseguir ler o próprio erro 401.
        r = client.get(f"{V1}/orders", headers={"Origin": "https://menu.example", "Authorization": "x"})
        assert r.status_code == 401 and r.headers["access-control-allow-origin"] == "https://menu.example"


def test_each_request_becomes_one_trace(client):
    order(client)
    payload = json.loads(client.traces[-1].payload())
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "POST /api/v1/restaurants/{r}/orders" and spans[0]["parentSpanId"] == ""
    assert {"stock.abate_fefo", "alertas.avaliar", "eventos.publicar"} <= {s["name"] for s in spans}
    ids = {s["spanId"] for s in spans}
    assert all(s["parentSpanId"] in ids for s in spans[1:])
    assert KEY not in client.traces[-1].payload()


def test_settings_come_from_the_worker_environment():
    settings = Settings.from_env(SimpleNamespace(
        API_KEY=" k ", ALLOWED_ORIGINS="https://a.example/, https://b.example", SIMULATOR="false", TODAY=""))
    assert settings.api_key == "k" and not settings.simulator
    assert settings.allowed_origins == ("https://a.example", "https://b.example")


def test_seed_is_up_to_date_with_the_csv_files():
    if not build_seed.PUBLIC.is_dir():
        pytest.skip("Os CSV do menu não estão neste computador.")
    assert build_seed.build() == build_seed.OUTPUT.read_text(encoding="utf-8")
    assert len(json.loads(SEED)["tables"]) == 5
