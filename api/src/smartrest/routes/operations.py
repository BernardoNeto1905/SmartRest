"""Stock, frigoríficos, alertas e dashboard."""

import uuid
from datetime import timedelta

from fastapi import APIRouter, Query

from .. import domain, twin
from ..config import Settings
from ..db import Db, now
from ..domain import DomainError, need
from ..schemas import AnomalyIn, BatchIn, DiscardIn, ReadingIn
from .staff import employees

SOLD_SQL = "('confirmed','preparing','ready','delivered','paid')"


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

    @api.get("/dashboard/employees", tags=["dashboard"])
    def employee_stats(days: int = Query(30, ge=1, le=365)):
        """Pedidos confirmados, vendas e pagamentos recebidos por funcionário.

        `employee_id` nulo junta o que foi feito com a chave da API, sem login.
        """
        def work(tx):
            day = day_of(tx)
            period = (day - timedelta(days - 1)).isoformat(), day.isoformat()
            received = tx.pairs("SELECT employee_id, ROUND(SUM(amount_eur), 2) FROM payments"
                                " WHERE business_date BETWEEN ? AND ? GROUP BY employee_id", *period)
            sold = {r["employee_id"]: r for r in tx.all(
                "SELECT o.employee_id, COUNT(DISTINCT o.order_id) AS orders, SUM(i.quantity) AS servings,"
                " ROUND(SUM(i.quantity * i.unit_price_eur), 2) AS revenue_eur FROM orders o"
                f" JOIN order_items i USING (order_id) WHERE o.status IN {SOLD_SQL}"
                " AND o.business_date BETWEEN ? AND ? GROUP BY o.employee_id", *period)}
            nothing = {"orders": 0, "servings": 0, "revenue_eur": 0}
            items = [{**sold.get(e, nothing), "employee_id": e, "name": e and employees(tx)[e]["name"],
                      "payments_eur": received.get(e, 0)} for e in {*sold, *received}]
            return listing(tx, "sales", sorted(items, key=lambda r: (-r["revenue_eur"], r["employee_id"] or 0)))
        return db.read(work)

    @api.get("/dashboard/stock-moves", tags=["dashboard"])
    def stock_moves(kind: str | None = Query(None, pattern="^(order|cancel|waste|receive)$"),
                    limit: int = Query(100, ge=1, le=1000)):
        """Consumo e desperdício de matérias-primas, do mais recente para o mais antigo."""
        return db.read(lambda tx: listing(tx, "inventory", tx.all(
            "SELECT m.*, i.name, i.unit FROM stock_moves m JOIN ingredients i USING (ingredient_id)"
            " WHERE (? IS NULL OR kind = ?) ORDER BY move_id DESC LIMIT ?", kind, kind, limit)))

    return api
