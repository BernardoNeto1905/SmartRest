"""Gera src/smartrest/seed_data.py a partir dos CSV do menu.

Um Worker não tem disco, por isso os dados iniciais vão dentro do código.
Correr depois de alterar os CSV: python tools/build_seed.py
"""

import csv
import json
from pathlib import Path

API = Path(__file__).resolve().parents[1]
PUBLIC = API.parent / "SmartRestAR-Menu" / "public"
OUTPUT = API / "src" / "smartrest" / "seed_data.py"


def rows(name: str) -> list[dict]:
    with open(PUBLIC / "data" / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def model_path(dish_id: str) -> str | None:
    # Os CSV têm o caminho em minúsculas; os ficheiros reais chamam-se DISH001.glb.
    path = f"/models/dishes/{dish_id}.glb"
    return path if (PUBLIC / path.lstrip("/")).is_file() else None


def nutrition_of(row: dict | None) -> list:
    """Valores USDA por 100 g. Nem todos os ingredientes os têm."""
    if not row:
        return [None] * 5
    return [row["reference_food"], *(float(row[k]) for k in ("kcal_100g", "protein_100g", "carbs_100g",
                                                             "fat_100g"))]


def build() -> str:
    inventory = {r["ingredient_id"]: r for r in rows("inventory.csv")}
    nutrition = {r["ingredient_id"]: r for r in rows("nutrition_usda.csv")}
    tables = [
        ("dishes", "dish_id, name, category, description, price_eur, kcal, allergens, image_path,"
         " model_path, enabled",
         [[r["dish_id"], r["dish_name"], r["category"], r["description"], float(r["price_eur"]),
           float(r["estimated_kcal_per_serving"]), r["allergen_tags_estimated"], r["image_path"],
           model_path(r["dish_id"]), int(r["availability_status"] == "available")]
          for r in rows("dishes.csv")]),
        ("ingredients", "ingredient_id, name, unit, unit_cost_eur, allergens, storage_type,"
         " reorder_threshold, target_stock, reference_food, kcal_100g, protein_100g, carbs_100g, fat_100g",
         [[r["ingredient_id"], r["ingredient_name"], r["base_unit"], float(r["estimated_unit_cost_eur"]),
           r["allergen_tags_estimated"], r["storage_type"],
           float(inventory[r["ingredient_id"]]["reorder_threshold_quantity"]),
           float(inventory[r["ingredient_id"]]["target_stock_quantity"]),
           *nutrition_of(nutrition.get(r["ingredient_id"]))]
          for r in rows("ingredients.csv")]),
        ("recipe_lines", "dish_id, ingredient_id, quantity, unit, line_number, cost_eur",
         [[r["dish_id"], r["ingredient_id"], float(r["quantity_per_serving"]), r["unit"],
           int(r["line_number"]), float(r["estimated_line_cost_eur"])]
          for r in rows("dish_ingredients.csv")]),
        ("batches", "batch_id, ingredient_id, quantity, received_date, expiry_date, unit_cost_eur, supplier, updated_at",
         [[r["batch_id"], r["ingredient_id"], float(r["quantity_remaining"]), r["received_date"],
           r["expiry_date"], float(r["unit_cost_eur"]), r["supplier_code"],
           inventory[r["ingredient_id"]]["last_updated_date"] + "T00:00:00.000+00:00"]
          for r in rows("ingredient_batches.csv")]),
        ("sales", "sales_date, dish_id, quantity, revenue_eur, channel",
         [[r["sales_date"], r["dish_id"], int(r["quantity_sold"]), float(r["gross_revenue_eur"]),
           r["channel"]] for r in rows("sales_history.csv")]),
    ]
    data = {"snapshot_date": max(r["last_updated_date"] for r in inventory.values()),
            "tables": [{"name": n, "columns": c, "rows": r} for n, c, r in tables]}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return ('"""Gerado por tools/build_seed.py a partir de SmartRestAR-Menu/public/data. Não editar."""\n\n'
            f"SEED = {text!r}\n")


if __name__ == "__main__":
    OUTPUT.write_text(build(), encoding="utf-8")
    print(f"{OUTPUT.relative_to(API)}: {OUTPUT.stat().st_size // 1024} KB")
