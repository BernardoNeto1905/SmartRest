"""Rotas HTTP da API do SmartRest-AR."""

import hmac
import json
import re
import uuid
from collections.abc import Callable
from datetime import timedelta

from fastapi import FastAPI, Query, Request, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPBearer

from . import domain, twin
from .config import Settings
from .db import Db, now
from .domain import DomainError, need
from .schemas import (AnomalyIn, BatchIn, DiscardIn, ForecastIn, OrderIn, OrderItemIn,
                      OrderStatusIn, TableStatusIn, TelemetryIn, WeightsIn)
from .tracing import trace

# Transições permitidas de cada estado do pedido.
TRANSITIONS = {
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"preparing", "cancelled"},
    "preparing": {"ready"},
    "ready": {"delivered"},
    "delivered": {"paid"},
    "paid": set(),
    "cancelled": set(),
}
OPEN_SQL = "('pending','confirmed','preparing','ready','delivered')"
SOLD_SQL = "('confirmed','preparing','ready','delivered','paid')"
# Páginas servidas do próprio computador ou da rede local.
LOCAL_ORIGIN = (r"https?://(localhost|127\.0\.0\.1|10(\.\d+){3}|192\.168(\.\d+){2}"
                r"|172\.(1[6-9]|2\d|3[01])(\.\d+){2})(:\d+)?")
PUBLIC_PATHS = re.compile(r"/|/docs|/openapi\.json|/api/health|/api/menu(/[^/]+)?")


def key_is_valid(settings: Settings, key: str | None) -> bool:
    """Sem API_KEY configurada nada é aceite, para uma API publicada nunca ficar aberta."""
    return bool(settings.api_key and key) and hmac.compare_digest(
        settings.api_key.encode(), key.encode())


class AccessKey:
    """Exige a chave em tudo menos na consulta do menu."""

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not (
                scope["method"] in ("GET", "HEAD") and PUBLIC_PATHS.fullmatch(scope["path"])):
            header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
            scheme, _, key = header.partition(" ")
            if scheme.lower() != "bearer" or not key_is_valid(self.settings, key.strip()):
                response = JSONResponse(
                    {"error": "unauthorized", "message": "Falta a chave de acesso ou está errada."},
                    401, {"WWW-Authenticate": "Bearer"})
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


class Tracing:
    """Um trace por pedido, com o nome da rota. ``export`` recebe-o depois da resposta."""

    def __init__(self, app, export: Callable):
        self.app, self.export = app, export

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/api/health":
            return await self.app(scope, receive, send)

        async def observe(message):
            if message["type"] == "http.response.start":
                root.set(**{"http.response.status_code": message["status"]})
                if message["status"] >= 500:
                    root.error = f"HTTP {message['status']}"
            await send(message)

        with trace(scope["method"], **{"http.request.method": scope["method"],
                                       "url.path": scope["path"]}) as current:
            root = current.spans[0]
            try:
                await self.app(scope, receive, observe)
            finally:
                route = getattr(scope.get("route"), "path", None)
                if route:
                    root.name = f"{scope['method']} {route}"
                    root.set(**{"http.route": route})
        self.export(current)


# --- Vistas ----------------------------------------------------------------

def with_items(tx, orders: list) -> list[dict]:
    """Junta os artigos e o total a uma lista de pedidos, numa só consulta."""
    result = {o["order_id"]: {**o, "items": [], "total_eur": 0} for o in orders}
    if result:
        ids = json.dumps(list(result))
        for i in tx.all("SELECT * FROM order_items WHERE order_id IN (SELECT value FROM json_each(?))"
                        " ORDER BY item_id", ids):
            result[i["order_id"]]["items"].append({
                "item_id": i["item_id"], "dish_id": i["dish_id"],
                "name": domain.dishes(tx)[i["dish_id"]]["name"], "quantity": i["quantity"],
                "unit_price_eur": i["unit_price_eur"], "notes": i["notes"]})
        for order in result.values():
            order["total_eur"] = round(sum(i["quantity"] * i["unit_price_eur"] for i in order["items"]), 2)
    return list(result.values())


