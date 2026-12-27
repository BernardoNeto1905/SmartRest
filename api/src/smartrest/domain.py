"""Regras de negócio: stock FEFO, previsão, alertas e índice de prioridade Si."""

import json
from datetime import date, timedelta

from .config import Settings
from .db import Tx, now
from .tracing import span

# Um lote só pode ser usado se não expirou nem está em quarentena térmica. Parâmetro: o dia.
USABLE = "quantity > 0 AND expiry_date >= ? AND thermal_status = 'ok'"


class DomainError(Exception):
    def __init__(self, status: int, code: str, message: str, **details):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def need(row, message: str):
    if not row:
        raise DomainError(404, "not_found", message)
    return row


def today(tx: Tx, settings: Settings) -> date:
    return settings.business_date(tx.cached(
        "snapshot", lambda: tx.value("SELECT value FROM meta WHERE key = 'snapshot_date'")))


def days_left(expiry: str, day: date) -> int:
    return (date.fromisoformat(expiry) - day).days


def ingredients(tx: Tx) -> dict[str, dict]:
    return tx.cached("ingredients", lambda: {
        r["ingredient_id"]: r for r in tx.all("SELECT * FROM ingredients ORDER BY ingredient_id")})


def dishes(tx: Tx) -> dict[str, dict]:
    return tx.cached("dishes", lambda: {
        r["dish_id"]: r for r in tx.all("SELECT * FROM dishes ORDER BY dish_id")})


def recipes(tx: Tx) -> dict[str, list[dict]]:
    def load():
        result: dict[str, list] = {}
        for r in tx.all("SELECT * FROM recipe_lines ORDER BY dish_id, line_number"):
            result.setdefault(r["dish_id"], []).append(r)
        return result
    return tx.cached("recipes", load)


# --- Stock -----------------------------------------------------------------

def _move(tx, batch, quantity: float, kind: str, day: date, order_id=None, reason=None) -> None:
    tx.all("INSERT INTO stock_moves (batch_id, ingredient_id, quantity, kind, order_id, reason,"
           " cost_eur, business_date, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
           batch["batch_id"], batch["ingredient_id"], round(quantity, 3), kind, order_id, reason,
           round(abs(quantity) * batch["unit_cost_eur"], 4), day.isoformat(), now())


def consume_order(tx, order_id: int, day: date) -> None:
    """Abate FEFO de todos os ingredientes do pedido. Falha por inteiro se faltar algum."""
    with span("stock.abate_fefo", **{"smartrest.pedido": order_id}) as s:
        needed: dict[str, float] = {}
        for item in tx.all("SELECT dish_id, quantity FROM order_items WHERE order_id = ?", order_id):
            for line in recipes(tx)[item["dish_id"]]:
                needed[line["ingredient_id"]] = (needed.get(line["ingredient_id"], 0)
                                                 + line["quantity"] * item["quantity"])
        lots: dict[str, list] = {}
        for b in tx.all(f"SELECT * FROM batches WHERE {USABLE}"
                        " AND ingredient_id IN (SELECT value FROM json_each(?))"
                        " ORDER BY expiry_date, received_date, batch_id",
                        day.isoformat(), json.dumps(list(needed))):
            lots.setdefault(b["ingredient_id"], []).append(b)
        missing = []
        for ing, amount in sorted(needed.items()):
            have = sum(b["quantity"] for b in lots.get(ing, []))
            if have + 1e-6 < amount:
                info = ingredients(tx)[ing]
                missing.append({"ingredient_id": ing, "name": info["name"], "unit": info["unit"],
                                "needed": round(amount, 3), "available": round(have, 3)})
        s.set(**{"smartrest.ingredientes": len(needed), "smartrest.em_falta": len(missing)})
        if missing:
            raise DomainError(409, "insufficient_stock", "Não há stock utilizável para este pedido.",
                              missing=missing)
        for ing, amount in sorted(needed.items()):
            left = round(amount, 3)
            for batch in lots[ing]:
                taken = min(left, batch["quantity"])
                tx.all("UPDATE batches SET quantity = ROUND(quantity - ?, 3) WHERE batch_id = ?",
                       taken, batch["batch_id"])
                _move(tx, batch, -taken, "order", day, order_id)
                left = round(left - taken, 3)
                if left <= 0:
                    break


