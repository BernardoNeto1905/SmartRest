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


def envelope(tx: Tx, settings: Settings, area: str, items: list, **extra) -> dict:
    """Formato comum das listas: os dados e a versão do estado de onde vieram."""
    return {"restaurant_id": settings.restaurant_id, "business_date": today(tx, settings).isoformat(),
            **state(tx, area), **extra, "items": items}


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


def config(tx: Tx) -> dict:
    return tx.cached("config", lambda: json.loads(tx.value("SELECT value FROM meta WHERE key = 'ai_config'")))


def state(tx: Tx, area: str) -> dict:
    """Versão e data de atualização de uma área de dados (ver AREAS em db.py)."""
    return json.loads(tx.value("SELECT value FROM meta WHERE key = ?", f"state:{area}"))


def bump(tx: Tx, area: str) -> int:
    version = state(tx, area)["version"] + 1
    tx.all("UPDATE meta SET value = ? WHERE key = ?",
           json.dumps({"version": version, "updated_at": now()}), f"state:{area}")
    return version


def record(tx: Tx, settings: Settings, name: str, data: dict) -> None:
    """Guarda um evento para a IA ler em /events."""
    event_id = tx.value("INSERT INTO events (type, occurred_at, data) VALUES (?,?,?) RETURNING event_id",
                        name, now(), json.dumps(data, ensure_ascii=False))
    tx.all("DELETE FROM events WHERE event_id <= ?", event_id - settings.events_keep)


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
                tx.all("UPDATE batches SET quantity = ROUND(quantity - ?, 3), updated_at = ?"
                       " WHERE batch_id = ?", taken, now(), batch["batch_id"])
                _move(tx, batch, -taken, "order", day, order_id)
                left = round(left - taken, 3)
                if left <= 0:
                    break


def restore_order(tx, order_id: int, day: date) -> None:
    """Devolve aos mesmos lotes o que um pedido cancelado tinha abatido."""
    with span("stock.devolver", **{"smartrest.pedido": order_id}):
        for m in tx.all("SELECT m.quantity AS moved, b.* FROM stock_moves m JOIN batches b USING (batch_id)"
                        " WHERE m.order_id = ? AND m.kind = 'order' ORDER BY m.move_id", order_id):
            tx.all("UPDATE batches SET quantity = ROUND(quantity + ?, 3), updated_at = ? WHERE batch_id = ?",
                   -m["moved"], now(), m["batch_id"])
            _move(tx, m, -m["moved"], "cancel", day, order_id)


def batch(tx, batch_id: str) -> dict:
    return need(tx.one("SELECT * FROM batches WHERE batch_id = ?", batch_id), "Lote não encontrado.")


def discard_batch(tx, batch_id: str, reason: str, day: date) -> None:
    lot = batch(tx, batch_id)
    if lot["quantity"] <= 0:
        raise DomainError(409, "empty_batch", "O lote já está vazio.")
    tx.all("UPDATE batches SET quantity = 0, updated_at = ? WHERE batch_id = ?", now(), batch_id)
    _move(tx, lot, -lot["quantity"], "waste", day, reason=reason)


def receive_batch(tx, batch_id: str, day: date) -> None:
    lot = batch(tx, batch_id)
    _move(tx, lot, lot["quantity"], "receive", day)


def stock_changed(tx, settings: Settings, cause: str, **extra) -> int:
    """Nova versão do inventário: avisa os clientes, reavalia os alertas e devolve a versão."""
    tx.forget("fridge_counts")
    version = bump(tx, "inventory")
    extra["inventory_version"] = version
    tx.emit("inventory.changed", {"cause": cause, **extra})
    tx.emit("menu.changed", {"cause": cause})
    sync_alerts(tx, settings)
    return version


def new_day(tx, settings: Settings) -> None:
    """Quando o dia muda há lotes que expiram, mesmo que ninguém mexa no stock."""
    day = today(tx, settings).isoformat()
    if tx.value("SELECT value FROM meta WHERE key = 'stock_day'") != day:
        tx.all("INSERT OR REPLACE INTO meta (key, value) VALUES ('stock_day', ?)", day)
        stock_changed(tx, settings, "new_day")


