"""Cliente HTTP pequeno para o contrato real da branch api."""

from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"API {status} {code}: {message}")
        self.status = status
        self.code = code


class ApiClient:
    def __init__(self, base_url: str, token: str, restaurant_id: str = "smartrest", timeout: float = 20):
        if not base_url.startswith(("http://", "https://")) or not token:
            raise ValueError("Definir URL HTTP(S) e chave da API")
        self.root = (base_url.rstrip("/") + "/api/v1/restaurants/"
                     + quote(restaurant_id, safe=""))
        self.token = token
        self.timeout = timeout

    def request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
        url = self.root + path
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if body is not None else {}),
        })
        try:
            with urlopen(req, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                error = json.load(exc)
            except (ValueError, OSError):
                error = {}
            raise ApiError(exc.code, error.get("error", "http_error"),
                           error.get("message", str(exc.reason))) from exc
        except URLError as exc:
            raise ConnectionError(f"Não foi possível contactar a API: {exc.reason}") from exc

    def get(self, path: str, **params) -> dict:
        return self.request("GET", path, params={k: v for k, v in params.items() if v is not None})

    def put(self, path: str, body: dict) -> dict:
        return self.request("PUT", path, body=body)

    def post(self, path: str, body: dict) -> dict:
        return self.request("POST", path, body=body)

    def fetch_sales(self, to: str | None = None) -> list[dict]:
        rows, cursor = [], ""
        while cursor is not None:
            page = self.get("/sales/daily", cursor=cursor, limit=5000, to=to)
            rows.extend(page["items"])
            cursor = page["next_cursor"]
        return rows

    def get_snapshot(self, attempts: int = 3) -> dict:
        """Lê um estado coerente; se o stock mudar durante as leituras, repete."""
        for _ in range(attempts):
            dishes = self.get("/dishes")
            recipes = self.get("/recipes")
            ingredients = self.get("/ingredients")
            batches = self.get("/inventory/batches")
            storage = self.get("/storage/state")
            config = self.get("/ai/config")
            check = self.get("/inventory/batches")
            day = dishes["business_date"]
            if (batches["version"] == check["version"]
                    and all(item["business_date"] == day for item in (recipes, ingredients, batches, storage, check))
                    and storage["inventory_version"] == batches["version"]):
                return {
                    "business_date": day,
                    "inventory_version": batches["version"],
                    "inventory_updated_at": batches["updated_at"],
                    "catalog_version": dishes["version"],
                    "config_version": config["version"],
                    "config_updated_at": config["updated_at"],
                    "dishes": dishes["items"], "recipes": recipes["items"],
                    "ingredients": ingredients["items"], "batches": batches["items"],
                    "storage": storage["items"], "config": config,
                }
        raise RuntimeError("O inventário mudou durante a leitura; tentar novamente")
