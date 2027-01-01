"""Corpos dos pedidos HTTP."""

from datetime import date
from typing import Annotated, Any, Generic, Literal, TypeVar

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator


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
    payment_method: Literal["cash", "card", "mbway", "other", "unspecified"] = Field(
        "unspecified", description="Só conta ao passar a paid.")


class ItemPatch(BaseModel):
    quantity: int = Field(1, ge=1, le=50)
    notes: str | None = Field(None, max_length=300, description="Nulo apaga as observações.")

    @model_validator(mode="after")
    def has_changes(self):
        if not self.model_fields_set:
            raise ValueError("Indica quantity ou notes.")
        return self


class SessionIn(BaseModel):
    customer_count: int | None = Field(None, ge=1, le=100)


class SessionPatch(BaseModel):
    customer_count: int = Field(ge=1, le=100)


class PaymentIn(BaseModel):
    amount_eur: Annotated[float, AfterValidator(lambda v: round(v, 2))] = Field(ge=0.01, le=100000)
    method: Literal["cash", "card", "mbway", "other"]
    order_id: int | None = None


class TableStatusIn(BaseModel):
    status: Literal["free", "occupied", "reserved"]


Email = Annotated[str, Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
Password = Annotated[str, Field(min_length=8, max_length=200)]


class LoginIn(BaseModel):
    email: Email
    password: str = Field(max_length=200)


class RefreshIn(BaseModel):
    refresh_token: str = Field(max_length=200)


class EmployeeIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: Email
    password: Password
    role: Literal["waiter", "manager"] = "waiter"


class EmployeePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    password: Password | None = None
    role: Literal["waiter", "manager"] | None = None
    active: bool | None = None


class BatchIn(BaseModel):
    batch_id: str | None = Field(None, pattern=r"^[A-Za-z0-9._:-]{1,80}$")
    ingredient_id: str
    quantity: float = Field(gt=0, allow_inf_nan=False)
    expiry_date: date
    unit_cost_eur: float | None = Field(None, ge=0, allow_inf_nan=False)
    supplier: str | None = Field(None, max_length=60)


class DiscardIn(BaseModel):
    reason: Literal["expired", "thermal", "damaged", "other"]


class ReadingIn(BaseModel):
    storage_id: str
    temperature_c: float = Field(ge=-50, le=80)
    humidity_pct: float = Field(ge=0, le=100)
    door_open: bool = False
    compressor_on: bool = True


class AnomalyIn(BaseModel):
    type: Literal["door_open", "compressor_failure"]
    minutes: int = Field(30, ge=1, le=1440, description="Duração em minutos simulados.")


class AlternativeIn(BaseModel):
    ingredient_id: str = Field(description="Ingrediente da receita que pode ser trocado.")
    alternative_id: str
    quantity: float = Field(gt=0, allow_inf_nan=False, description="Por dose, na unidade da alternativa.")


# --- Módulo de IA ------------------------------------------------------------

class AiModel(BaseModel):
    """Recusa campos desconhecidos, para um nome mal escrito não passar despercebido."""
    model_config = ConfigDict(extra="forbid", protected_namespaces=(), allow_inf_nan=False)


class ForecastItem(AiModel):
    dish_id: str
    forecast_for: date
    horizon_days: int = Field(ge=1, le=14)
    predicted_servings: float = Field(ge=0)


class ForecastRunIn(AiModel):
    model_version: str = Field(min_length=1, max_length=80)
    generated_at: AwareDatetime
    data_cutoff: date = Field(description="Último dia de vendas usado.")
    forecasts: list[ForecastItem] = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def dates_match(self):
        if any((f.forecast_for - self.data_cutoff).days != f.horizon_days for f in self.forecasts):
            raise ValueError("forecast_for tem de ser data_cutoff mais horizon_days.")
        return self


class RecommendationItem(AiModel):
    dish_id: str
    eligible: bool
    score: float | None = None
    reasons: list[str] = Field([], max_length=20)
    is_featured: bool | None = Field(None, description="Nos especiais. Sem valor, decide o backend.")
    recommendation_type: str | None = Field(None, pattern=r"^[a-z_]{1,30}$",
                                            description="special, popular, normal, ...")


class AiAlert(AiModel):
    type: str = Field(pattern=r"^[a-z_]{1,40}$")
    severity: Literal["info", "warning", "critical"]
    reason: str = Field(max_length=500)
    ingredient_id: str | None = None
    batch_id: str | None = None
    storage_id: str | None = None

    @model_validator(mode="after")
    def has_target(self):
        if not (self.ingredient_id or self.batch_id or self.storage_id):
            raise ValueError("Falta ingredient_id, batch_id ou storage_id.")
        return self


class DecisionRunIn(AiModel):
    inventory_version: int = Field(description="`version` de /inventory/batches usada no cálculo.")
    forecast_run_id: str | None = None
    generated_at: AwareDatetime
    recommendations: list[RecommendationItem] = Field(min_length=1, max_length=1000)
    alerts: list[AiAlert] = Field([], max_length=1000)


class Metrics(AiModel):
    mae: float = Field(ge=0)
    rmse: float = Field(ge=0)
    wape: float = Field(ge=0)


class ModelVersionIn(AiModel):
    model_version: str = Field(min_length=1, max_length=80)
    algorithm: str | None = Field(None, max_length=80)
    artifact_uri: str = Field(max_length=500, description="Onde está o ficheiro do modelo.")
    metrics: Metrics
    trained_at: AwareDatetime
    data_cutoff: date
    training_run_id: str | None = None


class ActiveModelIn(AiModel):
    model_version: str
    changed_by: str = Field(min_length=1, max_length=80)


class Weights(AiModel):
    w1: float = Field(ge=0, le=100, description="Validade próxima")
    w2: float = Field(ge=0, le=100, description="Excesso de stock")
    w3: float = Field(ge=0, le=100, description="Margem")


class ConfigPatch(AiModel):
    changed_by: str = Field(min_length=1, max_length=80)
    weights: Weights | None = None
    expiring_days: int | None = Field(None, ge=0, le=60)
    expiry_window_days: int | None = Field(None, ge=1, le=60)
    horizon_days: int | None = Field(None, ge=1, le=14)
    critical_readings: int | None = Field(None, ge=1, le=100)
    featured_count: int | None = Field(None, ge=0, le=80)
    popular_count: int | None = Field(None, ge=0, le=80)


class JobIn(AiModel):
    run_id: str | None = Field(None, pattern=r"^[A-Za-z0-9._:-]{1,80}$")
    requested_by: str = Field(min_length=1, max_length=80)
    reason: Literal["manual", "scheduled"] = "manual"
    parameters: dict[str, Any] = {}


class TrainingResult(Metrics):
    model_version: str | None = None


class PolicyResult(AiModel):
    stockouts: int = Field(ge=0)
    expired_mass_g: float = Field(ge=0)
    expired_cost_eur: float = Field(ge=0)


class SimulationResult(AiModel):
    fixed_restock: PolicyResult
    assisted: PolicyResult


Result = TypeVar("Result")


class JobPatch(AiModel, Generic[Result]):
    status: Literal["running", "succeeded", "failed"]
    result: Result | None = None
    error: str | None = Field(None, max_length=2000)

    @model_validator(mode="after")
    def matches_status(self):
        if (self.status == "succeeded") != (self.result is not None):
            raise ValueError("`result` é obrigatório em succeeded e só aí.")
        return self