# --- Previsão --------------------------------------------------------------

def active_model(tx) -> str | None:
    return tx.value("SELECT value FROM meta WHERE key = 'active_model'")


def forecast_run(tx) -> dict | None:
    """Última publicação de previsões do modelo ativo (ou de qualquer um, se nenhum estiver ativo)."""
    return tx.cached("forecast_run", lambda: tx.one(
        "SELECT * FROM ai_runs WHERE kind = 'forecast' AND model_version = COALESCE(?, model_version)"
        " ORDER BY seq DESC LIMIT 1", active_model(tx)))


def average_sales(tx, day: date) -> tuple[str | None, dict[str, float]]:
    """Último dia com histórico e média diária por prato nos 7 dias até lá."""
    def load():
        cutoff = tx.value("SELECT MAX(sales_date) FROM sales WHERE sales_date <= ?", day.isoformat())
        if not cutoff:
            return None, {}
        start = (date.fromisoformat(cutoff) - timedelta(6)).isoformat()
        return cutoff, tx.pairs("SELECT dish_id, SUM(quantity) / 7.0 FROM sales"
                                " WHERE sales_date BETWEEN ? AND ? GROUP BY dish_id", start, cutoff)
    return tx.cached(("average", day), load)


def forecast(tx, day: date) -> list[dict]:
    """Previsões publicadas pela IA; onde não existirem, média móvel de 7 dias."""
    days = [(day + timedelta(n)).isoformat() for n in range(1, config(tx)["horizon_days"] + 1)]
    run = forecast_run(tx)
    stored = {}
    if run:
        source = {"model_version": run["model_version"], "forecast_run_id": run["run_id"],
                  "generated_at": run["generated_at"], "data_cutoff": run["data_cutoff"]}
        stored = {(r["dish_id"], r["forecast_for"]): {**r, **source} for r in tx.bulk(
            "dish_id, forecast_for, horizon_days, predicted_servings",
            "SELECT * FROM forecasts WHERE run_id = ? AND forecast_for BETWEEN ? AND ?",
            run["run_id"], days[0], days[-1])}
    cutoff, average = average_sales(tx, day)
    return [stored.get((dish_id, target)) or {
                "dish_id": dish_id, "forecast_for": target, "horizon_days": n,
                "predicted_servings": round(average.get(dish_id, 0), 2),
                "model_version": "baseline-sma7", "forecast_run_id": None, "generated_at": None,
                "data_cutoff": cutoff}
            for dish_id in dishes(tx) for n, target in enumerate(days, 1)]


def demand_of(tx, forecasts: list[dict]) -> dict[str, float]:
    """Quantidade de cada ingrediente necessária para servir as previsões dadas."""
    servings: dict[str, float] = {}
    for f in forecasts:
        servings[f["dish_id"]] = servings.get(f["dish_id"], 0) + f["predicted_servings"]
    demand: dict[str, float] = {}
    for dish_id, count in servings.items():
        for r in recipes(tx)[dish_id]:
            demand[r["ingredient_id"]] = demand.get(r["ingredient_id"], 0) + r["quantity"] * count
    return demand


def ingredient_demand(tx, day: date) -> dict[str, float]:
    def load():
        with span("previsao.ingredientes"):
            return demand_of(tx, forecast(tx, day))
    return tx.cached(("demand", day), load)


# --- Menu ------------------------------------------------------------------

def usable_stock(tx, day: date) -> dict[str, dict]:
    """Stock utilizável e validade mais próxima, só dos ingredientes que têm stock."""
    return {r["ingredient_id"]: r for r in tx.bulk(
        "ingredient_id, stock, expiry",
        "SELECT ingredient_id, SUM(quantity) AS stock, MIN(expiry_date) AS expiry"
        f" FROM batches WHERE {USABLE} GROUP BY ingredient_id", day.isoformat())}


