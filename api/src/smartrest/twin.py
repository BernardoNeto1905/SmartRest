"""Gémeo digital dos frigoríficos: receção de telemetria e simulador térmico."""

import random

from .config import Settings
from .db import Db, now
from .domain import need, stock_changed, sync_alerts

AMBIENT_C = 24.0


def fridge(tx, fridge_id: str) -> dict:
    return need(tx.one("SELECT * FROM fridges WHERE fridge_id = ?", fridge_id),
                "Frigorífico não encontrado.")


def view(tx, row) -> dict:
    counts = tx.cached("fridge_counts", lambda: {r["storage_type"]: r for r in tx.all(
        "SELECT i.storage_type, COUNT(*) AS batches, SUM(b.thermal_status != 'ok') AS held,"
        " SUM(b.quantity * b.unit_cost_eur) AS value FROM batches b"
        " JOIN ingredients i USING (ingredient_id) WHERE b.quantity > 0 GROUP BY i.storage_type")})
    content = counts.get(row["storage_type"], {"batches": 0, "held": 0, "value": 0})
    return {**{k: row[k] for k in ("fridge_id", "name", "storage_type", "target_c", "warn_c",
                                   "critical_c", "temperature_c", "humidity_pct", "status",
                                   "anomaly", "updated_at")},
            "door_open": bool(row["door_open"]), "compressor_on": bool(row["compressor_on"]),
            "batches": content["batches"], "batches_quarantined": content["held"],
            "stock_value_eur": round(content["value"], 2)}


def ingest(tx, settings: Settings, fridge_id: str, temperature: float, humidity: float,
           door_open: bool, compressor_on: bool) -> dict:
    """Guarda uma leitura e atualiza o estado do gémeo."""
    f = fridge(tx, fridge_id)
    status = ("critical" if temperature > f["critical_c"]
              else "warning" if temperature > f["warn_c"] else "normal")
    streak = f["critical_streak"] + 1 if status == "critical" else 0
    stamp = now()
    tx.all("UPDATE fridges SET temperature_c=?, humidity_pct=?, door_open=?, compressor_on=?,"
           " status=?, critical_streak=?, updated_at=? WHERE fridge_id=?",
           temperature, humidity, int(door_open), int(compressor_on), status, streak, stamp, fridge_id)
    reading = (tx.value("SELECT MAX(reading_id) FROM telemetry WHERE fridge_id = ?", fridge_id) or 0) + 1
    tx.all("INSERT INTO telemetry VALUES (?,?,?,?,?,?,?,?)", fridge_id, reading, temperature, humidity,
           int(door_open), int(compressor_on), status, stamp)
    tx.all("DELETE FROM telemetry WHERE fridge_id = ? AND reading_id <= ?",
           fridge_id, reading - settings.telemetry_keep)
    quarantined = []
    if streak >= settings.critical_readings:
        quarantined = tx.all(
            "UPDATE batches SET thermal_status = 'quarantined' WHERE thermal_status = 'ok'"
            " AND quantity > 0 AND ingredient_id IN"
            " (SELECT ingredient_id FROM ingredients WHERE storage_type = ?) RETURNING batch_id",
            f["storage_type"])
        if quarantined:
            tx.forget("fridge_counts")
    result = view(tx, {**f, "temperature_c": temperature, "humidity_pct": humidity, "status": status,
                       "door_open": door_open, "compressor_on": compressor_on, "updated_at": stamp})
    tx.emit("fridge.telemetry", result)
    if quarantined:
        stock_changed(tx, settings, "thermal_quarantine", fridge_id=fridge_id)
    elif status != f["status"] or bool(door_open) != bool(f["door_open"]):
        sync_alerts(tx, settings)
    return result


def step(f, minutes: float, rng: random.Random) -> tuple[float, float, bool, bool]:
    """Avança o modelo térmico: ganho de calor do exterior e termóstato com histerese."""
    door = f["anomaly"] == "door_open"
    temp = f["temperature_c"]
    if f["anomaly"] == "compressor_failure":
        compressor = False
    elif temp > f["target_c"] + 0.5:
        compressor = True
    elif temp < f["target_c"] - 0.5:
        compressor = False
    else:
        compressor = bool(f["compressor_on"])
    gain = (AMBIENT_C - temp) * (0.05 if door else 0.004)
    temp += (gain - (0.35 if compressor else 0)) * minutes + rng.gauss(0, 0.03)
    base = 85.0 if f["storage_type"] == "fresco" else 70.0
    humidity = f["humidity_pct"] + ((95.0 if door else base) - f["humidity_pct"]) * 0.2
    return round(temp, 2), round(min(100, max(0, humidity + rng.gauss(0, 0.3))), 1), door, compressor


def tick(db: Db, settings: Settings, rng: random.Random) -> bool:
    """Uma leitura de cada frigorífico. Devolve se ainda há alguma anomalia ativa."""
    def work(tx):
        active = False
        for f in tx.all("SELECT * FROM fridges"):
            ingest(tx, settings, f["fridge_id"], *step(f, settings.minutes_per_tick, rng))
            if f["anomaly"]:
                left = f["anomaly_ticks"] - 1
                tx.all("UPDATE fridges SET anomaly_ticks = ?, anomaly = ? WHERE fridge_id = ?",
                       max(left, 0), f["anomaly"] if left > 0 else None, f["fridge_id"])
                active = active or left > 0
        return active
    return db.write(work)
