"""Mesas, atendimentos, pedidos e pagamentos."""

import hashlib
import io
import json
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response

from .. import domain
from ..config import Settings
from ..db import Db, now
from ..domain import DomainError, need
from ..schemas import (ItemPatch, OrderIn, OrderItemIn, OrderStatusIn, PaymentIn, SessionIn, SessionPatch,
                       TableStatusIn)
from .staff import Who, employees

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

IdempotencyKey = Annotated[str | None, Header(
    min_length=8, max_length=100, description="Repetir o pedido com a mesma chave não o duplica.")]
IfMatch = Annotated[str | None, Header(
    pattern=r'^"?\d+"?$', description="`version` do pedido que se está a alterar.")]


# --- Vistas ----------------------------------------------------------------

def with_items(tx, orders: list) -> list[dict]:
    """Junta os artigos, o total e o funcionário a uma lista de pedidos."""
    result = {o["order_id"]: {**o, "employee_name": employee_name(tx, o["employee_id"]),
                              "items": [], "total_eur": 0} for o in orders}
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


def employee_name(tx, employee_id: int | None) -> str | None:
    return employees(tx)[employee_id]["name"] if employee_id else None


def order_view(tx, order_id: int) -> dict:
    return with_items(tx, [need(tx.one("SELECT * FROM orders WHERE order_id = ?", order_id),
                                "Pedido não encontrado.")])[0]


def qr_content(settings: Settings, code: str) -> str:
    """Texto do QR Code da mesa. O código é aleatório, por isso não se adivinha o de outra mesa."""
    return f"smartrest:table:{settings.restaurant_id}:{code}"


def tables_view(tx, settings: Settings, rows: list, include_orders: bool = False) -> list[dict]:
    where, params = ("table_id = ? AND ", [rows[0]["table_id"]]) if len(rows) == 1 else ("", [])
    open_orders = with_items(tx, tx.all(
        f"SELECT * FROM orders WHERE {where}status IN {OPEN_SQL} ORDER BY order_id", *params))
    sessions = {s["table_id"]: s for s in tx.all(
        f"SELECT * FROM table_sessions WHERE {where}closed_at IS NULL", *params)}
    result = []
    for t in rows:
        mine = [o for o in open_orders if o["table_id"] == t["table_id"]]
        session = sessions.get(t["table_id"], {})
        result.append({"table_id": t["table_id"], "name": t["name"], "status": t["status"],
                       "capacity": t["capacity"], "qr_code": qr_content(settings, t["code"]),
                       **{k: session.get(k) for k in ("session_id", "customer_count", "opened_at")},
                       "open_orders": len(mine), "total_eur": round(sum(o["total_eur"] for o in mine), 2),
                       **({"orders": mine} if include_orders else {})})
    return result


def session_view(tx, row: dict) -> dict:
    """Um atendimento: todos os pedidos, pagamentos e o que falta pagar."""
    orders = with_items(tx, tx.all("SELECT * FROM orders WHERE session_id = ? ORDER BY order_id",
                                   row["session_id"]))
    payments = tx.all("SELECT payment_id, amount_eur, method, order_id, employee_id, created_at FROM payments"
                      " WHERE session_id = ? ORDER BY payment_id", row["session_id"])
    total = round(sum(o["total_eur"] for o in orders if o["status"] != "cancelled"), 2)
    paid = round(sum(p["amount_eur"] for p in payments), 2)
    return {"session_id": row["session_id"], "table_id": row["table_id"],
            "status": "closed" if row["closed_at"] else "open", "customer_count": row["customer_count"],
            "opened_at": row["opened_at"], "closed_at": row["closed_at"],
            "opened_by": row["opened_by"], "opened_by_name": employee_name(tx, row["opened_by"]),
            "closed_by": row["closed_by"], "closed_by_name": employee_name(tx, row["closed_by"]),
            "orders": orders, "payments": payments, "total_eur": total, "paid_eur": paid,
            "due_eur": round(total - paid, 2)}