def decision(tx, day: date) -> dict | None:
    """Última decisão da IA para hoje, feita com o modelo ativo (ou com qualquer um, se não houver ativo)."""
    def load():
        run = tx.one(
            "SELECT d.* FROM ai_runs d LEFT JOIN ai_runs f"
            " ON f.kind = 'forecast' AND f.run_id = d.forecast_run_id"
            " WHERE d.kind = 'decision' AND d.business_date = ?"
            " AND (? IS NULL OR COALESCE(f.model_version, d.model_version) = ?)"
            " ORDER BY d.seq DESC LIMIT 1", day.isoformat(), active_model(tx), active_model(tx))
        return run and {**run, "dishes": {r["dish_id"]: r for r in tx.bulk(
            "dish_id, eligible, score, reasons, is_featured, recommendation_type",
            "SELECT * FROM menu_recommendations WHERE run_id = ?", run["run_id"])}}
    return tx.cached(("decision", day), load)


def recommendations(tx, day: date) -> list[dict]:
    """Todos os pratos por ordem de apresentação.

    A disponibilidade vem sempre do stock atual. A pontuação é a da última decisão da IA ou,
    enquanto não houver, o índice Si = w1·E + w2·Q + w3·M − w4·O calculado aqui.
    """
    with span("menu.ordenar") as s:
        ranked = _recommendations(tx, day)
        s.set(**{"smartrest.pratos_disponiveis": sum(d["available"] for d in ranked)})
        return ranked


