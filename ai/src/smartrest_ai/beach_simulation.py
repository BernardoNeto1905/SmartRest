"""Gera um verão sintético a partir do relato de operação do Pé na Areia."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
from random import Random

from .common import write_csv
from .prepare import DAILY_FIELDS, all_days


DATASET_ID = "pena_areia_synthetic_v1"
DATA_ORIGIN = "synthetic_restaurant_simulation"
START = date(2026, 6, 1)
END = date(2026, 8, 31)
SEED = 216

# As datas são um calendário de simulação. Os eventos não são registos locais.
WEATHER_OVERRIDES = {
    date(2026, 6, 7): "sunny",
    date(2026, 6, 14): "rain",
    date(2026, 7, 16): "storm",
    date(2026, 7, 17): "storm",
    date(2026, 7, 18): "sunny",
    date(2026, 8, 9): "rain",
    date(2026, 8, 16): "sunny",
}
EVENTS = {
    date(2026, 6, 20): "concert",
    date(2026, 7, 11): "bullfight",
    date(2026, 8, 8): "concert",
    date(2026, 8, 22): "bullfight",
}
LUNCH_REFERENCE = (0, 36, 41, 52, 65, 110, 90)
DINNER_REFERENCE = (0, 20, 24, 31, 39, 55, 0)
VISIT_FACTOR = {"sunny": 1.0, "cool": 0.78, "rain": 0.55, "storm": 0.30}
WATER_RATE = {"sunny": 0.72, "cool": 0.50, "rain": 0.24, "storm": 0.20}
BEACH_ACTIVITY = {"sunny": 1.0, "cool": 0.52, "rain": 0.18, "storm": 0.05}
# Cafés ao longo do dia por cliente de referência num almoço de sol. Inclui
# cafés de clientes que não almoçam, pelo que o total não depende só dos comensais.
COFFEE_RATES = {
    "sunny": (40 / 90, 0.26, 0.09),
    "cool": (0.55, 0.16, 0.06),
    "rain": (0.81, 0.08, 0.02),
    "storm": (0.32, 0.02, 0.01),
}

MAIN_WEIGHTS = {"fish_of_day": 38, "octopus_rice": 15, "razor_clam_rice": 13,
                "shrimp_pasta": 15, "steak_prego": 10}
SOFT_DRINK_WEIGHTS = {"coke_zero": 56, "iced_tea_lemon": 20, "iced_tea_peach": 19,
                      "iced_tea_mango": 5}
KIDS_DRINK_WEIGHTS = {"coke_zero": 8, "iced_tea_lemon": 43, "iced_tea_peach": 41,
                      "iced_tea_mango": 8}
SANGRIA_WEIGHTS = {"white_sangria": 67, "sparkling_berry_sangria": 29, "red_sangria": 4}
COCKTAIL_WEIGHTS = {"caipirinha": 1, "gin_tonic": 1, "moscow_mule": 1}
PRODUCTS = {
    "fish_of_day": ("Peixe do dia", "dish", "dose"),
    "octopus_rice": ("Arroz de polvo", "dish", "dose"),
    "razor_clam_rice": ("Arroz de lingueirão", "dish", "dose"),
    "shrimp_pasta": ("Massa de camarão", "dish", "dose"),
    "steak_prego": ("Prego ou bife no prato", "dish", "dose"),
    "kids_turkey_meal": ("Menu infantil de peru", "dish", "dose"),
    "sardines": ("Sardinhas", "dish", "dose"),
    "seafood_soup": ("Sopa do mar", "dish", "dose"),
    "mixed_starters": ("Outras entradas", "dish", "pedido"),
    "house_dessert": ("Sobremesa Pé na Areia", "dish", "pedido"),
    "coffee": ("Café", "drink", "chávena"),
    "coke_zero": ("Coca-Cola Zero", "drink", "pedido"),
    "iced_tea_lemon": ("Ice Tea de limão", "drink", "pedido"),
    "iced_tea_peach": ("Ice Tea de pêssego", "drink", "pedido"),
    "iced_tea_mango": ("Ice Tea de manga", "drink", "pedido"),
    "draft_beer": ("Fino", "drink", "copo"),
    "white_wine": ("Vinho branco", "drink", "pedido"),
    "white_sangria": ("Sangria branca", "drink", "pedido"),
    "sparkling_berry_sangria": ("Sangria de espumante e frutos vermelhos", "drink", "pedido"),
    "red_sangria": ("Sangria tinta", "drink", "pedido"),
    "caipirinha": ("Caipirinha", "drink", "pedido"),
    "gin_tonic": ("Gin tónico", "drink", "pedido"),
    "moscow_mule": ("Moscow Mule", "drink", "pedido"),
}

SERVICE_KEY = ("sales_date", "outlet", "service")
SERVICE_FIELDS = ("dataset_id", "data_origin", *SERVICE_KEY, "weekday", "weather", "event",
                  "after_storm", "is_open", "diners", "tables_served", "tables_accepting_water",
                  "upstairs_open")
SALES_FIELDS = ("dataset_id", "data_origin", *SERVICE_KEY, "product_id", "product_name",
                "product_type", "sale_unit", "quantity_sold", "requested_doses", "available_doses",
                "reserved_doses", "repeat_doses", "unserved_doses", "sardines_used", "sold_out")


def sample_count(rng: Random, opportunities: int, rate: float) -> int:
    return sum(rng.random() < rate for _ in range(opportunities))


def choose_products(rng: Random, weights: dict[str, int], count: int) -> Counter[str]:
    return Counter(rng.choices(tuple(weights), tuple(weights.values()), k=count))


def simulate_sardines(rng: Random, diners: int) -> dict[str, int]:
    requested = min(diners, round(diners * rng.uniform(0.14, 0.20)))
    available = rng.randint(10, 15)
    sold = min(requested, available)
    repeats = sample_count(rng, sold, 0.46)
    return {
        "quantity_sold": sold,
        "requested_doses": requested,
        "available_doses": available,
        "reserved_doses": min(sold, rng.randint(2, 6)),
        "repeat_doses": repeats,
        "unserved_doses": requested - sold,
        "sardines_used": sum(rng.randint(3, 4) for _ in range(sold + repeats)),
        "sold_out": int(sold == available),
    }


def simulate_room(rng: Random, service: dict, coffee: int) -> tuple[Counter[str], dict[str, int]]:
    diners = service["diners"]
    tables = max(1, round(diners / rng.uniform(3.2, 4.0)))
    service["tables_served"] = tables
    service["tables_accepting_water"] = sample_count(rng, tables, WATER_RATE[service["weather"]])
    service["upstairs_open"] = int(diners >= 90 or (service["service"] == "dinner" and diners >= 75))

    sardines = simulate_sardines(rng, diners) if service["weekday"] == 7 else {}
    remaining = diners - sardines.get("requested_doses", 0)
    kids = sample_count(rng, remaining, 0.13)
    sales = choose_products(rng, MAIN_WEIGHTS, remaining - kids)
    sales["kids_turkey_meal"] = kids
    if sardines:
        sales["sardines"] = sardines["quantity_sold"]
        sales["fish_of_day"] += sardines["unserved_doses"]

    sales["coffee"] = coffee
    sales["house_dessert"] = sample_count(rng, tables, 0.20)
    sales["mixed_starters"] = sample_count(rng, tables, 0.71)
    sales["seafood_soup"] = sample_count(rng, diners, 0.12)
    sales.update(choose_products(rng, KIDS_DRINK_WEIGHTS, sample_count(rng, kids, 0.83)))
    sales.update(choose_products(rng, SOFT_DRINK_WEIGHTS, sample_count(rng, diners - kids, 0.41)))
    sales["draft_beer"] = sample_count(rng, diners - kids, 0.24)
    sangria_tables = sample_count(rng, round(tables * 0.45), 0.40)
    sales.update(choose_products(rng, SANGRIA_WEIGHTS, sangria_tables))
    sales["white_wine"] = sample_count(rng, tables - sangria_tables, 0.44)
    return sales, sardines


def simulate_beach_bar(rng: Random, service: dict, reference: int, coffee: int) -> Counter[str]:
    afternoon = service["service"] == "afternoon"
    activity = reference * BEACH_ACTIVITY[service["weather"]]
    sales = choose_products(rng, COCKTAIL_WEIGHTS, round(activity * (0.28 if afternoon else 0.045)))
    sales.update(choose_products(rng, SOFT_DRINK_WEIGHTS, round(activity * (0.11 if afternoon else 0.07))))
    sales["draft_beer"] = round(activity * (0.15 if afternoon else 0.06))
    sales["coffee"] = coffee
    return sales


def simulate_day(rng: Random, day: date, weather: str, after_storm: bool) -> tuple[list[dict], list[dict]]:
    weekday = day.weekday()
    event = EVENTS.get(day, "none")
    variation = rng.uniform(0.92, 1.08)
    reference = round(LUNCH_REFERENCE[weekday] * variation * (1.13 if after_storm else 1.0))
    lunch = round(reference * VISIT_FACTOR[weather])
    dinner_reference = DINNER_REFERENCE[weekday]
    if dinner_reference and event != "none":
        dinner_reference += 50
    dinner = round(dinner_reference * variation * VISIT_FACTOR[weather])
    room_rate, bar_lunch_rate, bar_afternoon_rate = COFFEE_RATES[weather]
    dinner_coffee = round(dinner * (0.52 if weather == "rain" else 0.30))
    slots = (
        ("room", "lunch", lunch > 0, lunch, round(reference * room_rate)),
        ("room", "dinner", dinner > 0, dinner, dinner_coffee),
        ("beach", "lunch", lunch > 0, 0, round(reference * bar_lunch_rate)),
        ("beach", "afternoon", lunch > 0, 0, round(reference * bar_afternoon_rate)),
    )
    services = []
    sales_rows = []
    for outlet, slot, is_open, diners, coffee in slots:
        key = {"dataset_id": DATASET_ID, "data_origin": DATA_ORIGIN, "sales_date": day.isoformat(),
               "outlet": outlet, "service": slot}
        service = dict(key, weekday=weekday + 1, weather=weather, event=event, after_storm=int(after_storm),
                       is_open=int(is_open), diners=diners, tables_served=0, tables_accepting_water=0,
                       upstairs_open=0)
        services.append(service)
        if not is_open:
            continue
        sardines = {}
        if outlet == "room":
            sales, sardines = simulate_room(rng, service, coffee)
        else:
            sales = simulate_beach_bar(rng, service, reference, coffee)
        for product, quantity in sales.items():
            if quantity == 0 and product != "sardines":
                continue
            name, category, unit = PRODUCTS[product]
            row = dict(key, product_id=product, product_name=name, product_type=category,
                       sale_unit=unit, quantity_sold=quantity)
            if product == "sardines":
                row.update(sardines)
            sales_rows.append(row)
    return services, sales_rows


def generate_beach_dataset(output: Path) -> dict[str, int]:
    rng = Random(SEED)
    days = list(all_days(START, END))
    services = []
    sales = []
    previous_weather = "sunny"
    for day in days:
        drawn_weather = rng.choices(("sunny", "cool", "rain"), (72, 10, 18))[0]
        weather = WEATHER_OVERRIDES.get(day, drawn_weather)
        after_storm = previous_weather == "storm" and weather == "sunny"
        day_services, day_sales = simulate_day(rng, day, weather, after_storm)
        services.extend(day_services)
        sales.extend(day_sales)
        previous_weather = weather

    quantities: Counter[tuple[str, str]] = Counter()
    entries: Counter[tuple[str, str]] = Counter()
    for row in sales:
        key = (row["sales_date"], row["product_id"])
        quantities[key] += row["quantity_sold"]
        entries[key] += int(row["quantity_sold"] > 0)
    daily = []
    for day in days:
        sales_date = day.isoformat()
        for product, (name, category, _) in PRODUCTS.items():
            key = (sales_date, product)
            daily.append({
                "dataset_id": DATASET_ID, "source_file": "sales_by_service.csv",
                "source_entity_id": product, "series_id": f"PENA_AREIA:{product}",
                "entity_name": name, "entity_type": f"simulated_{category}", "sales_date": sales_date,
                "quantity_sold": quantities[key], "transaction_count": entries[key],
                "quality_flag": "complete", "data_origin": DATA_ORIGIN,
            })

    write_csv(output / "services.csv", SERVICE_FIELDS, services)
    write_csv(output / "sales_by_service.csv", SALES_FIELDS, sales)
    write_csv(output / "daily_sales.csv", DAILY_FIELDS, daily)
    return {"days": len(days), "products": len(PRODUCTS), "service_rows": len(services),
            "sales_rows": len(sales), "daily_rows": len(daily)}
