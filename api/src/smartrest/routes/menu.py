"""Rotas públicas do menu e da realidade aumentada.

São chamadas no browser do cliente, sem chave: nunca devolvem custos, lotes nem dados de treino.
"""

from fastapi import APIRouter, Request

from .. import domain
from ..config import Settings
from ..db import Db
from ..domain import DomainError, need
from ..schemas import AlternativeIn


def allergens(row) -> list[str]:
    return [a for a in (row["allergens"] or "").split(";") if a]


def nutrition(row) -> dict | None:
    """Valores de referência USDA por 100 g."""
    keys = ("reference_food", "kcal_100g", "protein_100g", "carbs_100g", "fat_100g")
    return None if row["reference_food"] is None else {k: row[k] for k in keys}


def dish_view(tx, settings: Settings, base_url: str, item: dict) -> dict:
    d, names = domain.dishes(tx)[item["dish_id"]], domain.ingredients(tx)
    return {
        "id": d["dish_id"], "name": d["name"], "category": d["category"], "description": d["description"],
        "price": d["price_eur"], "calories": d["kcal"], "allergens": allergens(d),
        "ingredients": [{"id": r["ingredient_id"], "name": names[r["ingredient_id"]]["name"],
                         "quantity": r["quantity"], "unit": r["unit"]}
                        for r in domain.recipes(tx)[d["dish_id"]]],
        "image": d["image_path"],
        "image_url": (settings.image_base_url or base_url.rstrip("/")) + d["image_path"], "model3D": d["model_path"],
        **{k: item[k] for k in ("available", "available_servings", "priority", "is_featured",
                                "recommendation_type")}}


def menu_view(tx, settings: Settings, base_url: str) -> dict:
    day = domain.today(tx, settings)
    return domain.envelope(tx, settings, "inventory",
                           [dish_view(tx, settings, base_url, r) for r in domain.recommendations(tx, day)],
                           recommendation_source="ai" if domain.decision(tx, day) else "baseline")


def routes(db: Db, settings: Settings) -> APIRouter:
    """Rotas curtas, em ``/api``."""
    api = APIRouter(tags=["menu"])

    def find(tx, dish_id: str) -> dict:
        return need(domain.dishes(tx).get(dish_id), "Prato não encontrado.")

    @api.get("/menu")
    def menu(request: Request):
        """Todos os pratos, já por ordem de apresentação. Os indisponíveis ficam no fim."""
        return db.read(lambda tx: menu_view(tx, settings, str(request.base_url)))

    @api.get("/dishes/{dish_id}")
    def dish(dish_id: str, request: Request):
        """Detalhes de um prato, com alergénios e informação nutricional de cada ingrediente."""
        def work(tx):
            find(tx, dish_id)
            ranked = domain.recommendations(tx, domain.today(tx, settings))
            result = dish_view(tx, settings, str(request.base_url),
                               next(r for r in ranked if r["dish_id"] == dish_id))
            for line in result["ingredients"]:
                info = domain.ingredients(tx)[line["id"]]
                line.update(allergens=allergens(info), nutrition=nutrition(info))
            return result
        return db.read(work)

    @api.get("/ingredients")
    def ingredients():
        """`nutrition` é nulo nos ingredientes sem valores de referência."""
        return db.read(lambda tx: domain.envelope(tx, settings, "catalog", [
            {"ingredient_id": i["ingredient_id"], "name": i["name"], "unit": i["unit"],
             "allergens": allergens(i), "nutrition": nutrition(i)}
            for i in domain.ingredients(tx).values()]))

    @api.get("/inventory")
    def inventory():
        """`current_stock_quantity` é tudo o que existe; `usable_stock_quantity` exclui lotes
        expirados ou em quarentena."""
        def work(tx):
            usable = domain.usable_stock(tx, domain.today(tx, settings))
            total = tx.pairs("SELECT ingredient_id, SUM(quantity) FROM batches GROUP BY ingredient_id")
            items = []
            for ing, i in domain.ingredients(tx).items():
                have = round(usable[ing]["stock"], 3) if ing in usable else 0
                items.append({
                    "ingredient_id": ing, "name": i["name"], "unit": i["unit"],
                    "current_stock_quantity": round(total.get(ing, 0), 3), "usable_stock_quantity": have,
                    "reorder_threshold_quantity": i["reorder_threshold"],
                    "target_stock_quantity": i["target_stock"],
                    "status": "out" if have <= 0 else "low" if have <= i["reorder_threshold"]
                    else "excess" if have > i["target_stock"] else "ok"})
            return domain.envelope(tx, settings, "inventory", items)
        return db.read(work)

    def alternatives_view(tx, dish_id: str) -> dict:
        find(tx, dish_id)
        usable, names = domain.usable_stock(tx, domain.today(tx, settings)), domain.ingredients(tx)
        options: dict[str, list] = {}
        for a in tx.all("SELECT * FROM ingredient_alternatives WHERE dish_id = ?"
                        " ORDER BY ingredient_id, alternative_id", dish_id):
            info = names[a["alternative_id"]]
            have = usable[a["alternative_id"]]["stock"] if a["alternative_id"] in usable else 0
            options.setdefault(a["ingredient_id"], []).append({
                "id": a["alternative_id"], "name": info["name"], "quantity": a["quantity"],
                "unit": info["unit"], "allergens": allergens(info), "nutrition": nutrition(info),
                "available": have + 1e-6 >= a["quantity"]})
        return {"dish_id": dish_id, "items": [
            {"id": r["ingredient_id"], "name": names[r["ingredient_id"]]["name"],
             "alternatives": options.get(r["ingredient_id"], [])} for r in domain.recipes(tx)[dish_id]]}

    @api.get("/dishes/{dish_id}/alternatives")
    def alternatives(dish_id: str):
        """Trocas permitidas para cada ingrediente do prato."""
        return db.read(lambda tx: alternatives_view(tx, dish_id))

    @api.put("/dishes/{dish_id}/alternatives")
    def put_alternatives(dish_id: str, body: list[AlternativeIn]):
        """Substitui as trocas permitidas do prato. Precisa da chave."""
        def work(tx):
            find(tx, dish_id)
            recipe = {r["ingredient_id"] for r in domain.recipes(tx)[dish_id]}
            tx.all("DELETE FROM ingredient_alternatives WHERE dish_id = ?", dish_id)
            for a in body:
                need(domain.ingredients(tx).get(a.alternative_id),
                     f"Ingrediente {a.alternative_id} não encontrado.")
                if a.ingredient_id not in recipe or a.alternative_id in recipe:
                    raise DomainError(422, "invalid_alternative", "A troca tem de ser de um ingrediente"
                                      " da receita para um que não esteja nela.")
                tx.all("INSERT OR REPLACE INTO ingredient_alternatives VALUES (?,?,?,?)",
                       dish_id, a.ingredient_id, a.alternative_id, a.quantity)
            domain.bump(tx, "catalog")
            return alternatives_view(tx, dish_id)
        return db.write(work)

    return api
