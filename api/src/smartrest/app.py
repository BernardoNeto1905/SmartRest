"""Aplicação FastAPI: acesso, tracing e rotas do SmartRest-AR."""

import re
from collections.abc import Callable

from fastapi import APIRouter, Depends, FastAPI, Request, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPBearer

from . import auth, domain
from .config import Settings
from .db import Db, now
from .domain import DomainError
from .routes import ai, menu, operations, service, staff
from .tracing import trace

# Páginas servidas do próprio computador ou da rede local.
LOCAL_ORIGIN = (r"https?://(localhost|127\.0\.0\.1|10(\.\d+){3}|192\.168(\.\d+){2}"
                r"|172\.(1[6-9]|2\d|3[01])(\.\d+){2})(:\d+)?")
# O que o menu do cliente precisa de ler, sem chave.
PUBLIC_PATHS = re.compile(r"/|/docs|/openapi\.json|/api/(health|menu|ingredients|inventory"
                          r"|dishes/[^/]+(/alternatives)?|v1/restaurants/[^/]+/menu)|/images/.*")
PUBLIC_LOGIN = re.compile(r"/api/v1/restaurants/[^/]+/auth/(login|refresh)")


class Access:
    """Identifica quem faz o pedido e recusa o que não pode fazer. Ler o menu é público."""

    def __init__(self, app, db: Db, settings: Settings):
        self.app, self.db, self.settings = app, db, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            method, path = scope["method"], scope["path"]
            header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
            scheme, _, token = header.partition(" ")
            public = (method in ("GET", "HEAD") and PUBLIC_PATHS.fullmatch(path)
                      or method == "POST" and PUBLIC_LOGIN.fullmatch(path))
            if not public:
                who = scheme.lower() == "bearer" and auth.identify(self.db, self.settings, token.strip())
                if not who:
                    return await JSONResponse(
                        {"error": "unauthorized", "message": "É preciso entrar ou enviar uma chave válida."},
                        401, {"WWW-Authenticate": "Bearer"})(scope, receive, send)
                if not auth.may(who, method, path):
                    return await JSONResponse(
                        {"error": "forbidden", "message": "Só um gestor pode fazer isto."}, 403)(
                            scope, receive, send)
                scope["who"] = who
        await self.app(scope, receive, send)


def route_name(path: str, params: dict) -> str:
    """/api/dishes/DISH001 passa a /api/dishes/{dish_id}, para juntar os traces da mesma rota."""
    parts, left = path.split("/"), {str(v): k for k, v in params.items()}
    return "/".join(f"{{{left.pop(p)}}}" if p in left else p for p in parts)


class Tracing:
    """Um trace por pedido, com o nome da rota. ``export`` recebe-o depois da resposta."""

    def __init__(self, app, export: Callable):
        self.app, self.export = app, export

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/api/health":
            return await self.app(scope, receive, send)

        async def observe(message):
            if message["type"] == "http.response.start":
                root.set(**{"http.response.status_code": message["status"]})
                if message["status"] >= 500:
                    root.error = f"HTTP {message['status']}"
            await send(message)

        with trace(scope["method"], **{"http.request.method": scope["method"],
                                       "url.path": scope["path"]}) as current:
            root = current.spans[0]
            try:
                await self.app(scope, receive, observe)
            finally:
                if scope.get("route"):
                    route = route_name(scope["path"], scope.get("path_params", {}))
                    root.name = f"{scope['method']} {route}"
                    root.set(**{"http.route": route})
        self.export(current)


def create_app(db: Db, settings: Settings, export: Callable = lambda trace: None,
               derive: Callable = auth.derive_key) -> FastAPI:
    app = FastAPI(title="SmartRest-AR API", version="0.5.0", redoc_url=None,
                  dependencies=[Security(HTTPBearer(auto_error=False))])
    # O último a ser adicionado é o primeiro a correr.
    app.add_middleware(Access, db=db, settings=settings)
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.allowed_origins),
                       allow_origin_regex=LOCAL_ORIGIN, allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(Tracing, export=export)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError):
        return JSONResponse({"error": exc.code, "message": exc.message, **exc.details}, exc.status)

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/docs")

    @app.get("/api/health", tags=["sistema"])
    def health():
        return {"status": "ok", "restaurant_id": settings.restaurant_id,
                "business_date": db.read(lambda tx: domain.today(tx, settings)).isoformat(),
                "simulator": settings.simulator, "server_time": now()}

    def known_restaurant(r: str):
        if r != settings.restaurant_id:
            raise DomainError(404, "not_found", "Restaurante não encontrado.")

    app.include_router(menu.routes(db, settings), prefix="/api")
    restaurant = APIRouter(prefix="/api/v1/restaurants/{r}", dependencies=[Depends(known_restaurant)])
    restaurant.include_router(ai.routes(db, settings))
    restaurant.include_router(staff.routes(db, settings, derive))
    restaurant.include_router(service.routes(db, settings))
    restaurant.include_router(operations.routes(db, settings))
    app.include_router(restaurant)
    return app