def _recommendations(tx, day: date) -> list[dict]:
    rules, w = config(tx), config(tx)["weights"]
    demand, stock = ingredient_demand(tx, day), usable_stock(tx, day)
    lines_of, catalog = recipes(tx), dishes(tx)
    blocked = {r["ingredient_id"] for r in tx.all(
        "SELECT DISTINCT ingredient_id FROM batches WHERE quantity > 0 AND thermal_status != 'ok'")}
    decided = decision(tx, day)

    def have(ing: str) -> float:
        return stock[ing]["stock"] if ing in stock else 0.0

    def left(ing: str) -> int:
        return days_left(stock[ing]["expiry"], day)

    def expiry_term(ing: str) -> float:
        return max(0.0, min(1.0, 1 - left(ing) / rules["expiry_window_days"])) if ing in stock else 0.0

    def excess_term(ing: str) -> float:
        return max(0.0, 1 - demand.get(ing, 0) / have(ing)) if have(ing) > 0 else 0.0

    margin = {i: 1 - sum(r["cost_eur"] for r in lines_of[i]) / d["price_eur"] for i, d in catalog.items()}
    low, high = min(margin.values()), max(margin.values())
    result = []
    for dish_id, d in catalog.items():
        parts = [r["ingredient_id"] for r in lines_of[dish_id]]
        servings = min(int((have(r["ingredient_id"]) + 1e-6) // r["quantity"]) for r in lines_of[dish_id])
        in_stock = bool(d["enabled"]) and servings > 0
        reasons = [] if d["enabled"] else ["disabled"]
        for r in lines_of[dish_id]:
            ing = r["ingredient_id"]
            if have(ing) + 1e-6 < r["quantity"]:
                reasons.append(("thermal_quarantine:" if ing in blocked else "out_of_stock:") + ing)
            elif in_stock and left(ing) <= rules["expiring_days"]:
                reasons.append(f"expiring:{ing}")
        terms = {"E": round(sum(map(expiry_term, parts)) / len(parts), 4),
                 "Q": round(sum(map(excess_term, parts)) / len(parts), 4),
                 "M": round((margin[dish_id] - low) / (high - low) if high > low else 0.0, 4)}
        item = {"dish_id": dish_id, "available": in_stock, "available_servings": servings,
                "score": round(w["w1"] * terms["E"] + w["w2"] * terms["Q"] + w["w3"] * terms["M"], 4),
                "reasons": reasons, "terms": terms, "is_featured": None, "recommendation_type": None}
        if decided:
            ai = decided["dishes"].get(dish_id)
            item["terms"] = None
            item["available"] = in_stock and (ai is None or bool(ai["eligible"]))
            item["score"] = ai and ai["score"]
            if ai:
                item["is_featured"] = None if ai["is_featured"] is None else bool(ai["is_featured"])
                item["recommendation_type"] = ai["recommendation_type"]
                # Os motivos da IA mais o que mudou no stock depois da decisão.
                own = json.loads(ai["reasons"])
                item["reasons"] = own + [r for r in reasons if r not in own]
        if not item["available"]:
            item["score"] = None
        result.append(item)
    result.sort(key=lambda x: (not x["available"], x["score"] is None, -(x["score"] or 0), x["dish_id"]))
    _classify(result, average_sales(tx, day)[1], rules)
    for position, item in enumerate(result, 1):
        item["priority"] = position
    return result


def _classify(ranked: list[dict], average: dict[str, float], rules: dict) -> None:
    """Preenche o destaque e o tipo dos pratos em que a IA não os indicou."""
    if all(d["is_featured"] is None and d["recommendation_type"] is None for d in ranked):
        for d in ranked[:rules["featured_count"]]:
            d["is_featured"] = d["available"]
    best = sorted(ranked, key=lambda d: (-average.get(d["dish_id"], 0), d["dish_id"]))
    popular = {d["dish_id"] for d in best[:rules["popular_count"]] if average.get(d["dish_id"])}
    for d in ranked:
        if d["is_featured"] is None:
            d["is_featured"] = d["recommendation_type"] == "special"
        d["is_featured"] = d["is_featured"] and d["available"]
        if d["recommendation_type"] is None:
            d["recommendation_type"] = ("special" if d["is_featured"]
                                        else "popular" if d["dish_id"] in popular else "normal")


# --- Alertas ---------------------------------------------------------------

def _wanted_alerts(tx, settings: Settings, day: date) -> dict[str, dict]:
    wanted: dict[str, dict] = {}
    rules = config(tx)

    def add(kind, severity, reason, ingredient=None, batch=None, fridge=None):
        wanted[f"{kind}:{batch or ingredient or fridge}"] = {
            "type": kind, "severity": severity, "reason": reason, "ingredient_id": ingredient,
            "batch_id": batch, "storage_id": fridge}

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
        elif left <= rules["expiring_days"]:
            add("expiring", "warning", f"{label} expira em {b['expiry_date']}.",
                b["ingredient_id"], b["batch_id"])
    demand = ingredient_demand(tx, day)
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
                f"{needed:.0f} {i['unit']} em {rules['horizon_days']} dias.", ing)
        elif have > i["target_stock"]:
            add("excess_stock", "info",
                f"{i['name']} acima do alvo: {amount} (alvo {i['target_stock']:g}).", ing)
    for f in tx.all("SELECT * FROM fridges"):
        fid = f["storage_id"]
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
            "alert_id, source, alert_key, type, severity, ingredient_id, batch_id, storage_id, reason,"
            " observed_at, acknowledged_at, resolved_at",
            "SELECT * FROM alerts WHERE resolved_at IS NULL AND source = 'api'")}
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
                    "INSERT INTO alerts (alert_key, type, severity, ingredient_id, batch_id, storage_id,"
                    " reason, observed_at) VALUES (?,?,?,?,?,?,?,?) RETURNING alert_id",
                    key, a["type"], a["severity"], a["ingredient_id"], a["batch_id"], a["storage_id"],
                    a["reason"], stamp)
                tx.emit("alert.opened", {"alert_id": alert_id, **a, "observed_at": stamp})
                if a["type"] == "expired":
                    record(tx, settings, "batch.expired", {
                        "batch_id": a["batch_id"], "ingredient_id": a["ingredient_id"]})
                opened += 1
        s.set(**{"smartrest.alertas_abertos": opened, "smartrest.alertas_resolvidos": resolved})
