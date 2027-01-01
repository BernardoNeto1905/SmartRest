"""Necessidades, elegibilidade e prioridade explicável a partir de um instantâneo."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
import math


def build_decision(snapshot: dict, forecasts: list[dict]) -> dict:
    """Calcula a decisão sem alterar o stock; o backend continua a ser a fonte oficial."""
    business_date = date.fromisoformat(snapshot["business_date"])
    dishes = {row["dish_id"]: row for row in snapshot["dishes"]}
    ingredients = {row["ingredient_id"]: row for row in snapshot["ingredients"]}
    recipes = {row["dish_id"]: row["lines"] for row in snapshot["recipes"]}
    config = snapshot["config"]
    if not dishes or set(dishes) != set(recipes):
        raise ValueError("Catálogo e fichas técnicas têm de conter os mesmos pratos")
    if not forecasts or any(row["dish_id"] not in dishes for row in forecasts):
        raise ValueError("Previsões vazias ou para pratos desconhecidos")

    needs: defaultdict[str, float] = defaultdict(float)
    daily_needs: defaultdict[tuple[str, date], float] = defaultdict(float)
    for prediction in forecasts:
        target_day = date.fromisoformat(prediction["forecast_for"])
        if target_day <= business_date:
            raise ValueError("Previsões devem referir dias posteriores à data de negócio")
        amount = float(prediction["predicted_servings"])
        if not math.isfinite(amount) or amount < 0:
            raise ValueError("Previsão negativa ou não finita")
        for line in recipes[prediction["dish_id"]]:
            ingredient_id = line["ingredient_id"]
            if ingredient_id not in ingredients or line["unit"] != ingredients[ingredient_id]["unit"]:
                raise ValueError(f"Ingrediente ou unidade inválida: {ingredient_id}")
            ingredient_amount = amount * float(line["quantity_per_serving"])
            needs[ingredient_id] += ingredient_amount
            daily_needs[ingredient_id, target_day] += ingredient_amount

    stock: defaultdict[str, float] = defaultdict(float)
    next_expiry: dict[str, date] = {}
    usable_batches: defaultdict[str, list[dict]] = defaultdict(list)
    for batch in snapshot["batches"]:
        ingredient_id = batch["ingredient_id"]
        if ingredient_id not in ingredients or batch["unit"] != ingredients[ingredient_id]["unit"]:
            raise ValueError(f"Lote com ingrediente ou unidade inválida: {batch['batch_id']}")
        expiry = date.fromisoformat(batch["expiry_date"])
        quantity = float(batch["quantity_remaining"])
        if not math.isfinite(quantity) or quantity < 0:
            raise ValueError(f"Lote com quantidade inválida: {batch['batch_id']}")
        # A validação local mantém-se mesmo se o campo `usable` da API estiver errado.
        if expiry < business_date or batch["thermal_status"] != "ok" or not batch["usable"]:
            continue
        stock[ingredient_id] += quantity
        usable_batches[ingredient_id].append({"expiry": expiry, "remaining": quantity})
        if ingredient_id not in next_expiry or expiry < next_expiry[ingredient_id]:
            next_expiry[ingredient_id] = expiry

    # Reserva a procura prevista por dia usando primeiro os lotes que expiram antes.
    # Um lote válido hoje pode não cobrir uma venda prevista para um dia posterior.
    shortfalls: defaultdict[str, float] = defaultdict(float)
    for (ingredient_id, target_day), amount in sorted(daily_needs.items(), key=lambda row: (row[0][1], row[0][0])):
        missing = amount
        for batch in sorted(usable_batches[ingredient_id], key=lambda row: row["expiry"]):
            if batch["expiry"] < target_day:
                continue
            used = min(missing, batch["remaining"])
            batch["remaining"] -= used
            missing -= used
            if missing <= 1e-6:
                break
        shortfalls[ingredient_id] += max(0.0, missing)

    alerts = []
    for ingredient_id, amount in sorted(needs.items()):
        have = stock[ingredient_id]
        if shortfalls[ingredient_id] > 1e-6:
            unit = ingredients[ingredient_id]["unit"]
            alerts.append({
                "type": "purchase_needed", "severity": "warning",
                "ingredient_id": ingredient_id,
                "reason": (f"Procura prevista {amount:.1f} {unit}; stock utilizável hoje {have:.1f} {unit}; "
                           f"défice por dia e validade {shortfalls[ingredient_id]:.1f} {unit}."),
            })

    margins = {}
    for dish_id, dish in dishes.items():
        price = float(dish["price_eur"])
        if price <= 0:
            raise ValueError(f"Preço inválido: {dish_id}")
        cost = sum(float(line["quantity_per_serving"]) * float(ingredients[line["ingredient_id"]]["unit_cost_eur"])
                   for line in recipes[dish_id])
        margins[dish_id] = (price - cost) / price
    low, high = min(margins.values()), max(margins.values())
    weights = config["weights"]
    expiry_window = max(1, int(config["expiry_window_days"]))
    expiring_days = int(config["expiring_days"])
    scored = []
    for dish_id, dish in dishes.items():
        lines = recipes[dish_id]
        if not lines:
            raise ValueError(f"Prato sem receita: {dish_id}")
        reasons = []
        if not dish["active"]:
            reasons.append("disabled")
        for line in lines:
            ingredient_id = line["ingredient_id"]
            if stock[ingredient_id] + 1e-6 < float(line["quantity_per_serving"]):
                reasons.append(f"out_of_stock:{ingredient_id}")
            elif (next_expiry[ingredient_id] - business_date).days <= expiring_days:
                reasons.append(f"expiring:{ingredient_id}")
        eligible = bool(dish["active"]) and not any(r.startswith("out_of_stock:") for r in reasons)
        expiry_score = sum(
            max(0.0, min(1.0, 1 - (next_expiry[ing] - business_date).days / expiry_window))
            if ing in next_expiry else 0.0
            for ing in (line["ingredient_id"] for line in lines)
        ) / len(lines)
        excess_score = sum(
            max(0.0, 1 - needs[ing] / stock[ing]) if stock[ing] > 0 else 0.0
            for ing in (line["ingredient_id"] for line in lines)
        ) / len(lines)
        margin_score = (margins[dish_id] - low) / (high - low) if high > low else 0.0
        score = (weights["w1"] * expiry_score + weights["w2"] * excess_score
                 + weights["w3"] * margin_score)
        scored.append({
            "dish_id": dish_id,
            "eligible": eligible,
            "score": round(score, 6) if eligible else None,
            "reasons": reasons,
        })
    scored.sort(key=lambda row: (not row["eligible"], row["score"] is None,
                                 -(row["score"] or 0), row["dish_id"]))
    featured_count = int(config["featured_count"])
    for row in [row for row in scored if row["eligible"]][:featured_count]:
        row["is_featured"] = True
        row["recommendation_type"] = "special"
    return {
        "business_date": business_date.isoformat(),
        "inventory_version": int(snapshot["inventory_version"]),
        "ingredient_needs": [
            {"ingredient_id": ing, "unit": ingredients[ing]["unit"],
             "needed": round(amount, 4), "usable_stock": round(stock[ing], 4),
             "shortfall": round(shortfalls[ing], 4)}
            for ing, amount in sorted(needs.items())
        ],
        "recommendations": scored,
        "alerts": alerts,
    }