def restore_order(tx, order_id: int, day: date) -> None:
    """Devolve aos mesmos lotes o que um pedido cancelado tinha abatido."""
    with span("stock.devolver", **{"smartrest.pedido": order_id}):
        for m in tx.all("SELECT m.quantity AS moved, b.* FROM stock_moves m JOIN batches b USING (batch_id)"
                        " WHERE m.order_id = ? AND m.kind = 'order' ORDER BY m.move_id", order_id):
            tx.all("UPDATE batches SET quantity = ROUND(quantity + ?, 3) WHERE batch_id = ?",
                   -m["moved"], m["batch_id"])
            _move(tx, m, -m["moved"], "cancel", day, order_id)


def batch(tx, batch_id: str) -> dict:
    return need(tx.one("SELECT * FROM batches WHERE batch_id = ?", batch_id), "Lote não encontrado.")


def discard_batch(tx, batch_id: str, reason: str, day: date) -> None:
    lot = batch(tx, batch_id)
    if lot["quantity"] <= 0:
        raise DomainError(409, "empty_batch", "O lote já está vazio.")
    tx.all("UPDATE batches SET quantity = 0 WHERE batch_id = ?", batch_id)
    _move(tx, lot, -lot["quantity"], "waste", day, reason=reason)


def receive_batch(tx, batch_id: str, day: date) -> None:
    lot = batch(tx, batch_id)
    _move(tx, lot, lot["quantity"], "receive", day)


def stock_changed(tx, settings: Settings, cause: str, **extra) -> None:
    """Avisa os clientes de que o stock mudou e reavalia os alertas."""
    tx.forget("fridge_counts")
    tx.emit("inventory.changed", {"cause": cause, **extra})
    tx.emit("menu.changed", {"cause": cause})
    sync_alerts(tx, settings)


# --- Previsão --------------------------------------------------------------

def forecast(tx, settings: Settings, day: date) -> list[dict]:
    """Previsões do módulo de IA; onde não existirem, média móvel de 7 dias."""
    days = [(day + timedelta(n)).isoformat() for n in range(1, settings.horizon_days + 1)]
    stored = {(r["dish_id"], r["forecast_for"]): r for r in tx.all(
        "SELECT * FROM forecasts WHERE forecast_for BETWEEN ? AND ?", days[0], days[-1])}
    cutoff = tx.value("SELECT MAX(sales_date) FROM sales WHERE sales_date <= ?", day.isoformat())
    average = {}
    if cutoff:
        start = (date.fromisoformat(cutoff) - timedelta(6)).isoformat()
        average = tx.pairs("SELECT dish_id, SUM(quantity) / 7.0 FROM sales"
                           " WHERE sales_date BETWEEN ? AND ? GROUP BY dish_id", start, cutoff)
    return [stored.get((dish_id, target)) or {
                "dish_id": dish_id, "forecast_for": target, "horizon_days": n,
                "predicted_servings": round(average.get(dish_id, 0), 2),
                "model_version": "baseline-sma7", "generated_at": None, "data_cutoff": cutoff}
            for dish_id in dishes(tx) for n, target in enumerate(days, 1)]


def ingredient_demand(tx, settings: Settings, day: date) -> dict[str, float]:
    """Quantidade de cada ingrediente necessária para o horizonte de previsão."""
    def load():
        with span("previsao.ingredientes"):
            servings: dict[str, float] = {}
            for f in forecast(tx, settings, day):
                servings[f["dish_id"]] = servings.get(f["dish_id"], 0) + f["predicted_servings"]
            demand: dict[str, float] = {}
            for dish_id, lines in recipes(tx).items():
                for r in lines:
                    demand[r["ingredient_id"]] = (demand.get(r["ingredient_id"], 0)
                                                  + r["quantity"] * servings.get(dish_id, 0))
            return demand
    return tx.cached(("demand", day), load)


# --- Índice de prioridade Si = w1·E + w2·Q + w3·M − w4·O ---------------------

def weights(tx) -> dict[str, float]:
    return {k: float(v) for k, v in tx.pairs(
        "SELECT key, value FROM meta WHERE key IN ('w1','w2','w3') ORDER BY key").items()}


