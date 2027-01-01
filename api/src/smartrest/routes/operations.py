"""Pedidos, mesas, stock, frigoríficos, alertas e dashboard."""

import json
import uuid
from datetime import timedelta

from fastapi import APIRouter, Query

from .. import domain, twin
from ..config import Settings
from ..db import Db, now
from ..domain import DomainError, need
from ..schemas import (AnomalyIn, BatchIn, DiscardIn, OrderIn, OrderItemIn, OrderStatusIn, ReadingIn,
                       TableStatusIn)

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


def storages(tx) -> dict[str, str]:
    """Frigorífico onde fica cada tipo de conservação. O que é seco não tem nenhum."""
    return tx.cached("storages", lambda: tx.pairs("SELECT storage_type, storage_id FROM fridges"))


def batch_view(tx, row, day) -> dict:
    left, info = domain.days_left(row["expiry_date"], day), domain.ingredients(tx)[row["ingredient_id"]]
    return {"batch_id": row["batch_id"], "ingredient_id": row["ingredient_id"], "name": info["name"],
            "quantity_remaining": row["quantity"], "unit": info["unit"],
            "received_date": row["received_date"], "expiry_date": row["expiry_date"], "days_left": left,
            "unit_cost_eur": row["unit_cost_eur"], "supplier": row["supplier"],
            "storage_id": storages(tx).get(info["storage_type"]), "thermal_status": row["thermal_status"],
            "usable": row["quantity"] > 0 and left >= 0 and row["thermal_status"] == "ok",
            "updated_at": row["updated_at"]}


