"""Configuração, lida das variáveis e segredos do Worker."""

from dataclasses import dataclass
from datetime import datetime, date
from zoneinfo import ZoneInfo


@dataclass
class Settings:
    api_key: str = ""
    allowed_origins: tuple[str, ...] = ()
    today: str = ""
    simulator: bool = True
    tick_seconds: float = 3
    minutes_per_tick: float = 1   # minutos simulados que passam em cada leitura
    otlp_endpoint: str = ""
    otlp_headers: str = ""        # "Nome=valor,Outro=valor"
    tables: int = 12
    expiring_days: int = 3        # alerta de validade próxima
    expiry_window_days: int = 7   # janela usada no termo E do índice Si
    horizon_days: int = 3         # horizonte de previsão
    critical_readings: int = 3    # leituras críticas seguidas até pôr os lotes em quarentena
    telemetry_keep: int = 2000    # leituras guardadas por frigorífico

    @classmethod
    def from_env(cls, env) -> "Settings":
        def get(name: str, default: str = "") -> str:
            value = getattr(env, name, None)
            return value.strip() if isinstance(value, str) and value.strip() else default

        return cls(
            api_key=get("API_KEY"),
            allowed_origins=tuple(o.strip().rstrip("/") for o in get("ALLOWED_ORIGINS").split(",") if o.strip()),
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
