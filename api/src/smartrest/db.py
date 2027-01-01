"""Acesso à base de dados: a mesma interface sobre o SQLite do Durable Object e o do Python."""

import json
import secrets
from collections.abc import Callable
from datetime import datetime, timezone

from .config import Settings
from .tracing import span

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE dishes (
    dish_id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
    description TEXT, price_eur REAL NOT NULL, kcal REAL, allergens TEXT,
    image_path TEXT, model_path TEXT, enabled INTEGER NOT NULL DEFAULT 1) WITHOUT ROWID;
CREATE TABLE fridges (
    storage_id TEXT PRIMARY KEY, name TEXT NOT NULL, storage_type TEXT NOT NULL,
    target_c REAL NOT NULL, warn_c REAL NOT NULL, critical_c REAL NOT NULL,
    temperature_c REAL NOT NULL, humidity_pct REAL NOT NULL,
    door_open INTEGER NOT NULL DEFAULT 0, compressor_on INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'normal', critical_streak INTEGER NOT NULL DEFAULT 0,
    anomaly TEXT, anomaly_ticks INTEGER NOT NULL DEFAULT 0, updated_at TEXT) WITHOUT ROWID;
CREATE TABLE ingredients (
    ingredient_id TEXT PRIMARY KEY, name TEXT NOT NULL, unit TEXT NOT NULL,
    unit_cost_eur REAL NOT NULL, allergens TEXT, storage_type TEXT NOT NULL,
    reorder_threshold REAL NOT NULL, target_stock REAL NOT NULL,
    reference_food TEXT, kcal_100g REAL, protein_100g REAL, carbs_100g REAL, fat_100g REAL) WITHOUT ROWID;
CREATE TABLE ingredient_alternatives (
    dish_id TEXT NOT NULL REFERENCES dishes, ingredient_id TEXT NOT NULL REFERENCES ingredients,
    alternative_id TEXT NOT NULL REFERENCES ingredients, quantity REAL NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (dish_id, ingredient_id, alternative_id)) WITHOUT ROWID;
CREATE TABLE recipe_lines (
    dish_id TEXT NOT NULL REFERENCES dishes, ingredient_id TEXT NOT NULL REFERENCES ingredients,
    quantity REAL NOT NULL CHECK (quantity > 0), unit TEXT NOT NULL,
    line_number INTEGER NOT NULL, cost_eur REAL NOT NULL,
    PRIMARY KEY (dish_id, ingredient_id)) WITHOUT ROWID;
CREATE TABLE batches (
    batch_id TEXT PRIMARY KEY, ingredient_id TEXT NOT NULL REFERENCES ingredients,
    quantity REAL NOT NULL CHECK (quantity >= 0), received_date TEXT NOT NULL,
    expiry_date TEXT NOT NULL, unit_cost_eur REAL NOT NULL, supplier TEXT,
    thermal_status TEXT NOT NULL DEFAULT 'ok', updated_at TEXT NOT NULL) WITHOUT ROWID;
CREATE INDEX batches_fefo ON batches (ingredient_id, expiry_date);
CREATE TABLE sales (
    sales_date TEXT NOT NULL, dish_id TEXT NOT NULL REFERENCES dishes,
    quantity INTEGER NOT NULL, revenue_eur REAL NOT NULL, channel TEXT,
    PRIMARY KEY (sales_date, dish_id)) WITHOUT ROWID;
CREATE TABLE tables (
    table_id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'free');
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY, table_id INTEGER NOT NULL REFERENCES tables,
    status TEXT NOT NULL DEFAULT 'pending', business_date TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, confirmed_at TEXT);
CREATE INDEX orders_table ON orders (table_id, status);
CREATE INDEX orders_day ON orders (business_date);
CREATE TABLE order_items (
    item_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders,
    dish_id TEXT NOT NULL REFERENCES dishes, quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_eur REAL NOT NULL, notes TEXT);