def ranked_menu(tx, settings: Settings, day: date) -> list[dict]:
    with span("menu.ordenar") as s:
        menu = _ranked_menu(tx, settings, day)
        s.set(**{"smartrest.pratos_disponiveis": sum(d["available"] for d in menu)})
        return menu


def _ranked_menu(tx, settings: Settings, day: date) -> list[dict]:
    w = weights(tx)
    demand = ingredient_demand(tx, settings, day)
    names, lines_of, catalog = ingredients(tx), recipes(tx), dishes(tx)
    stock = dict.fromkeys(names, 0.0)
    next_expiry: dict[str, str] = {}
    for r in tx.bulk("ingredient_id, stock, expiry",
                     "SELECT ingredient_id, SUM(quantity) AS stock, MIN(expiry_date) AS expiry"
                     f" FROM batches WHERE {USABLE} GROUP BY ingredient_id", day.isoformat()):
        stock[r["ingredient_id"]], next_expiry[r["ingredient_id"]] = r["stock"], r["expiry"]
    blocked = {r["ingredient_id"] for r in tx.all(
        "SELECT DISTINCT ingredient_id FROM batches WHERE quantity > 0 AND thermal_status != 'ok'")}

    margin = {i: 1 - sum(r["cost_eur"] for r in lines_of[i]) / d["price_eur"] for i, d in catalog.items()}
    low, high = min(margin.values()), max(margin.values())

    def expiry_term(ing: str) -> float:
        if ing not in next_expiry:
            return 0.0
        return max(0.0, min(1.0, 1 - days_left(next_expiry[ing], day) / settings.expiry_window_days))

    def excess_term(ing: str) -> float:
        return max(0.0, 1 - demand.get(ing, 0) / stock[ing]) if stock[ing] > 0 else 0.0

    menu = []
    for dish_id, d in catalog.items():
        lines = lines_of[dish_id]
        servings = min(int((stock[r["ingredient_id"]] + 1e-6) // r["quantity"]) for r in lines)
        e = sum(expiry_term(r["ingredient_id"]) for r in lines) / len(lines)
        q = sum(excess_term(r["ingredient_id"]) for r in lines) / len(lines)
        m = (margin[dish_id] - low) / (high - low) if high > low else 0.0
        available = bool(d["enabled"]) and servings > 0
        reasons = [] if d["enabled"] else ["disabled"]
        for r in lines:
            ing = r["ingredient_id"]
            if stock[ing] + 1e-6 < r["quantity"]:
                reasons.append(("thermal_quarantine:" if ing in blocked else "out_of_stock:") + ing)
            elif available and days_left(next_expiry[ing], day) <= settings.expiring_days:
                reasons.append(f"expiring:{ing}")
        menu.append({
            "id": dish_id, "name": d["name"], "category": d["category"],
            "description": d["description"], "price": d["price_eur"], "calories": d["kcal"],
            "allergens": [a for a in (d["allergens"] or "").split(";") if a],
            "ingredients": [{"id": r["ingredient_id"], "name": names[r["ingredient_id"]]["name"],
                             "quantity": r["quantity"], "unit": r["unit"],
                             "estimatedCost": r["cost_eur"]} for r in lines],
            "image": d["image_path"], "model3D": d["model_path"],
            "available": available, "servingsLeft": servings,
            # O_i = ∞ em JSON: score nulo e available=false.
            "score": round(w["w1"] * e + w["w2"] * q + w["w3"] * m, 4) if available else None,
            "scoreTerms": {"E": round(e, 4), "Q": round(q, 4), "M": round(m, 4),
                           "O": 0 if available else None},
            "reasons": reasons})
    menu.sort(key=lambda x: (not x["available"], -(x["score"] or 0), x["id"]))
    for position, dish in enumerate(menu, 1):
        dish["position"] = position
    return menu


# --- Alertas ---------------------------------------------------------------

def _wanted_alerts(tx, settings: Settings, day: date) -> dict[str, dict]:
    wanted: dict[str, dict] = {}

    def add(kind, severity, reason, ingredient=None, batch=None, fridge=None):
        wanted[f"{kind}:{batch or ingredient or fridge}"] = {
            "type": kind, "severity": severity, "reason": reason, "ingredient_id": ingredient,
            "batch_id": batch, "fridge_id": fridge}

    names = ingredients(tx)
    lots = tx.bulk("batch_id, ingredient_id, quantity, expiry_date, thermal_status",
                   "SELECT * FROM batches WHERE quantity > 0")
    stock = dict.fromkeys(names, 0.0)
    held: dict[str, int] = {}
    for b in lots:
        info, left = names[b["ingredient_id"]], days_left(b["expiry_date"], day)
        if b["thermal_status"] != "ok":
            held[info["storage_type"]] = held.get(info["storage_type"], 0) + 1
        elif left >= 0:
            stock[b["ingredient_id"]] += b["quantity"]
        label = f"{info['name']} ({b['quantity']:g} {info['unit']})"
        if left < 0:
            add("expired", "critical", f"{label} expirou em {b['expiry_date']}.",
                b["ingredient_id"], b["batch_id"])
        elif left <= settings.expiring_days:
            add("expiring", "warning", f"{label} expira em {b['expiry_date']}.",
                b["ingredient_id"], b["batch_id"])
    demand = ingredient_demand(tx, settings, day)
    for ing, i in names.items():
        have, needed = round(stock[ing], 3), demand.get(ing, 0)
        amount = f"{have:g} {i['unit']}"
        if have <= 0:
            add("stockout", "critical", f"{i['name']} sem stock utilizável.", ing)
        elif have <= i["reorder_threshold"]:
            add("low_stock", "warning",
                f"{i['name']} abaixo do mínimo: {amount} (mínimo {i['reorder_threshold']:g}).", ing)
        elif have < needed:
            add("forecast_shortage", "warning",
                f"{i['name']}: {amount} não cobre a procura prevista de "
                f"{needed:.0f} {i['unit']} em {settings.horizon_days} dias.", ing)
        elif have > i["target_stock"]:
            add("excess_stock", "info",
                f"{i['name']} acima do alvo: {amount} (alvo {i['target_stock']:g}).", ing)
    for f in tx.all("SELECT * FROM fridges"):
        fid = f["fridge_id"]
        if f["status"] == "critical":
            add("temperature_critical", "critical",
                f"{f['name']} acima do limite crítico de {f['critical_c']:g} °C.", fridge=fid)
        elif f["status"] == "warning":
            add("temperature_high", "warning", f"{f['name']} acima de {f['warn_c']:g} °C.", fridge=fid)
        if f["door_open"]:
            add("door_open", "warning", f"Porta aberta: {f['name']}.", fridge=fid)
        if f["storage_type"] in held:
            add("thermal_quarantine", "critical",
                f"{held[f['storage_type']]} lotes em quarentena térmica: {f['name']}.", fridge=fid)
    return wanted


def sync_alerts(tx, settings: Settings) -> None:
    """Abre os alertas novos e resolve os que já não se aplicam."""
    with span("alertas.avaliar") as s:
        wanted = _wanted_alerts(tx, settings, today(tx, settings))
        active = {r["alert_key"]: r for r in tx.bulk(
            "alert_id, alert_key, type, severity, ingredient_id, batch_id, fridge_id, reason,"
            " observed_at, acknowledged_at, resolved_at",
            "SELECT * FROM alerts WHERE resolved_at IS NULL")}
        opened = resolved = 0
        stamp = now()
        for key, row in active.items():
            if key not in wanted:
                tx.all("UPDATE alerts SET resolved_at = ? WHERE alert_id = ?", stamp, row["alert_id"])
                tx.emit("alert.resolved", {**row, "resolved_at": stamp})
                resolved += 1
            elif row["reason"] != wanted[key]["reason"]:
                tx.all("UPDATE alerts SET reason = ? WHERE alert_id = ?",
                       wanted[key]["reason"], row["alert_id"])
        for key, a in wanted.items():
            if key not in active:
                alert_id = tx.value(
                    "INSERT INTO alerts (alert_key, type, severity, ingredient_id, batch_id, fridge_id,"
                    " reason, observed_at) VALUES (?,?,?,?,?,?,?,?) RETURNING alert_id",
                    key, a["type"], a["severity"], a["ingredient_id"], a["batch_id"], a["fridge_id"],
                    a["reason"], stamp)
                tx.emit("alert.opened", {"alert_id": alert_id, **a, "observed_at": stamp})
                opened += 1
        s.set(**{"smartrest.alertas_abertos": opened, "smartrest.alertas_resolvidos": resolved})