def routes(db: Db, settings: Settings) -> APIRouter:
    api = APIRouter()

    def day_of(tx):
        return domain.today(tx, settings)

    def listing(tx, area: str, items: list, **extra) -> dict:
        return domain.envelope(tx, settings, area, items, **extra)

    # --- Mesas -----------------------------------------------------------

    @api.get("/tables", tags=["mesas (2.ª fase)"])
    def tables():
        return db.read(lambda tx: listing(tx, "sales", tables_view(
            tx, tx.all("SELECT * FROM tables ORDER BY table_id"))))

    @api.get("/tables/{table_id}", tags=["mesas (2.ª fase)"])
    def table(table_id: int):
        return db.read(lambda tx: table_view(tx, table_id, include_orders=True))

    @api.patch("/tables/{table_id}", tags=["mesas (2.ª fase)"])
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

    def sold(tx, order: dict, event: str) -> None:
        """Um pedido confirmado ou cancelado muda as vendas e o stock; a IA é avisada."""
        domain.bump(tx, "sales")
        version = domain.stock_changed(tx, settings, event, order_id=order["order_id"])
        domain.record(tx, settings, event, {
            "order_id": order["order_id"], "restaurant_id": settings.restaurant_id,
            "business_date": order["business_date"], "confirmed_at": order["confirmed_at"],
            "items": [{"dish_id": i["dish_id"], "quantity": i["quantity"]} for i in order["items"]],
            "inventory_version": version})

    def announce(tx, event: str, order_id: int) -> dict:
        order = order_view(tx, order_id)
        tx.emit(event, order)
        tx.emit("table.updated", table_view(tx, order["table_id"]))
        return order

    @api.get("/orders", tags=["pedidos (2.ª fase)"])
    def orders(status: str | None = None, table_id: int | None = None, open_only: bool = False,
               limit: int = Query(100, ge=1, le=500)):
        sql, params = "SELECT * FROM orders WHERE 1=1", []
        if status:
            sql, params = sql + " AND status = ?", [*params, status]
        if table_id is not None:
            sql, params = sql + " AND table_id = ?", [*params, table_id]
        if open_only:
            sql += f" AND status IN {OPEN_SQL}"
        return db.read(lambda tx: listing(tx, "sales", with_items(tx, tx.all(
            sql + " ORDER BY order_id DESC LIMIT ?", *params, limit))))

    @api.post("/orders", status_code=201, tags=["pedidos (2.ª fase)"])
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
                sold(tx, result, "order.confirmed")
            return result
        return db.write(work)

    @api.get("/orders/{order_id}", tags=["pedidos (2.ª fase)"])
    def get_order(order_id: int):
        return db.read(lambda tx: order_view(tx, order_id))

    @api.post("/orders/{order_id}/items", status_code=201, tags=["pedidos (2.ª fase)"])
    def add_items(order_id: int, body: list[OrderItemIn]):
        """Só enquanto o pedido está pendente; depois de confirmado cria-se outro."""
        def work(tx):
            if order_view(tx, order_id)["status"] != "pending":
                raise DomainError(409, "order_locked", "O pedido já foi confirmado; cria um novo.")
            insert_items(tx, order_id, body)
            tx.all("UPDATE orders SET updated_at = ? WHERE order_id = ?", now(), order_id)
            return announce(tx, "order.updated", order_id)
        return db.write(work)

    def change_status(order_id: int, status: str) -> dict:
        def work(tx):
            order = order_view(tx, order_id)
            current = order["status"]
            if status not in TRANSITIONS[current]:
                raise DomainError(409, "invalid_transition",
                                  f"Um pedido {current} não pode passar a {status}.",
                                  allowed=sorted(TRANSITIONS[current]))
            restore = current == "confirmed" and status == "cancelled"
            if status == "confirmed":
                confirm(tx, order_id)
            else:
                tx.all("UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                       status, now(), order_id)
                if restore:
                    domain.restore_order(tx, order_id, day_of(tx))
            if status in ("paid", "cancelled") and not table_view(tx, order["table_id"])["open_orders"]:
                tx.all("UPDATE tables SET status = 'free' WHERE table_id = ?", order["table_id"])
            result = announce(tx, "order.updated", order_id)
            if restore or status == "confirmed":
                sold(tx, result, "order.cancelled" if restore else "order.confirmed")
            return result
        return db.write(work)

    @api.patch("/orders/{order_id}", tags=["pedidos (2.ª fase)"])
    def patch_order(order_id: int, body: OrderStatusIn):
        """Muda o estado. Cancelar um pedido confirmado devolve o stock."""
        return change_status(order_id, body.status)

    @api.post("/orders/{order_id}/confirm", tags=["pedidos (2.ª fase)"])
    def confirm_order(order_id: int):
        """Abate o stock por FEFO e recalcula disponibilidade, prioridades e alertas.

        Repetir a chamada não volta a abater stock.
        """
        order = db.read(lambda tx: order_view(tx, order_id))
        return order if order["status"] == "confirmed" else change_status(order_id, "confirmed")

    # --- Lotes -------------------------------------------------------------

    @api.get("/inventory/batches", tags=["stock"])
    def batches(ingredient_id: str | None = None, storage_id: str | None = None, include_empty: bool = False):
        """Lotes por validade. `version` é a versão do inventário a indicar em cada decisão."""
        def work(tx):
            day = day_of(tx)
            where, params = ("ingredient_id = ? AND ", [ingredient_id]) if ingredient_id else ("", [])
            rows = tx.bulk(
                "batch_id, ingredient_id, quantity, received_date, expiry_date, unit_cost_eur, supplier,"
                " thermal_status, updated_at",
                f"SELECT * FROM batches WHERE {where}(? OR quantity > 0) ORDER BY expiry_date, batch_id",
                *params, int(include_empty))
            items = [batch_view(tx, b, day) for b in rows]
            return listing(tx, "inventory", [b for b in items if storage_id in (None, b["storage_id"])])
        return db.read(work)

    @api.post("/inventory/batches", status_code=201, tags=["stock"])
    def receive_batch(body: BatchIn):
        """Regista uma entrega. Com `batch_id`, repetir a chamada não duplica o lote."""
        def work(tx):
            day = day_of(tx)
            ing = need(domain.ingredients(tx).get(body.ingredient_id), "Ingrediente não encontrado.")
            if body.expiry_date < day:
                raise DomainError(422, "expired_batch", "A validade do lote já passou.")
            batch_id = body.batch_id or f"BATCH-{body.ingredient_id}-{uuid.uuid4().hex[:8]}"
            existing = tx.one("SELECT * FROM batches WHERE batch_id = ?", batch_id)
            if existing:
                if (existing["ingredient_id"], existing["expiry_date"]) != (
                        body.ingredient_id, body.expiry_date.isoformat()):
                    raise DomainError(409, "batch_exists", "Já existe outro lote com este identificador.")
                return batch_view(tx, existing, day)
            cost = ing["unit_cost_eur"] if body.unit_cost_eur is None else body.unit_cost_eur
            tx.all("INSERT INTO batches VALUES (?,?,?,?,?,?,?,'ok',?)", batch_id, body.ingredient_id,
                   round(body.quantity, 3), day.isoformat(), body.expiry_date.isoformat(), cost,
                   body.supplier, now())
            domain.receive_batch(tx, batch_id, day)
            version = domain.stock_changed(tx, settings, "batch.received", batch_id=batch_id)
            domain.record(tx, settings, "batch.received", {
                "batch_id": batch_id, "ingredient_id": body.ingredient_id, "inventory_version": version})
            return batch_view(tx, domain.batch(tx, batch_id), day)
        return db.write(work)

    @api.post("/inventory/batches/{batch_id}/discard", tags=["stock"])
    def discard(batch_id: str, body: DiscardIn):
        """Deita fora o que resta do lote e regista-o como desperdício."""
        def work(tx):
            day = day_of(tx)
            domain.discard_batch(tx, batch_id, body.reason, day)
            version = domain.stock_changed(tx, settings, "batch.discarded", batch_id=batch_id)
            lot = batch_view(tx, domain.batch(tx, batch_id), day)
            domain.record(tx, settings, "batch.discarded", {
                "batch_id": batch_id, "ingredient_id": lot["ingredient_id"], "reason": body.reason,
                "inventory_version": version})
            return lot
        return db.write(work)

    # --- Conservação -------------------------------------------------------

    @api.get("/storage/state", tags=["frigoríficos"])
    def storage_state():
        """Estado dos frigoríficos e lotes bloqueados por anomalia térmica."""
        def work(tx):
            held: dict[str, list] = {}
            for b in tx.all("SELECT batch_id, ingredient_id FROM batches"
                            " WHERE quantity > 0 AND thermal_status != 'ok' ORDER BY batch_id"):
                kind = domain.ingredients(tx)[b["ingredient_id"]]["storage_type"]
                held.setdefault(kind, []).append(b["batch_id"])
            items = [{**twin.view(tx, f), "affected_batches": held.get(f["storage_type"], [])}
                     for f in tx.all("SELECT * FROM fridges ORDER BY storage_id")]
            return listing(tx, "storage", items, inventory_version=domain.state(tx, "inventory")["version"])
        return db.read(work)

    @api.post("/storage/readings", status_code=201, tags=["frigoríficos"])
    def post_reading(body: ReadingIn):
        """Telemetria de um simulador externo (usar com SIMULATOR=false)."""
        return db.write(lambda tx: twin.ingest(tx, settings, body.storage_id, body.temperature_c,
                                               body.humidity_pct, body.door_open, body.compressor_on))

    # --- Gémeo digital -------------------------------------------------------

    @api.get("/twin/fridges", tags=["frigoríficos"])
    def fridges():
        return db.read(lambda tx: listing(tx, "storage", [twin.view(tx, f) for f in tx.all(
            "SELECT * FROM fridges ORDER BY storage_id")]))

    @api.get("/twin/fridges/{storage_id}", tags=["frigoríficos"])
    def fridge(storage_id: str):
        """Estado do frigorífico e os lotes que tem lá dentro."""
        def work(tx):
            row, day = twin.fridge(tx, storage_id), day_of(tx)
            contents = tx.all(
                "SELECT b.* FROM batches b JOIN ingredients i USING (ingredient_id)"
                " WHERE i.storage_type = ? AND b.quantity > 0 ORDER BY b.expiry_date, i.name",
                row["storage_type"])
            return {**twin.view(tx, row), "contents": [batch_view(tx, b, day) for b in contents]}
        return db.read(work)

    @api.get("/twin/fridges/{storage_id}/telemetry", tags=["frigoríficos"])
    def telemetry(storage_id: str, limit: int = Query(200, ge=1, le=2000)):
        """Últimas leituras, da mais antiga para a mais recente."""
        def work(tx):
            twin.fridge(tx, storage_id)
            rows = tx.all("SELECT temperature_c, humidity_pct, door_open, compressor_on, status, recorded_at"
                          " FROM telemetry WHERE storage_id = ? ORDER BY reading_id DESC LIMIT ?",
                          storage_id, limit)
            return listing(tx, "storage", [
                {**r, "door_open": bool(r["door_open"]), "compressor_on": bool(r["compressor_on"])}
                for r in reversed(rows)])
        return db.read(work)

    def set_anomaly(storage_id: str, kind: str | None, ticks: int) -> dict:
        def work(tx):
            twin.fridge(tx, storage_id)
            tx.all("UPDATE fridges SET anomaly = ?, anomaly_ticks = ? WHERE storage_id = ?",
                   kind, ticks, storage_id)
            return twin.view(tx, twin.fridge(tx, storage_id))
        return db.write(work)

    @api.post("/twin/fridges/{storage_id}/anomaly", tags=["frigoríficos"])
    def inject_anomaly(storage_id: str, body: AnomalyIn):
        if not settings.simulator:
            raise DomainError(409, "simulator_off", "O simulador interno está desligado.")
        return set_anomaly(storage_id, body.type, max(1, round(body.minutes / settings.minutes_per_tick)))

    @api.delete("/twin/fridges/{storage_id}/anomaly", tags=["frigoríficos"])
    def clear_anomaly(storage_id: str):
        return set_anomaly(storage_id, None, 0)

    @api.post("/twin/fridges/{storage_id}/release", tags=["frigoríficos"])
    def release(storage_id: str):
        """Um funcionário inspecionou os lotes em quarentena e aceita voltar a usá-los."""
        def work(tx):
            row = twin.fridge(tx, storage_id)
            if row["status"] == "critical":
                raise DomainError(409, "still_critical", "A temperatura ainda está acima do limite crítico.")
            tx.all("UPDATE batches SET thermal_status = 'ok', updated_at = ? WHERE thermal_status != 'ok'"
                   " AND ingredient_id IN (SELECT ingredient_id FROM ingredients"
                   " WHERE storage_type = ?)", now(), row["storage_type"])
            domain.bump(tx, "storage")
            domain.stock_changed(tx, settings, "thermal_release", storage_id=storage_id)
            return twin.view(tx, row)
        return db.write(work)

    # --- Alertas -----------------------------------------------------------

    @api.get("/alerts", tags=["alertas"])
    def alerts(active: bool = True, type: str | None = None, severity: str | None = None,
               limit: int = Query(500, ge=1, le=2000)):
        """`source` diz quem abriu o alerta: `api` (regras do backend) ou `ai`."""
        return db.read(lambda tx: listing(tx, "inventory", tx.all(
            "SELECT * FROM alerts WHERE " + ("resolved_at IS NULL" if active else "1=1") +
            " AND (? IS NULL OR type = ?) AND (? IS NULL OR severity = ?)"
            " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,"
            " alert_id DESC LIMIT ?", type, type, severity, severity, limit)))

    @api.post("/alerts/{alert_id}/ack", tags=["alertas"])
    def acknowledge(alert_id: int):
        def work(tx):
            result = need(tx.one("UPDATE alerts SET acknowledged_at = COALESCE(acknowledged_at, ?)"
                                 " WHERE alert_id = ? RETURNING *", now(), alert_id),
                          "Alerta não encontrado.")
            tx.emit("alert.acknowledged", result)
            return result
        return db.write(work)

    # --- Dashboard -------------------------------------------------------------

    @api.get("/dashboard/summary", tags=["dashboard"])
    def summary():
        def work(tx):
            day = day_of(tx)
            iso, soon = day.isoformat(), (day + timedelta(domain.config(tx)["expiring_days"])).isoformat()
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
            menu = domain.recommendations(tx, day)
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
                "fridges": [twin.view(tx, f) for f in tx.all("SELECT * FROM fridges ORDER BY storage_id")]}
        return db.read(work)

    # O histórico do dataset e os pedidos feitos na app são séries separadas.
    SALES = {
        "history": "SELECT sales_date AS day, dish_id, quantity, revenue_eur AS revenue FROM sales",
        "orders": "SELECT o.business_date AS day, oi.dish_id, oi.quantity,"
                  " oi.quantity * oi.unit_price_eur AS revenue FROM orders o"
                  f" JOIN order_items oi USING (order_id) WHERE o.status IN {SOLD_SQL}",
    }

    @api.get("/dashboard/sales", tags=["dashboard"])
    def sales(days: int = Query(30, ge=1, le=365)):
        """Vendas por dia: `history` vem do dataset, `orders` dos pedidos feitos na API."""
        def work(tx):
            day = day_of(tx)
            return {source: tx.all(
                f"SELECT day, SUM(quantity) AS servings, ROUND(SUM(revenue), 2) AS revenue_eur"
                f" FROM ({sql}) WHERE day BETWEEN ? AND ? GROUP BY day ORDER BY day",
                (day - timedelta(days - 1)).isoformat(), day.isoformat()) for source, sql in SALES.items()}
        return db.read(work)

    @api.get("/dashboard/top-dishes", tags=["dashboard"])
    def top_dishes(days: int = Query(30, ge=1, le=365), limit: int = Query(10, ge=1, le=80),
                   source: str = Query("history", pattern="^(history|orders)$")):
        def work(tx):
            day = day_of(tx)
            return listing(tx, "sales", tx.all(
                f"SELECT s.dish_id, d.name, d.category, SUM(s.quantity) AS servings,"
                f" ROUND(SUM(s.revenue), 2) AS revenue_eur FROM ({SALES[source]}) s"
                " JOIN dishes d USING (dish_id) WHERE day BETWEEN ? AND ?"
                " GROUP BY s.dish_id ORDER BY servings DESC, s.dish_id LIMIT ?",
                (day - timedelta(days - 1)).isoformat(), day.isoformat(), limit))
        return db.read(work)

    @api.get("/dashboard/stock-moves", tags=["dashboard"])
    def stock_moves(kind: str | None = Query(None, pattern="^(order|cancel|waste|receive)$"),
                    limit: int = Query(100, ge=1, le=1000)):
        """Consumo e desperdício de matérias-primas, do mais recente para o mais antigo."""
        return db.read(lambda tx: listing(tx, "inventory", tx.all(
            "SELECT m.*, i.name, i.unit FROM stock_moves m JOIN ingredients i USING (ingredient_id)"
            " WHERE (? IS NULL OR kind = ?) ORDER BY move_id DESC LIMIT ?", kind, kind, limit)))

    return api
