"""Entrada do Worker.

``Default`` recebe os pedidos na Cloudflare e entrega-os ao Durable Object ``Restaurant``,
que guarda a base de dados, os WebSockets e o simulador. Como só existe um, e trata um
pedido de cada vez, dois pedidos simultâneos nunca abatem o mesmo stock.
"""

import asyncio
import json
import random
import time
from urllib.parse import parse_qs, urlsplit

import js
from pyodide.ffi import create_proxy
from workers import DurableObject, Response, WorkerEntrypoint, asgi

from smartrest import domain, twin
from smartrest.app import create_app, key_is_valid
from smartrest.config import Settings
from smartrest.db import Db, initialise, now

TOPICS = {"fridge", "alert", "order", "table", "inventory", "menu"}


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        restaurants = self.env.RESTAURANT
        restaurant = Settings.from_env(self.env).restaurant_id
        return await restaurants.get(restaurants.idFromName(restaurant)).fetch(request)


class DurableDb(Db):
    """SQLite do Durable Object."""

    def __init__(self, storage, publish):
        super().__init__(publish)
        self.storage = storage

    def run(self, sql, params):
        return self.storage.sql.exec(sql, *params).toArray()

    def transaction(self, work):
        # O resultado fica em Python; só um erro atravessa para o JavaScript, para desfazer tudo.
        result = []

        def callback():
            result.append(work())

        self.storage.transactionSync(callback)
        return result[0]


class Restaurant(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.settings = Settings.from_env(env)
        self.db = DurableDb(ctx.storage, self.publish)
        self.rng = random.Random()
        self.last_event = 0
        self.stock_day = None
        initialise(self.db, self.settings)
        self.app = create_app(self.db, self.settings, self.export)

    async def fetch(self, request):
        self.refresh_day()
        url = urlsplit(request.url)
        if url.path == "/ws":
            return await self.connect(request, parse_qs(url.query))
        response = await asgi.fetch(self.app, request, self.env)
        if request.method == "POST" and url.path.endswith("/anomaly"):
            await self.start_simulator()
        return response

    def refresh_day(self):
        """As validades mudam com o dia, mesmo que ninguém mexa no stock."""
        day = self.db.read(lambda tx: domain.today(tx, self.settings))
        if day != self.stock_day:
            self.db.write(lambda tx: domain.new_day(tx, self.settings))
            self.stock_day = day

    # --- Tempo real ----------------------------------------------------------

    async def connect(self, request, query):
        """``/ws?key=CHAVE&topics=fridge,alert``; sem topics recebe tudo."""
        if (request.headers.get("Upgrade") or "").lower() != "websocket":
            return Response("Esperava um WebSocket.", status=426)
        if not key_is_valid(self.settings, query.get("key", [""])[0]):
            return Response("Falta a chave de acesso ou está errada.", status=401)
        topics = {t.strip() for t in query.get("topics", [""])[0].split(",") if t.strip()}
        if topics - TOPICS:
            return Response(f"Tópicos válidos: {', '.join(sorted(TOPICS))}.", status=400)
        client, server = js.WebSocketPair.new().object_values()
        # Com acceptWebSocket o objeto pode hibernar sem cortar as ligações.
        self.ctx.acceptWebSocket(server, js.JSON.parse(json.dumps(sorted(topics or TOPICS))))
        server.send(self.message("connected", {}, 0))
        await self.start_simulator()
        return Response(None, status=101, web_socket=client)

    def message(self, name, data, number):
        return json.dumps({"id": number, "type": name, "emitted_at": now(), "data": data},
                          ensure_ascii=False)

    def publish(self, events):
        for name, data in events:
            sockets = self.ctx.getWebSockets(name.split(".")[0])
            if not len(sockets):
                continue
            # Cresce sempre, mesmo depois de o objeto ter estado fora de memória.
            self.last_event = max(self.last_event + 1, int(time.time() * 1000))
            text = self.message(name, data, self.last_event)
            for socket in sockets:
                try:
                    socket.send(text)
                except Exception:  # ligação já fechada
                    pass

    async def webSocketMessage(self, socket, message):
        """O canal é só de saída; as mensagens dos clientes servem para manter a ligação."""

    async def webSocketClose(self, socket, code, reason, clean):
        try:
            socket.close()
        except Exception:  # já estava fechada
            pass

    # --- Simulador -------------------------------------------------------------

    async def start_simulator(self):
        if self.settings.simulator and not await self.ctx.storage.getAlarm():
            await self.schedule()

    async def schedule(self):
        await self.ctx.storage.setAlarm(int((time.time() + self.settings.tick_seconds) * 1000))

    async def alarm(self, info=None):
        """Só corre com alguém ligado ou uma anomalia ativa, para não gastar o plano grátis."""
        if not self.settings.simulator:
            return
        active = twin.tick(self.db, self.settings, self.rng)
        if active or len(self.ctx.getWebSockets()):
            await self.schedule()

    # --- Tracing -----------------------------------------------------------------

    def export(self, trace):
        if self.settings.otlp_endpoint:
            task = asyncio.ensure_future(self.send_trace(trace.payload()))
            proxy = create_proxy(task)  # libertado no fim do envio
            task.add_done_callback(lambda _: proxy.destroy())
            self.ctx.waitUntil(proxy)

    async def send_trace(self, payload):
        headers = {"Content-Type": "application/json"}
        for item in self.settings.otlp_headers.split(","):
            name, separator, value = item.partition("=")
            if separator:
                headers[name.strip()] = value.strip()
        try:
            response = await js.fetch(self.settings.otlp_endpoint + "/v1/traces", js.JSON.parse(
                json.dumps({"method": "POST", "headers": headers, "body": payload})))
            if not response.ok:
                print(f"O Jaeger recusou o trace: HTTP {response.status}")
        except Exception as exc:
            print(f"Não foi possível enviar o trace: {exc}")
