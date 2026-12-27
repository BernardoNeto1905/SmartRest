"""Corpos dos pedidos HTTP."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class OrderItemIn(BaseModel):
    dish_id: str
    quantity: int = Field(1, ge=1, le=50)
    notes: str | None = Field(None, max_length=300)


class OrderIn(BaseModel):
    table_id: int
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    confirm: bool = Field(False, description="Confirma logo o pedido e abate o stock.")


class OrderStatusIn(BaseModel):
    status: Literal["confirmed", "preparing", "ready", "delivered", "paid", "cancelled"]


class TableStatusIn(BaseModel):
    status: Literal["free", "occupied", "reserved"]


class BatchIn(BaseModel):
    ingredient_id: str
    quantity: float = Field(gt=0, allow_inf_nan=False)
    expiry_date: date
    unit_cost_eur: float | None = Field(None, ge=0, allow_inf_nan=False)
    supplier: str | None = Field(None, max_length=60)


class DiscardIn(BaseModel):
    reason: Literal["expired", "thermal", "damaged", "other"]


class TelemetryIn(BaseModel):
    fridge_id: str
    temperature_c: float = Field(ge=-50, le=80)
    humidity_pct: float = Field(ge=0, le=100)
    door_open: bool = False
    compressor_on: bool = True


class AnomalyIn(BaseModel):
    type: Literal["door_open", "compressor_failure"]
    minutes: int = Field(30, ge=1, le=1440, description="Duração em minutos simulados.")


class ForecastIn(BaseModel):
    dish_id: str
    forecast_for: date
    horizon_days: int = Field(ge=1, le=30)
    predicted_servings: float = Field(ge=0, allow_inf_nan=False)
    model_version: str = Field(max_length=80)
    generated_at: datetime
    data_cutoff: date


class WeightsIn(BaseModel):
    w1: float = Field(ge=0, le=100)
    w2: float = Field(ge=0, le=100)
    w3: float = Field(ge=0, le=100)