def order_view(tx, order_id: int) -> dict:
    return with_items(tx, [need(tx.one("SELECT * FROM orders WHERE order_id = ?", order_id),
                                "Pedido não encontrado.")])[0]


def tables_view(tx, rows: list, include_orders: bool = False) -> list[dict]:
    where, params = ("table_id = ? AND ", [rows[0]["table_id"]]) if len(rows) == 1 else ("", [])
    open_orders = with_items(tx, tx.all(
        f"SELECT * FROM orders WHERE {where}status IN {OPEN_SQL} ORDER BY order_id", *params))
    result = []
    for t in rows:
        mine = [o for o in open_orders if o["table_id"] == t["table_id"]]
        result.append({**t, "open_orders": len(mine),
                       "total_eur": round(sum(o["total_eur"] for o in mine), 2),
                       **({"orders": mine} if include_orders else {})})
    return result


def table_view(tx, table_id: int, include_orders: bool = False) -> dict:
    row = need(tx.one("SELECT * FROM tables WHERE table_id = ?", table_id), "Mesa não encontrada.")
    return tables_view(tx, [row], include_orders)[0]


def insert_items(tx, order_id: int, items: list[OrderItemIn]) -> None:
    for item in items:
        dish = need(domain.dishes(tx).get(item.dish_id), f"Prato {item.dish_id} não encontrado.")
        if not dish["enabled"]:
            raise DomainError(409, "dish_unavailable", f"{dish['name']} não está disponível.")
        # O preço vem sempre da base de dados, nunca do cliente.
        tx.all("INSERT INTO order_items (order_id, dish_id, quantity, unit_price_eur, notes)"
               " VALUES (?,?,?,?,?)", order_id, item.dish_id, item.quantity, dish["price_eur"], item.notes)


def batch_view(row, day) -> dict:
    left = domain.days_left(row["expiry_date"], day)
    usable = row["quantity"] > 0 and left >= 0 and row["thermal_status"] == "ok"
    return {**row, "days_left": left, "usable": usable}


