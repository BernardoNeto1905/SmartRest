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
    db.write(lambda tx: domain.sync_alerts(tx, settings))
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
    return client.post("/api/orders", json={
        "table_id": table, "confirm": confirm, "items": [{"dish_id": dish, "quantity": quantity}]})


def usable(client):
    return {i["ingredient_id"]: i["usable_stock"] for i in client.get("/api/inventory").json()}


def heat(client, fridge="FRIDGE-FRESCO", temperature=12.0, times=1):
    for _ in range(times):
        r = client.post("/api/twin/telemetry", json={
            "fridge_id": fridge, "temperature_c": temperature, "humidity_pct": 80})
        assert r.status_code == 201


def test_dataset_is_loaded(client):
    assert client.get("/api/health").json()["business_date"] == "2026-12-02"
    assert len(client.get("/api/menu").json()) == 80
    assert len(client.get("/api/inventory").json()) == 113
    assert len(client.get("/api/batches").json()) == 226
    history = client.get("/api/dashboard/sales?days=90").json()["history"]
    assert len(history) == 90


def test_menu_is_ranked_and_score_matches_formula(client):
    menu = client.get("/api/menu").json()
    scores = [d["score"] for d in menu if d["available"]]
    assert scores == sorted(scores, reverse=True) and len(scores) == 80
    for d in menu:
        t = d["scoreTerms"]
        assert all(0 <= t[k] <= 1 for k in "EQM")
        assert d["score"] == pytest.approx(0.4 * t["E"] + 0.3 * t["Q"] + 0.3 * t["M"], abs=2e-4)
    client.put("/api/ranking/weights", json={"w1": 0, "w2": 0, "w3": 1})
    assert client.get("/api/menu").json()[0]["scoreTerms"]["M"] == 1


def test_confirming_consumes_recipe_and_cancelling_restores(client):
    recipe = client.get(f"/api/menu/{DISH}").json()["ingredients"]
    before = usable(client)
    pending = order(client, confirm=False, quantity=2).json()
    assert usable(client) == before
    oid = pending["order_id"]
    assert client.patch(f"/api/orders/{oid}", json={"status": "confirmed"}).status_code == 200
    after = usable(client)
    for line in recipe:
        assert before[line["id"]] - after[line["id"]] == pytest.approx(2 * line["quantity"], abs=0.01)
    assert client.post(f"/api/orders/{oid}/items", json=[{"dish_id": DISH}]).status_code == 409
    client.patch(f"/api/orders/{oid}", json={"status": "cancelled"})
    assert usable(client) == pytest.approx(before)
    assert client.get("/api/tables/1").json()["status"] == "free"


def test_fefo_uses_earliest_expiry_first(client):
    ing = client.get(f"/api/menu/{DISH}").json()["ingredients"][0]["id"]
    first, second = client.get(f"/api/batches?ingredient_id={ing}").json()
    order(client, quantity=1)
    now_first, now_second = client.get(f"/api/batches?ingredient_id={ing}").json()
    assert now_first["quantity"] < first["quantity"]
    assert now_second["quantity"] == second["quantity"]


def test_insufficient_stock_changes_nothing(client):
    before = usable(client)
    r = order(client, quantity=50)
    assert r.status_code == 409 and r.json()["error"] == "insufficient_stock" and r.json()["missing"]
    assert usable(client) == before
    assert client.get("/api/orders").json() == []


def test_order_lifecycle_rejects_invalid_jump(client):
    oid = order(client).json()["order_id"]
    assert client.patch(f"/api/orders/{oid}", json={"status": "paid"}).status_code == 409
    for status in ("preparing", "ready", "delivered", "paid"):
        assert client.patch(f"/api/orders/{oid}", json={"status": status}).status_code == 200
    summary = client.get("/api/dashboard/summary").json()
    assert summary["orders"]["revenue_today_eur"] == 6.5


def test_concurrent_orders_never_oversell(client):
    """Protocolo 3 do artigo: 100 pedidos concorrentes sem condições de corrida."""
    dish = client.get(f"/api/menu/{DISH}").json()
    before = usable(client)
    with ThreadPoolExecutor(20) as pool:
        codes = [r.status_code for r in pool.map(lambda n: order(client, table=n % 12 + 1), range(100))]
    sold = codes.count(201)
    assert sold == dish["servingsLeft"] and codes.count(409) == 100 - sold
    after = usable(client)
    for line in dish["ingredients"]:
        assert before[line["id"]] - after[line["id"]] == pytest.approx(sold * line["quantity"], abs=0.05)
    assert not client.get(f"/api/menu/{DISH}").json()["available"]