def once(tx, key: str | None, who: dict, route: str, body, work) -> dict:
    """Executa ``work`` uma só vez por chave; as repetições recebem a primeira resposta."""
    if not key:
        return work()
    key = f"{who['employee_id'] or 0}:{route}:{key}"
    text = json.dumps([b.model_dump(mode="json") for b in body] if isinstance(body, list)
                      else body.model_dump(mode="json"), sort_keys=True)
    body_hash = hashlib.sha256(text.encode()).hexdigest()
    known = tx.one("SELECT * FROM idempotency WHERE key = ?", key)
    if known and known["body_hash"] != body_hash:
        raise DomainError(409, "idempotency_conflict", "Esta Idempotency-Key já foi usada noutro pedido.")
    if known:
        return json.loads(known["response"])
    result = work()
    tx.all("INSERT INTO idempotency (key, body_hash, response, created_at) VALUES (?,?,?,?)",
           key, body_hash, json.dumps(result, ensure_ascii=False), now())
    tx.all("DELETE FROM idempotency WHERE seq <= (SELECT MAX(seq) FROM idempotency) - 1000")
    return result


def routes(db: Db, settings: Settings) -> APIRouter:
    api = APIRouter()

    def day_of(tx):
        return domain.today(tx, settings)

    def listing(tx, area: str, items: list, **extra) -> dict:
        return domain.envelope(tx, settings, area, items, **extra)

    def table_view(tx, table_id: int, include_orders: bool = False) -> dict:
        row = need(tx.one("SELECT * FROM tables WHERE table_id = ?", table_id), "Mesa não encontrada.")
        return tables_view(tx, settings, [row], include_orders)[0]

    def set_table(tx, table_id: int, status: str) -> dict:
        tx.all("UPDATE tables SET status = ? WHERE table_id = ?", status, table_id)
        result = table_view(tx, table_id)
        tx.emit("table.updated", result)
        return result

    # --- Mesas -----------------------------------------------------------

    @api.get("/tables", tags=["mesas"])
    def tables():
        return db.read(lambda tx: listing(tx, "sales", tables_view(
            tx, settings, tx.all("SELECT * FROM tables ORDER BY table_id"))))

    @api.get("/tables/resolve", tags=["mesas"])
    def resolve_table(qr: str = Query(max_length=300, description="Texto lido do QR Code, tal como veio.")):
        """Mesa a que pertence um QR Code. 403 se for de outro restaurante."""
        parts = qr.strip().split(":")
        if len(parts) != 4 or parts[:2] != ["smartrest", "table"]:
            raise DomainError(422, "invalid_qr", "Este QR Code não é de uma mesa.")
        if parts[2] != settings.restaurant_id:
            raise DomainError(403, "wrong_restaurant", "Esta mesa é de outro restaurante.")

        def work(tx):
            table_id = need(tx.value("SELECT table_id FROM tables WHERE code = ?", parts[3]),
                            "Mesa não encontrada.")
            return table_view(tx, table_id, include_orders=True)
        return db.read(work)

    @api.get("/tables/{table_id}", tags=["mesas"])
    def table(table_id: int):
        return db.read(lambda tx: table_view(tx, table_id, include_orders=True))

    @api.get("/tables/{table_id}/qr.svg", tags=["mesas"], response_class=Response,
             responses={200: {"content": {"image/svg+xml": {}}}})
    def table_qr(table_id: int):
        """Imagem do QR Code, para imprimir."""
        import segno  # só é preciso aqui

        out = io.BytesIO()
        segno.make(db.read(lambda tx: table_view(tx, table_id))["qr_code"], error="m", micro=False).save(
            out, kind="svg", scale=10, border=4, light="white")
        return Response(out.getvalue(), media_type="image/svg+xml")

    @api.patch("/tables/{table_id}", tags=["mesas"])
    def patch_table(table_id: int, body: TableStatusIn, who: Who):
        """Ocupar uma mesa abre um atendimento; libertá-la fecha-o."""
        def work(tx):
            current = table_view(tx, table_id)
            if current["open_orders"] and body.status != "occupied":
                raise DomainError(409, "open_orders", "A mesa ainda tem pedidos em aberto.")
            if body.status == "occupied":
                ensure_session(tx, table_id, who)
            elif current["session_id"]:
                end_session(tx, current["session_id"], who)
            return set_table(tx, table_id, body.status)
        return db.write(work)

    # --- Atendimentos ------------------------------------------------------

    def open_session(tx, table_id: int, who: dict, customers: int | None, automatic: bool) -> int:
        return tx.value(
            "INSERT INTO table_sessions (table_id, customer_count, automatic, opened_at, opened_by)"
            " VALUES (?,?,?,?,?) RETURNING session_id",
            table_id, customers, int(automatic), now(), who["employee_id"])

    def ensure_session(tx, table_id: int, who: dict) -> int:
        """Atendimento aberto da mesa. Se não houver, abre um que fecha sozinho com o último pedido."""
        return (tx.value("SELECT session_id FROM table_sessions WHERE table_id = ? AND closed_at IS NULL", table_id)
                or open_session(tx, table_id, who, None, automatic=True))

    def end_session(tx, session_id: int, who: dict) -> None:
        tx.all("UPDATE table_sessions SET closed_at = ?, closed_by = ? WHERE session_id = ?",
               now(), who["employee_id"], session_id)

    def session_row(tx, session_id: int, must_be_open: bool = False) -> dict:
        row = need(tx.one("SELECT * FROM table_sessions WHERE session_id = ?", session_id),
                   "Atendimento não encontrado.")
        if must_be_open and row["closed_at"]:
            raise DomainError(409, "session_closed", "Este atendimento já foi fechado.")
        return row

    @api.post("/tables/{table_id}/sessions", status_code=201, tags=["atendimentos"])
    def create_session(table_id: int, body: SessionIn, who: Who):
        """Abre um atendimento. A mesa fica ocupada até ele ser fechado."""
        def work(tx):
            current = table_view(tx, table_id)
            if current["session_id"]:
                raise DomainError(409, "session_open", "A mesa já tem um atendimento aberto.",
                                  session_id=current["session_id"])
            session_id = open_session(tx, table_id, who, body.customer_count, automatic=False)
            set_table(tx, table_id, "occupied")
            return session_view(tx, session_row(tx, session_id))
        return db.write(work)

    @api.get("/sessions", tags=["atendimentos"])
    def sessions(table_id: int | None = None, open_only: bool = False, limit: int = Query(50, ge=1, le=200)):
        """Do mais recente para o mais antigo. Os pedidos vêm em `/sessions/{id}`."""
        return db.read(lambda tx: listing(tx, "sales", [
            {k: v for k, v in s.items() if k != "automatic"} for s in tx.all(
                "SELECT * FROM table_sessions WHERE (? IS NULL OR table_id = ?) AND (? = 0 OR closed_at IS NULL)"
                " ORDER BY session_id DESC LIMIT ?", table_id, table_id, int(open_only), limit)]))

    @api.get("/sessions/{session_id}", tags=["atendimentos"])
    def session(session_id: int):
        """Histórico de pedidos e pagamentos do atendimento."""
        return db.read(lambda tx: session_view(tx, session_row(tx, session_id)))

    @api.patch("/sessions/{session_id}", tags=["atendimentos"])
    def patch_session(session_id: int, body: SessionPatch):
        def work(tx):
            row = session_row(tx, session_id, must_be_open=True)
            tx.all("UPDATE table_sessions SET customer_count = ? WHERE session_id = ?",
                   body.customer_count, session_id)
            tx.emit("table.updated", table_view(tx, row["table_id"]))
            return session_view(tx, session_row(tx, session_id))
        return db.write(work)

    @api.post("/sessions/{session_id}/close", tags=["atendimentos"])
    def close_session(session_id: int, who: Who):
        """Fecha o atendimento e liberta a mesa. Os pedidos entregues passam a pagos."""
        def work(tx):
            row = session_row(tx, session_id, must_be_open=True)
            current = session_view(tx, row)
            if any(o["status"] not in ("delivered", "paid", "cancelled") for o in current["orders"]):
                raise DomainError(409, "open_orders", "Ainda há pedidos por entregar.")
            if current["due_eur"] > 0:
                raise DomainError(409, "payment_due", "Ainda falta pagar.", due_eur=current["due_eur"])
            for o in current["orders"]:
                if o["status"] == "delivered":
                    tx.all("UPDATE orders SET status = 'paid', updated_at = ? WHERE order_id = ?",
                           now(), o["order_id"])
                    announce(tx, "order.updated", o["order_id"])
            end_session(tx, session_id, who)
            set_table(tx, row["table_id"], "free")
            return session_view(tx, session_row(tx, session_id))
        return db.write(work)

    # --- Pagamentos ----------------------------------------------------------

    def pay(tx, session_id: int, amount: float, method: str, order_id: int | None, who: dict) -> None:
        tx.all("INSERT INTO payments (session_id, order_id, amount_eur, method, employee_id, business_date,"
               " created_at) VALUES (?,?,?,?,?,?,?)", session_id, order_id, amount, method,
               who["employee_id"], day_of(tx).isoformat(), now())

    @api.post("/sessions/{session_id}/payments", status_code=201, tags=["atendimentos"])
    def add_payment(session_id: int, body: PaymentIn, who: Who, idempotency_key: IdempotencyKey = None):
        """Regista um pagamento, total ou parcial. Não cobra nada: só guarda o que foi recebido."""
        def work(tx):
            def register():
                due = session_view(tx, session_row(tx, session_id, must_be_open=True))["due_eur"]
                if body.amount_eur > due:
                    raise DomainError(409, "overpayment", "O valor é maior do que o que falta pagar.", due_eur=due)
                if body.order_id is not None and not tx.one(
                        "SELECT 1 FROM orders WHERE order_id = ? AND session_id = ?", body.order_id, session_id):
                    raise DomainError(404, "not_found", "O pedido não é deste atendimento.")
                pay(tx, session_id, body.amount_eur, body.method, body.order_id, who)
                return session_view(tx, session_row(tx, session_id))
            return once(tx, idempotency_key, who, f"payment:{session_id}", body, register)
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
        """Avisa a app e a dashboard. Cada alteração sobe a versão do pedido."""
        if event == "order.updated":
            tx.all("UPDATE orders SET version = version + 1 WHERE order_id = ?", order_id)
        order = order_view(tx, order_id)
        tx.emit(event, order)
        tx.emit("table.updated", table_view(tx, order["table_id"]))
        return order

    def check_version(order: dict, if_match: str | None) -> None:
        if if_match and int(if_match.strip('"')) != order["version"]:
            raise DomainError(412, "version_conflict", "O pedido foi alterado entretanto por outra pessoa.",
                              current_version=order["version"])

    def pending_order(tx, order_id: int, if_match: str | None) -> dict:
        order = order_view(tx, order_id)
        check_version(order, if_match)
        if order["status"] != "pending":
            raise DomainError(409, "order_locked", "O pedido já foi confirmado; cria um novo.")
        return order

    def insert_items(tx, order_id: int, items: list[OrderItemIn]) -> None:
        for item in items:
            dish = need(domain.dishes(tx).get(item.dish_id), f"Prato {item.dish_id} não encontrado.")
            if not dish["enabled"]:
                raise DomainError(409, "dish_unavailable", f"{dish['name']} não está disponível.")
            # O preço vem sempre da base de dados, nunca do cliente.
            tx.all("INSERT INTO order_items (order_id, dish_id, quantity, unit_price_eur, notes)"
                   " VALUES (?,?,?,?,?)", order_id, item.dish_id, item.quantity, dish["price_eur"], item.notes)

    @api.get("/orders", tags=["pedidos"])
    def orders(status: str | None = None, table_id: int | None = None, session_id: int | None = None,
               employee_id: int | None = None, open_only: bool = False, limit: int = Query(100, ge=1, le=500)):
        sql, params = "SELECT * FROM orders WHERE 1=1", []
        for field, value in (("status", status), ("table_id", table_id), ("session_id", session_id),
                             ("employee_id", employee_id)):
            if value is not None:
                sql, params = f"{sql} AND {field} = ?", [*params, value]
        if open_only:
            sql += f" AND status IN {OPEN_SQL}"
        return db.read(lambda tx: listing(tx, "sales", with_items(tx, tx.all(
            sql + " ORDER BY order_id DESC LIMIT ?", *params, limit))))

    @api.post("/orders", status_code=201, tags=["pedidos"])
    def create_order(body: OrderIn, who: Who, idempotency_key: IdempotencyKey = None):
        """O pedido fica no atendimento aberto da mesa e em nome do funcionário que o fez."""
        def work(tx):
            def create():
                table_view(tx, body.table_id)
                order_id = tx.value(
                    "INSERT INTO orders (table_id, session_id, employee_id, business_date, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?) RETURNING order_id", body.table_id,
                    ensure_session(tx, body.table_id, who), who["employee_id"], day_of(tx).isoformat(),
                    now(), now())
                insert_items(tx, order_id, body.items)
                tx.all("UPDATE tables SET status = 'occupied' WHERE table_id = ?", body.table_id)
                if body.confirm:
                    confirm(tx, order_id)
                result = announce(tx, "order.created", order_id)
                if body.confirm:
                    sold(tx, result, "order.confirmed")
                return result
            return once(tx, idempotency_key, who, "order", body, create)
        return db.write(work)

    @api.get("/orders/{order_id}", tags=["pedidos"])
    def get_order(order_id: int):
        return db.read(lambda tx: order_view(tx, order_id))

    @api.post("/orders/{order_id}/items", status_code=201, tags=["pedidos"])
    def add_items(order_id: int, body: list[OrderItemIn], who: Who, idempotency_key: IdempotencyKey = None,
                  if_match: IfMatch = None):
        """Só enquanto o pedido está pendente; depois de confirmado cria-se outro."""
        def work(tx):
            def add():
                pending_order(tx, order_id, if_match)
                insert_items(tx, order_id, body)
                tx.all("UPDATE orders SET updated_at = ? WHERE order_id = ?", now(), order_id)
                return announce(tx, "order.updated", order_id)
            return once(tx, idempotency_key, who, f"items:{order_id}", body, add)
        return db.write(work)

    def change_item(order_id: int, item_id: int, if_match: str | None, change) -> dict:
        def work(tx):
            order = pending_order(tx, order_id, if_match)
            need(next((i for i in order["items"] if i["item_id"] == item_id), None),
                 "Linha do pedido não encontrada.")
            change(tx, order)
            tx.all("UPDATE orders SET updated_at = ? WHERE order_id = ?", now(), order_id)
            return announce(tx, "order.updated", order_id)
        return db.write(work)

    @api.patch("/orders/{order_id}/items/{item_id}", tags=["pedidos"])
    def patch_item(order_id: int, item_id: int, body: ItemPatch, if_match: IfMatch = None):
        """Muda a quantidade ou as observações de uma linha. Só com o pedido pendente."""
        def change(tx, order):
            for field in body.model_fields_set:
                tx.all(f"UPDATE order_items SET {field} = ? WHERE item_id = ?", getattr(body, field), item_id)
        return change_item(order_id, item_id, if_match, change)

    @api.delete("/orders/{order_id}/items/{item_id}", tags=["pedidos"])
    def delete_item(order_id: int, item_id: int, if_match: IfMatch = None):
        """Remove uma linha e devolve o pedido. Para tirar a última, cancela-se o pedido."""
        def change(tx, order):
            if len(order["items"]) == 1:
                raise DomainError(409, "last_item", "É a única linha; cancela o pedido.")
            tx.all("DELETE FROM order_items WHERE item_id = ?", item_id)
        return change_item(order_id, item_id, if_match, change)

    def change_status(order_id: int, status: str, who: dict, if_match: str | None = None,
                      method: str = "unspecified") -> dict:
        def work(tx):
            order = order_view(tx, order_id)
            check_version(order, if_match)
            current = order["status"]
            if status not in TRANSITIONS[current]:
                raise DomainError(409, "invalid_transition",
                                  f"Um pedido {current} não pode passar a {status}.",
                                  allowed=sorted(TRANSITIONS[current]))
            restore = current == "confirmed" and status == "cancelled"
            if status == "paid" and order["session_id"]:
                # Regista o que ainda não estava coberto por pagamentos parciais.
                due = session_view(tx, session_row(tx, order["session_id"]))["due_eur"]
                if min(due, order["total_eur"]) > 0:
                    pay(tx, order["session_id"], min(due, order["total_eur"]), method, order_id, who)
            if status == "confirmed":
                confirm(tx, order_id)
            else:
                tx.all("UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                       status, now(), order_id)
                if restore:
                    domain.restore_order(tx, order_id, day_of(tx))
            if status in ("paid", "cancelled"):
                release_table(tx, order, who)
            result = announce(tx, "order.updated", order_id)
            if restore or status == "confirmed":
                sold(tx, result, "order.cancelled" if restore else "order.confirmed")
            return result
        return db.write(work)

    def release_table(tx, order: dict, who: dict) -> None:
        """Sem pedidos em aberto a mesa fica livre, a não ser que o atendimento tenha sido aberto à mão."""
        if table_view(tx, order["table_id"])["open_orders"]:
            return
        if order["session_id"]:
            session = session_row(tx, order["session_id"])
            if not session["automatic"]:
                return
            end_session(tx, order["session_id"], who)
        tx.all("UPDATE tables SET status = 'free' WHERE table_id = ?", order["table_id"])

    @api.patch("/orders/{order_id}", tags=["pedidos"])
    def patch_order(order_id: int, body: OrderStatusIn, who: Who, if_match: IfMatch = None):
        """Muda o estado. Cancelar um pedido confirmado devolve o stock."""
        return change_status(order_id, body.status, who, if_match, body.payment_method)

    @api.post("/orders/{order_id}/confirm", tags=["pedidos"])
    def confirm_order(order_id: int, who: Who, if_match: IfMatch = None):
        """Abate o stock por FEFO e recalcula disponibilidade, prioridades e alertas.

        Repetir a chamada não volta a abater stock.
        """
        order = db.read(lambda tx: order_view(tx, order_id))
        return order if order["status"] == "confirmed" else change_status(order_id, "confirmed", who, if_match)

    return api
