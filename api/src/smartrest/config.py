"""Configuração, lida das variáveis e segredos do Worker."""

from dataclasses import dataclass
from datetime import datetime, date
from zoneinfo import ZoneInfo


@dataclass
class Settings:
    restaurant_id: str = "smartrest"
    api_key: str = ""
    allowed_origins: tuple[str, ...] = ()
    image_base_url: str = ""      # vazio: as fotografias são servidas com a API
    today: str = ""
    simulator: bool = True
    tick_seconds: float = 3
    minutes_per_tick: float = 1   # minutos simulados que passam em cada leitura
    otlp_endpoint: str = ""
    otlp_headers: str = ""        # "Nome=valor,Outro=valor"
    tables: int = 12
    telemetry_keep: int = 2000    # leituras guardadas por frigorífico
    events_keep: int = 5000       # eventos guardados para a IA ler

    @classmethod
    def from_env(cls, env) -> "Settings":
        def get(name: str, default: str = "") -> str:
            value = getattr(env, name, None)
            return value.strip() if isinstance(value, str) and value.strip() else default

        return cls(
            restaurant_id=get("RESTAURANT_ID", "smartrest"),
            api_key=get("API_KEY"),
            allowed_origins=tuple(o.strip().rstrip("/") for o in get("ALLOWED_ORIGINS").split(",") if o.strip()),
            image_base_url=get("IMAGE_BASE_URL").rstrip("/"),
            today=get("TODAY"),
            simulator=get("SIMULATOR", "true").lower() in ("true", "1"),
            tick_seconds=max(1.0, float(get("TICK_SECONDS", "3"))),
            minutes_per_tick=float(get("MINUTES_PER_TICK", "1")),
            otlp_endpoint=get("OTEL_EXPORTER_OTLP_ENDPOINT").rstrip("/"),
            otlp_headers=get("OTEL_EXPORTER_OTLP_HEADERS"))

    def business_date(self, snapshot: str) -> date:
        if self.today == "real":
            return datetime.now(ZoneInfo("Europe/Lisbon")).date()
        return date.fromisoformat(self.today or snapshot)