CREATE INDEX items_order ON order_items (order_id);
CREATE TABLE stock_moves (
    move_id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches,
    ingredient_id TEXT NOT NULL, quantity REAL NOT NULL, kind TEXT NOT NULL,
    order_id INTEGER REFERENCES orders, reason TEXT, cost_eur REAL NOT NULL,
    business_date TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX moves_order ON stock_moves (order_id);
CREATE INDEX moves_kind ON stock_moves (kind, business_date);
CREATE TABLE telemetry (
    storage_id TEXT NOT NULL REFERENCES fridges, reading_id INTEGER NOT NULL,
    temperature_c REAL NOT NULL, humidity_pct REAL NOT NULL, door_open INTEGER NOT NULL,
    compressor_on INTEGER NOT NULL, status TEXT NOT NULL, recorded_at TEXT NOT NULL,
    PRIMARY KEY (storage_id, reading_id)) WITHOUT ROWID;
CREATE TABLE alerts (
    alert_id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'api', alert_key TEXT NOT NULL, type TEXT NOT NULL,
    severity TEXT NOT NULL, ingredient_id TEXT, batch_id TEXT, storage_id TEXT,
    reason TEXT NOT NULL, observed_at TEXT NOT NULL, acknowledged_at TEXT, resolved_at TEXT);
CREATE UNIQUE INDEX alerts_active ON alerts (alert_key) WHERE resolved_at IS NULL;
-- Publicações da IA. O run_id vem da IA: repetir a mesma chamada não duplica nada.
CREATE TABLE ai_runs (
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, run_id TEXT NOT NULL, body_hash TEXT NOT NULL,
    model_version TEXT, forecast_run_id TEXT, inventory_version INTEGER, business_date TEXT NOT NULL,
    data_cutoff TEXT, generated_at TEXT NOT NULL, received_at TEXT NOT NULL, UNIQUE (kind, run_id));
CREATE TABLE forecasts (
    run_id TEXT NOT NULL, dish_id TEXT NOT NULL REFERENCES dishes, forecast_for TEXT NOT NULL,
    horizon_days INTEGER NOT NULL, predicted_servings REAL NOT NULL,
    PRIMARY KEY (run_id, dish_id, forecast_for)) WITHOUT ROWID;
CREATE TABLE menu_recommendations (
    run_id TEXT NOT NULL, dish_id TEXT NOT NULL REFERENCES dishes, eligible INTEGER NOT NULL,
    score REAL, reasons TEXT NOT NULL, is_featured INTEGER, recommendation_type TEXT,
    PRIMARY KEY (run_id, dish_id)) WITHOUT ROWID;
CREATE TABLE model_versions (
    model_version TEXT PRIMARY KEY, body_hash TEXT NOT NULL, algorithm TEXT, artifact_uri TEXT NOT NULL,
    mae REAL NOT NULL, rmse REAL NOT NULL, wape REAL NOT NULL, trained_at TEXT NOT NULL,
    data_cutoff TEXT NOT NULL, training_run_id TEXT, registered_at TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE ai_jobs (
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, run_id TEXT NOT NULL, status TEXT NOT NULL,
    requested_by TEXT NOT NULL, reason TEXT NOT NULL, parameters TEXT NOT NULL, result TEXT, error TEXT,
    requested_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, UNIQUE (kind, run_id));
CREATE TABLE audit_log (
    audit_id INTEGER PRIMARY KEY, action TEXT NOT NULL, changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE events (
    event_id INTEGER PRIMARY KEY, type TEXT NOT NULL, occurred_at TEXT NOT NULL, data TEXT NOT NULL);
"""

# Alterações ao esquema depois da primeira versão publicada, por ordem. Uma base de dados que já
# exista recebe as que lhe faltam ao arrancar, sem perder dados. Acrescentar sempre no fim.
MIGRATIONS = ["""
CREATE TABLE employees (
    employee_id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL);
CREATE TABLE logins (
    login_id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id INTEGER NOT NULL REFERENCES employees,
    access_hash TEXT UNIQUE, access_expires REAL, refresh_hash TEXT UNIQUE, refresh_expires REAL,
    created_at TEXT NOT NULL);
CREATE TABLE login_attempts (
    email TEXT PRIMARY KEY, failures INTEGER NOT NULL, last_at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE table_sessions (
    session_id INTEGER PRIMARY KEY, table_id INTEGER NOT NULL REFERENCES tables, customer_count INTEGER,
    automatic INTEGER NOT NULL, opened_at TEXT NOT NULL, opened_by INTEGER REFERENCES employees,
    closed_at TEXT, closed_by INTEGER REFERENCES employees);
CREATE UNIQUE INDEX sessions_open ON table_sessions (table_id) WHERE closed_at IS NULL;
CREATE TABLE payments (
    payment_id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES table_sessions,
    order_id INTEGER REFERENCES orders, amount_eur REAL NOT NULL CHECK (amount_eur > 0),
    method TEXT NOT NULL, employee_id INTEGER REFERENCES employees, business_date TEXT NOT NULL,
    created_at TEXT NOT NULL);
CREATE INDEX payments_session ON payments (session_id);
CREATE TABLE idempotency (
    seq INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, body_hash TEXT NOT NULL,
    response TEXT NOT NULL, created_at TEXT NOT NULL);
ALTER TABLE tables ADD COLUMN capacity INTEGER;
ALTER TABLE tables ADD COLUMN code TEXT;
UPDATE tables SET capacity = CASE WHEN table_id <= 4 THEN 2 WHEN table_id <= 9 THEN 4 ELSE 6 END;
ALTER TABLE orders ADD COLUMN session_id INTEGER;
ALTER TABLE orders ADD COLUMN employee_id INTEGER;
ALTER TABLE orders ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
CREATE INDEX orders_session ON orders (session_id);
INSERT INTO table_sessions (table_id, automatic, opened_at)
    SELECT table_id, 1, MIN(created_at) FROM orders
    WHERE status NOT IN ('paid', 'cancelled') GROUP BY table_id;
UPDATE orders SET session_id = (SELECT s.session_id FROM table_sessions s WHERE s.table_id = orders.table_id)
    WHERE status NOT IN ('paid', 'cancelled');
"""]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# Entradas da cache que dependem de dados alteráveis; as outras vêm do dataset.
VOLATILE = ("demand", "average", "decision", "forecast_run", "config", "fridge_counts", "employees")


class Row(dict):
    """Linha com acesso por nome (``row["x"]``); ``value()`` devolve a primeira coluna."""

    def value(self):
        return next(iter(self.values()))


class Tx:
    """Consultas de um pedido e os eventos a difundir se a transação for confirmada."""

    def __init__(self, db: "Db"):
        self._db = db
        self.events: list[tuple[str, dict]] = []

    def emit(self, name: str, data: dict) -> None:
        self.events.append((name, data))

    def all(self, sql: str, *params) -> list[Row]:
        with span(sql.split(None, 1)[0].upper() + " sqlite", 3,
                  **{"db.system.name": "sqlite", "db.query.text": sql}) as s:
            rows = [Row(r) for r in self._db.run(sql, params)]
            s.set(**{"db.response.returned_rows": len(rows)})
            return rows

    def bulk(self, columns: str, sql: str, *params) -> list[Row]:
        """Como ``all``, para muitas linhas: vêm num só JSON, porque convertê-las uma a uma
        de JavaScript para Python é o que mais pesa num pedido."""
        names = columns.split(", ")
        text = self.value(f"SELECT json_group_array(json_array({columns})) FROM ({sql})", *params)
        return [Row(zip(names, values)) for values in json.loads(text)]

    def one(self, sql: str, *params) -> Row | None:
        rows = self.all(sql, *params)
        return rows[0] if rows else None

    def value(self, sql: str, *params):
        row = self.one(sql, *params)
        return row.value() if row else None

    def pairs(self, sql: str, *params) -> dict:
        """Primeira coluna como chave e segunda como valor."""
        return dict(tuple(r.values()) for r in self.all(sql, *params))

    # Os dados que não mudam ficam em memória, para gastar menos linhas lidas por pedido.
    def cached(self, key, load: Callable):
        cache = self._db.cache
        if key not in cache:
            cache[key] = load()
        return cache[key]

    def forget(self, *names: str) -> None:
        for key in [k for k in self._db.cache if (k[0] if isinstance(k, tuple) else k) in names]:
            del self._db.cache[key]


class Db:
    """As subclasses indicam como executar uma instrução e uma transação."""

    def __init__(self, publish: Callable[[list], None] = lambda events: None):
        self.cache: dict = {}
        self.publish = publish

    def run(self, sql: str, params: tuple) -> list[dict]:
        raise NotImplementedError

    def transaction(self, work: Callable):
        raise NotImplementedError

    def read(self, work: Callable):
        return work(Tx(self))

    def write(self, work: Callable):
        tx = Tx(self)
        try:
            result = self.transaction(lambda: work(tx))
        except BaseException:
            tx.forget(*VOLATILE)  # podem ter sido lidos a meio da transação desfeita
            raise
        if tx.events:
            with span("eventos.publicar", **{
                    "smartrest.eventos": len(tx.events),
                    "smartrest.tipos": ",".join(dict.fromkeys(name for name, _ in tx.events))}):
                self.publish(tx.events)
        return result


# O dataset só distingue "fresco", "frio" e "seco"; os dois primeiros são refrigerados.
# Alvo, aviso, crítico, temperatura e humidade são valores de demonstração.
FRIDGES = [
    ("FRIDGE-FRESCO", "Câmara de frescos", "fresco", 3.0, 5.0, 8.0, 3.0, 85.0),
    ("FRIDGE-FRIO", "Frigorífico de lacticínios e charcutaria", "frio", 4.0, 6.0, 9.0, 4.0, 70.0),
]


# Regras que o gestor pode mudar em /ai/config.
DEFAULT_CONFIG = {
    "weights": {"w1": 0.4, "w2": 0.3, "w3": 0.3},  # validade, excesso de stock e margem
    "expiring_days": 3,       # alerta de validade próxima
    "expiry_window_days": 7,  # janela usada no termo E do índice Si
    "horizon_days": 3,        # dias de previsão usados para calcular necessidades
    "critical_readings": 3,   # leituras críticas seguidas até pôr os lotes em quarentena
    "featured_count": 6,      # pratos nos especiais quando a IA não os indica
    "popular_count": 10,      # pratos mais vendidos na última semana marcados como populares
}
# Cada área de dados tem uma versão, que sobe quando os dados mudam.
AREAS = ("catalog", "sales", "inventory", "storage", "config", "ai")


def initialise(db: Db, settings: Settings) -> None:
    """Cria e preenche a base de dados na primeira execução e atualiza o esquema nas seguintes."""
    if db.read(lambda tx: tx.one("SELECT name FROM sqlite_master WHERE name = 'meta'")):
        migrate(db)
        return
    from .seed_data import SEED  # só é preciso uma vez

    def load(tx: Tx) -> None:
        run_script(tx, SCHEMA)

        def insert(table: str, columns: str, rows: list) -> None:
            fields = ", ".join(f"json_extract(value, '$[{n}]')" for n in range(len(columns.split(","))))
            for start in range(0, len(rows), 2000):
                tx.all(f"INSERT INTO {table} ({columns}) SELECT {fields} FROM json_each(?)",
                       json.dumps(rows[start:start + 2000]))

        data = json.loads(SEED)
        insert("meta", "key, value", [
            ["snapshot_date", data["snapshot_date"]], ["ai_config", json.dumps(DEFAULT_CONFIG)],
            *([f"state:{area}", json.dumps({"version": 1, "updated_at": now()})] for area in AREAS)])
        insert("fridges", "storage_id, name, storage_type, target_c, warn_c, critical_c,"
               " temperature_c, humidity_pct", FRIDGES)
        for table in data["tables"]:
            insert(table["name"], table["columns"], table["rows"])
        insert("tables", "table_id, name", [[n, f"Mesa {n}"] for n in range(1, settings.tables + 1)])

    db.write(load)
    migrate(db)


def run_script(tx: Tx, script: str) -> None:
    for statement in script.split(";"):
        if statement.strip():
            tx.all(statement)


def migrate(db: Db) -> None:
    def work(tx: Tx) -> None:
        done = int(tx.value("SELECT value FROM meta WHERE key = 'schema'") or 0)
        for script in MIGRATIONS[done:]:
            run_script(tx, script)
        if done < len(MIGRATIONS):
            tx.all("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema', ?)", str(len(MIGRATIONS)))
        for row in tx.all("SELECT table_id FROM tables WHERE code IS NULL"):
            tx.all("UPDATE tables SET code = ? WHERE table_id = ?", secrets.token_hex(8), row["table_id"])

    db.write(work)