def test_overheating_quarantines_batches_until_release(client):
    heat(client, times=2)
    assert client.get(f"/api/menu/{DISH}").json()["available"]
    heat(client)
    dish = client.get(f"/api/menu/{DISH}").json()
    assert not dish["available"] and dish["score"] is None
    assert any(r.startswith("thermal_quarantine:") for r in dish["reasons"])
    assert order(client).status_code == 409
    types = {a["type"] for a in client.get("/api/alerts?severity=critical").json()}
    assert {"temperature_critical", "thermal_quarantine"} <= types
    assert client.post("/api/twin/fridges/FRIDGE-FRESCO/release").status_code == 409
    heat(client, temperature=3.0)
    assert client.post("/api/twin/fridges/FRIDGE-FRESCO/release").status_code == 200
    assert client.get(f"/api/menu/{DISH}").json()["available"]
    assert client.get("/api/alerts?severity=critical").json() == []


def test_expired_stock_is_unusable_and_can_be_discarded():
    with make_client(today="2026-12-27") as client:
        expired = client.get("/api/alerts?type=expired").json()
        assert len(expired) == 118  # mesmo número da auditoria do módulo de IA
        batch = expired[0]["batch_id"]
        assert client.post(f"/api/batches/{batch}/discard", json={"reason": "expired"}).status_code == 200
        assert len(client.get("/api/alerts?type=expired").json()) == 117
        assert client.get("/api/dashboard/summary").json()["stock"]["waste_today_eur"] > 0


def test_received_batch_restocks(client):
    ing = client.get(f"/api/menu/{DISH}").json()["ingredients"][0]["id"]
    before = usable(client)[ing]
    r = client.post("/api/batches", json={"ingredient_id": ing, "quantity": 500, "expiry_date": "2026-12-20"})
    assert r.status_code == 201 and usable(client)[ing] == pytest.approx(before + 500)
    r = client.post("/api/batches", json={"ingredient_id": ing, "quantity": 5, "expiry_date": "2026-01-01"})
    assert r.status_code == 422


def test_ai_forecast_overrides_baseline(client):
    assert {f["model_version"] for f in client.get("/api/forecasts").json()} == {"baseline-sma7"}
    body = [{"dish_id": DISH, "forecast_for": "2026-12-03", "horizon_days": 1, "predicted_servings": 42,
             "model_version": "lstm-1", "generated_at": "2026-12-02T20:00:00Z", "data_cutoff": "2026-12-02"}]
    assert client.post("/api/forecasts", json=body).status_code == 201
    first = client.get(f"/api/forecasts?dish_id={DISH}").json()
    assert [f["predicted_servings"] for f in first][0] == 42 and first[1]["model_version"] == "baseline-sma7"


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
            return active, client.get("/api/twin/fridges/FRIDGE-FRESCO").json()

        run(200)
        readings = client.get("/api/twin/fridges/FRIDGE-FRESCO/telemetry").json()
        assert {r["status"] for r in readings} == {"normal"} and len(readings) == 200
        assert client.post("/api/twin/fridges/FRIDGE-FRESCO/anomaly",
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
        assert len(client.get("/api/twin/fridges/FRIDGE-FRESCO/telemetry").json()) == 5
        assert len(client.get("/api/twin/fridges/FRIDGE-FRIO/telemetry").json()) == 2


def test_access_key_protects_everything_but_the_menu(client):
    del client.headers["Authorization"]
    for path in ("/api/health", "/api/menu", f"/api/menu/{DISH}", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 200, path
    for method, path in (("GET", "/api/orders"), ("GET", "/api/dashboard/summary"), ("POST", "/api/orders"),
                         ("POST", "/api/menu"), ("PUT", "/api/ranking/weights"), ("GET", "/api/menu/a/b")):
        assert client.request(method, path).status_code == 401, path
    for value in ("Bearer errada", "Bearer ", KEY, "Bearer é"):
        assert client.get("/api/orders", headers={"Authorization": value.encode()}).status_code == 401
    client.settings.api_key = ""
    assert client.get("/api/orders", headers={"Authorization": "Bearer "}).status_code == 401


def test_only_known_origins_are_allowed():
    with make_client(allowed_origins=("https://menu.example",)) as client:
        def allowed(origin):
            r = client.options("/api/orders", headers={
                "Origin": origin, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization"})
            return r.headers.get("access-control-allow-origin") == origin

        assert all(map(allowed, ("https://menu.example", "http://localhost:5173", "http://192.168.1.20:8080")))
        assert not any(map(allowed, ("https://evil.example", "https://localhost.evil.example",
                                     "http://192.168.1.20.evil.example")))
        # O browser precisa destes cabeçalhos para conseguir ler o próprio erro 401.
        r = client.get("/api/orders", headers={"Origin": "https://menu.example", "Authorization": "x"})
        assert r.status_code == 401 and r.headers["access-control-allow-origin"] == "https://menu.example"


def test_each_request_becomes_one_trace(client):
    order(client)
    payload = json.loads(client.traces[-1].payload())
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "POST /api/orders" and spans[0]["parentSpanId"] == ""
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