def create_app(db: Db, settings: Settings, export: Callable = lambda trace: None) -> FastAPI:
    app = FastAPI(title="SmartRest-AR API", version="0.3.0", redoc_url=None,
                  dependencies=[Security(HTTPBearer(auto_error=False))])
    # O último a ser adicionado é o primeiro a correr.
    app.add_middleware(AccessKey, settings=settings)
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.allowed_origins),
                       allow_origin_regex=LOCAL_ORIGIN, allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(Tracing, export=export)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError):
        return JSONResponse({"error": exc.code, "message": exc.message, **exc.details}, exc.status)

    def day_of(tx):
        return domain.today(tx, settings)

    # --- Sistema ---------------------------------------------------------

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/docs")

    @app.get("/api/health", tags=["sistema"])
    def health():
        return {"status": "ok", "business_date": db.read(day_of).isoformat(),
                "simulator": settings.simulator, "server_time": now()}

    # --- Menu ------------------------------------------------------------

    @app.get("/api/menu", tags=["menu"])
    def menu(category: str | None = None, only_available: bool = False):
        """Pratos ordenados pelo índice Si. Os indisponíveis ficam no fim."""
        ranked = db.read(lambda tx: domain.ranked_menu(tx, settings, day_of(tx)))
        return [d for d in ranked if (not category or d["category"] == category)
                and (d["available"] or not only_available)]

    @app.get("/api/menu/{dish_id}", tags=["menu"])
    def dish(dish_id: str):
        ranked = db.read(lambda tx: domain.ranked_menu(tx, settings, day_of(tx)))
        return need(next((d for d in ranked if d["id"] == dish_id), None), "Prato não encontrado.")

    @app.get("/api/ranking/weights", tags=["menu"])
    def get_weights():
        return db.read(domain.weights)

    @app.put("/api/ranking/weights", tags=["menu"])
    def put_weights(body: WeightsIn):
        def work(tx):
            for key, value in body.model_dump().items():
                tx.all("UPDATE meta SET value = ? WHERE key = ?", str(value), key)
            tx.emit("menu.changed", {"cause": "weights"})
            return domain.weights(tx)
        return db.write(work)

    # --- Mesas -----------------------------------------------------------

    @app.get("/api/tables", tags=["mesas"])
    def tables():
        return db.read(lambda tx: tables_view(tx, tx.all("SELECT * FROM tables ORDER BY table_id")))

    @app.get("/api/tables/{table_id}", tags=["mesas"])
    def table(table_id: int):
        return db.read(lambda tx: table_view(tx, table_id, include_orders=True))

    @app.patch("/api/tables/{table_id}", tags=["mesas"])
    def patch_table(table_id: int, body: TableStatusIn):
        def work(tx):
            if table_view(tx, table_id)["open_orders"] and body.status != "occupied":
                raise DomainError(409, "open_orders", "A mesa ainda tem pedidos em aberto.")
            tx.all("UPDATE tables SET status = ? WHERE table_id = ?", body.status, table_id)
            result = table_view(tx, table_id)
            tx.emit("table.updated", result)
            return result
        return db.write(work)

    # --- Pedidos ---------------------------------------------------------

    def confirm(tx, order_id: int) -> None:
        day = day_of(tx)
        domain.consume_order(tx, order_id, day)
        tx.all("UPDATE orders SET status = 'confirmed', confirmed_at = ?, updated_at = ?,"
               " business_date = ? WHERE order_id = ?", now(), now(), day.isoformat(), order_id)

    def announce(tx, event: str, order_id: int) -> dict:
        order = order_view(tx, order_id)
        tx.emit(event, order)
        tx.emit("table.updated", table_view(tx, order["table_id"]))
        return order

    @app.get("/api/orders", tags=["pedidos"])
    def orders(status: str | None = None, table_id: int | None = None, open_only: bool = False,
               limit: int = Query(100, ge=1, le=500)):
        sql, params = "SELECT * FROM orders WHERE 1=1", []
        if status:
            sql, params = sql + " AND status = ?", [*params, status]
        if table_id is not None:
            sql, params = sql + " AND table_id = ?", [*params, table_id]
        if open_only:
            sql += f" AND status IN {OPEN_SQL}"
        return db.read(lambda tx: with_items(tx, tx.all(
            sql + " ORDER BY order_id DESC LIMIT ?", *params, limit)))

    @app.post("/api/orders", status_code=201, tags=["pedidos"])
    def create_order(body: OrderIn):
        def work(tx):
            table_view(tx, body.table_id)
            order_id = tx.value(
                "INSERT INTO orders (table_id, business_date, created_at, updated_at)"
                " VALUES (?,?,?,?) RETURNING order_id",
                body.table_id, day_of(tx).isoformat(), now(), now())
            insert_items(tx, order_id, body.items)
            tx.all("UPDATE tables SET status = 'occupied' WHERE table_id = ?", body.table_id)
            if body.confirm:
                confirm(tx, order_id)
            result = announce(tx, "order.created", order_id)
            if body.confirm:
                domain.stock_changed(tx, settings, "order", order_id=order_id)
            return result
        return db.write(work)

    @app.get("/api/orders/{order_id}", tags=["pedidos"])
    def get_order(order_id: int):
        return db.read(lambda tx: order_view(tx, order_id))

    @app.post("/api/orders/{order_id}/items", status_code=201, tags=["pedidos"])
    def add_items(order_id: int, body: list[OrderItemIn]):
        """Só enquanto o pedido está pendente; depois de confirmado cria-se outro."""
        def work(tx):
            if order_view(tx, order_id)["status"] != "pending":
                raise DomainError(409, "order_locked", "O pedido já foi confirmado; cria um novo.")
            insert_items(tx, order_id, body)
            tx.all("UPDATE orders SET updated_at = ? WHERE order_id = ?", now(), order_id)
            return announce(tx, "order.updated", order_id)
        return db.write(work)

    @app.patch("/api/orders/{order_id}", tags=["pedidos"])
    def patch_order(order_id: int, body: OrderStatusIn):
        """Muda o estado. Confirmar abate stock por FEFO; cancelar um confirmado devolve-o."""
        def work(tx):
            order = order_view(tx, order_id)
            current = order["status"]
            if body.status not in TRANSITIONS[current]:
                raise DomainError(409, "invalid_transition",
                                  f"Um pedido {current} não pode passar a {body.status}.",
                                  allowed=sorted(TRANSITIONS[current]))
            restore = current == "confirmed" and body.status == "cancelled"
            if body.status == "confirmed":
                confirm(tx, order_id)
            else:
                tx.all("UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                       body.status, now(), order_id)
                if restore:
                    domain.restore_order(tx, order_id, day_of(tx))
            if body.status in ("paid", "cancelled") and not table_view(tx, order["table_id"])["open_orders"]:
                tx.all("UPDATE tables SET status = 'free' WHERE table_id = ?", order["table_id"])
            result = announce(tx, "order.updated", order_id)
            if restore or body.status == "confirmed":
                domain.stock_changed(tx, settings, "cancel" if restore else "order", order_id=order_id)
            return result
        return db.write(work)

    # --- Inventário --------------------------------------------------------

    @app.get("/api/inventory", tags=["inventário"])
    def inventory(storage_type: str | None = None):
        def work(tx):
            day = day_of(tx)
            demand = domain.ingredient_demand(tx, settings, day)
            totals = {r["ingredient_id"]: r for r in tx.all(
                f"SELECT ingredient_id, ROUND(SUM(quantity), 3) AS stock,"
                f" ROUND(COALESCE(SUM(quantity) FILTER (WHERE {domain.USABLE}), 0), 3) AS usable,"
                f" MIN(expiry_date) FILTER (WHERE {domain.USABLE}) AS expiry"
                " FROM batches GROUP BY ingredient_id", day.isoformat(), day.isoformat())}
            result = []
            for r in sorted(domain.ingredients(tx).values(), key=lambda i: i["name"]):
                if storage_type and r["storage_type"] != storage_type:
                    continue
                t = totals.get(r["ingredient_id"], {"stock": 0, "usable": 0, "expiry": None})
                have = t["usable"]
                result.append({
                    **r, "stock": t["stock"], "usable_stock": have, "next_expiry": t["expiry"],
                    "forecast_demand": round(demand.get(r["ingredient_id"], 0), 1),
                    "status": "out" if have <= 0 else "low" if have <= r["reorder_threshold"]
                    else "excess" if have > r["target_stock"] else "ok"})
            return result
        return db.read(work)

    @app.get("/api/batches", tags=["inventário"])
    def batches(ingredient_id: str | None = None, storage_type: str | None = None,
                include_empty: bool = False):
        def work(tx):
            day, names = day_of(tx), domain.ingredients(tx)
            where, params = ("ingredient_id = ? AND ", [ingredient_id]) if ingredient_id else ("", [])
            rows = tx.all(f"SELECT * FROM batches WHERE {where}(? OR quantity > 0)"
                          " ORDER BY expiry_date, batch_id", *params, int(include_empty))
            return [batch_view({**b, **{k: names[b["ingredient_id"]][k]
                                        for k in ("name", "unit", "storage_type")}}, day)
                    for b in rows if not storage_type
                    or names[b["ingredient_id"]]["storage_type"] == storage_type]
        return db.read(work)

    @app.post("/api/batches", status_code=201, tags=["inventário"])
    def receive_batch(body: BatchIn):
        def work(tx):
            day = day_of(tx)
            ing = need(domain.ingredients(tx).get(body.ingredient_id), "Ingrediente não encontrado.")
            if body.expiry_date < day:
                raise DomainError(422, "expired_batch", "A validade do lote já passou.")
            batch_id = f"BATCH-{body.ingredient_id}-{uuid.uuid4().hex[:8]}"
            cost = ing["unit_cost_eur"] if body.unit_cost_eur is None else body.unit_cost_eur
            tx.all("INSERT INTO batches VALUES (?,?,?,?,?,?,?,'ok')", batch_id, body.ingredient_id,
                   round(body.quantity, 3), day.isoformat(), body.expiry_date.isoformat(), cost, body.supplier)
            domain.receive_batch(tx, batch_id, day)
            domain.stock_changed(tx, settings, "receive", ingredient_id=body.ingredient_id)
            return batch_view(domain.batch(tx, batch_id), day)
        return db.write(work)

    @app.post("/api/batches/{batch_id}/discard", tags=["inventário"])
    def discard(batch_id: str, body: DiscardIn):
        """Deita fora o que resta do lote e regista-o como desperdício."""
        def work(tx):
            day = day_of(tx)
            domain.discard_batch(tx, batch_id, body.reason, day)
            domain.stock_changed(tx, settings, "waste", batch_id=batch_id)
            return batch_view(domain.batch(tx, batch_id), day)
        return db.write(work)

    # --- Alertas -----------------------------------------------------------

    @app.get("/api/alerts", tags=["alertas"])
    def alerts(active: bool = True, type: str | None = None, severity: str | None = None,
               limit: int = Query(500, ge=1, le=2000)):
        return db.read(lambda tx: tx.all(
            "SELECT * FROM alerts WHERE " + ("resolved_at IS NULL" if active else "1=1") +
            " AND (? IS NULL OR type = ?) AND (? IS NULL OR severity = ?)"
            " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,"
            " alert_id DESC LIMIT ?", type, type, severity, severity, limit))

    @app.post("/api/alerts/{alert_id}/ack", tags=["alertas"])
    def acknowledge(alert_id: int):
        def work(tx):
            result = need(tx.one("UPDATE alerts SET acknowledged_at = COALESCE(acknowledged_at, ?)"
                                 " WHERE alert_id = ? RETURNING *", now(), alert_id),
                          "Alerta não encontrado.")
            tx.emit("alert.acknowledged", result)
            return result
        return db.write(work)

    # --- Gémeo digital -------------------------------------------------------

    @app.get("/api/twin/fridges", tags=["digital twin"])
    def fridges():
        return db.read(lambda tx: [twin.view(tx, f) for f in tx.all(
            "SELECT * FROM fridges ORDER BY fridge_id")])

    @app.get("/api/twin/fridges/{fridge_id}", tags=["digital twin"])
    def fridge(fridge_id: str):
        """Estado do frigorífico e os lotes que tem lá dentro."""
        def work(tx):
            row, day = twin.fridge(tx, fridge_id), day_of(tx)
            contents = tx.all(
                "SELECT b.*, i.name, i.unit FROM batches b JOIN ingredients i USING (ingredient_id)"
                " WHERE i.storage_type = ? AND b.quantity > 0 ORDER BY b.expiry_date, i.name",
                row["storage_type"])
            return {**twin.view(tx, row), "contents": [batch_view(b, day) for b in contents]}
        return db.read(work)

    @app.get("/api/twin/fridges/{fridge_id}/telemetry", tags=["digital twin"])
    def telemetry(fridge_id: str, limit: int = Query(200, ge=1, le=2000)):
        """Últimas leituras, da mais antiga para a mais recente."""
        def work(tx):
            twin.fridge(tx, fridge_id)
            return tx.all("SELECT temperature_c, humidity_pct, door_open, compressor_on, status, recorded_at"
                          " FROM telemetry WHERE fridge_id = ? ORDER BY reading_id DESC LIMIT ?",
                          fridge_id, limit)
        return [{**r, "door_open": bool(r["door_open"]), "compressor_on": bool(r["compressor_on"])}
                for r in reversed(db.read(work))]

    @app.post("/api/twin/telemetry", status_code=201, tags=["digital twin"])
    def post_telemetry(body: TelemetryIn):
        """Entrada para um simulador externo (usar com SIMULATOR=false)."""
        return db.write(lambda tx: twin.ingest(tx, settings, body.fridge_id, body.temperature_c,
                                               body.humidity_pct, body.door_open, body.compressor_on))

    def set_anomaly(fridge_id: str, kind: str | None, ticks: int) -> dict:
        def work(tx):
            twin.fridge(tx, fridge_id)
            tx.all("UPDATE fridges SET anomaly = ?, anomaly_ticks = ? WHERE fridge_id = ?",
                   kind, ticks, fridge_id)
            return twin.view(tx, twin.fridge(tx, fridge_id))
        return db.write(work)

    @app.post("/api/twin/fridges/{fridge_id}/anomaly", tags=["digital twin"])
    def inject_anomaly(fridge_id: str, body: AnomalyIn):
        if not settings.simulator:
            raise DomainError(409, "simulator_off", "O simulador interno está desligado.")
        return set_anomaly(fridge_id, body.type, max(1, round(body.minutes / settings.minutes_per_tick)))

    @app.delete("/api/twin/fridges/{fridge_id}/anomaly", tags=["digital twin"])
    def clear_anomaly(fridge_id: str):
        return set_anomaly(fridge_id, None, 0)

    @app.post("/api/twin/fridges/{fridge_id}/release", tags=["digital twin"])
    def release(fridge_id: str):
        """Um funcionário inspecionou os lotes em quarentena e aceita voltar a usá-los."""
        def work(tx):
            row = twin.fridge(tx, fridge_id)
            if row["status"] == "critical":
                raise DomainError(409, "still_critical", "A temperatura ainda está acima do limite crítico.")
            tx.all("UPDATE batches SET thermal_status = 'ok' WHERE thermal_status != 'ok'"
                   " AND ingredient_id IN (SELECT ingredient_id FROM ingredients"
                   " WHERE storage_type = ?)", row["storage_type"])
            domain.stock_changed(tx, settings, "thermal_release", fridge_id=fridge_id)
            return twin.view(tx, row)
        return db.write(work)

    # --- Previsões -----------------------------------------------------------

    @app.get("/api/forecasts", tags=["previsões"])
    def forecasts(dish_id: str | None = None):
        return [f for f in db.read(lambda tx: domain.forecast(tx, settings, day_of(tx)))
                if not dish_id or f["dish_id"] == dish_id]

    @app.post("/api/forecasts", status_code=201, tags=["previsões"])
    def post_forecasts(body: list[ForecastIn]):
        """O módulo de IA publica aqui as previsões (contrato Forecast de ai/CONTRACTS.md)."""
        def work(tx):
            for f in body:
                need(domain.dishes(tx).get(f.dish_id), f"Prato {f.dish_id} não encontrado.")
                tx.all("INSERT OR REPLACE INTO forecasts VALUES (?,?,?,?,?,?,?)", f.dish_id,
                       f.forecast_for.isoformat(), f.horizon_days, f.predicted_servings,
                       f.model_version, f.generated_at.isoformat(), f.data_cutoff.isoformat())
            tx.forget("demand")
            tx.emit("menu.changed", {"cause": "forecast"})
            domain.sync_alerts(tx, settings)
            return {"stored": len(body)}
        return db.write(work)

    # --- Dashboard -------------------------------------------------------------

    @app.get("/api/dashboard/summary", tags=["dashboard"])
    def summary():
        def work(tx):
            day = day_of(tx)
            iso, soon = day.isoformat(), (day + timedelta(settings.expiring_days)).isoformat()
            sold = tx.one(f"SELECT COUNT(DISTINCT o.order_id) AS orders,"
                          f" COALESCE(SUM(oi.quantity * oi.unit_price_eur), 0) AS revenue"
                          f" FROM orders o JOIN order_items oi USING (order_id)"
                          f" WHERE o.business_date = ? AND o.status IN {SOLD_SQL}", iso)
            value = tx.one(
                "SELECT COALESCE(SUM(quantity * unit_cost_eur), 0) AS total,"
                " COALESCE(SUM(CASE WHEN expiry_date BETWEEN ? AND ? THEN quantity * unit_cost_eur END), 0)"
                " AS expiring,"
                " COALESCE(SUM(CASE WHEN expiry_date < ? THEN quantity * unit_cost_eur END), 0) AS expired"
                " FROM batches", iso, soon, iso)
            waste = tx.value("SELECT COALESCE(SUM(cost_eur), 0) FROM stock_moves WHERE kind = 'waste'"
                             " AND business_date = ?", iso)
            menu = domain.ranked_menu(tx, settings, day)
            available = sum(d["available"] for d in menu)
            return {
                "business_date": iso,
                "orders": {"confirmed_today": sold["orders"], "revenue_today_eur": round(sold["revenue"], 2),
                           "by_status": tx.pairs("SELECT status, COUNT(*) FROM orders GROUP BY status")},
                "tables": tx.pairs("SELECT status, COUNT(*) FROM tables GROUP BY status"),
                "stock": {"value_eur": round(value["total"], 2),
                          "expiring_value_eur": round(value["expiring"], 2),
                          "expired_value_eur": round(value["expired"], 2), "waste_today_eur": round(waste, 2)},
                "menu": {"available": available, "unavailable": len(menu) - available},
                "alerts": tx.pairs("SELECT severity, COUNT(*) FROM alerts"
                                   " WHERE resolved_at IS NULL GROUP BY severity"),
                "fridges": [twin.view(tx, f) for f in tx.all("SELECT * FROM fridges ORDER BY fridge_id")]}
        return db.read(work)

    # O histórico do dataset e os pedidos feitos na app são séries separadas.
    SALES = {
        "history": "SELECT sales_date AS day, dish_id, quantity, revenue_eur AS revenue FROM sales",
        "orders": "SELECT o.business_date AS day, oi.dish_id, oi.quantity,"
                  " oi.quantity * oi.unit_price_eur AS revenue FROM orders o"
                  f" JOIN order_items oi USING (order_id) WHERE o.status IN {SOLD_SQL}",
    }

    @app.get("/api/dashboard/sales", tags=["dashboard"])
    def sales(days: int = Query(30, ge=1, le=365)):
        """Vendas por dia: `history` vem do dataset, `orders` dos pedidos feitos na API."""
        def work(tx):
            day = day_of(tx)
            return {source: tx.all(
                f"SELECT day, SUM(quantity) AS servings, ROUND(SUM(revenue), 2) AS revenue_eur"
                f" FROM ({sql}) WHERE day BETWEEN ? AND ? GROUP BY day ORDER BY day",
                (day - timedelta(days - 1)).isoformat(), day.isoformat()) for source, sql in SALES.items()}
        return db.read(work)

    @app.get("/api/dashboard/top-dishes", tags=["dashboard"])
    def top_dishes(days: int = Query(30, ge=1, le=365), limit: int = Query(10, ge=1, le=80),
                   source: str = Query("history", pattern="^(history|orders)$")):
        def work(tx):
            day = day_of(tx)
            return tx.all(
                f"SELECT s.dish_id, d.name, d.category, SUM(s.quantity) AS servings,"
                f" ROUND(SUM(s.revenue), 2) AS revenue_eur FROM ({SALES[source]}) s"
                " JOIN dishes d USING (dish_id) WHERE day BETWEEN ? AND ?"
                " GROUP BY s.dish_id ORDER BY servings DESC, s.dish_id LIMIT ?",
                (day - timedelta(days - 1)).isoformat(), day.isoformat(), limit)
        return db.read(work)

    @app.get("/api/dashboard/stock-moves", tags=["dashboard"])
    def stock_moves(kind: str | None = Query(None, pattern="^(order|cancel|waste|receive)$"),
                    limit: int = Query(100, ge=1, le=1000)):
        """Consumo e desperdício de matérias-primas, do mais recente para o mais antigo."""
        return db.read(lambda tx: tx.all(
            "SELECT m.*, i.name, i.unit FROM stock_moves m JOIN ingredients i USING (ingredient_id)"
            " WHERE (? IS NULL OR kind = ?) ORDER BY move_id DESC LIMIT ?", kind, kind, limit))

    return app
