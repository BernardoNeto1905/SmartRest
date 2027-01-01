"""Login e contas dos funcionários."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from .. import auth
from ..config import Settings
from ..db import Db, now
from ..domain import DomainError, envelope, need
from ..schemas import EmployeeIn, EmployeePatch, LoginIn, RefreshIn


def current(request: Request) -> dict:
    """Quem faz o pedido, já identificado em app.py."""
    return request.scope["who"]


Who = Annotated[dict, Depends(current)]


def employees(tx) -> dict[int, dict]:
    return tx.cached("employees", lambda: {r["employee_id"]: r for r in tx.all(
        "SELECT employee_id, name, email, role, active, created_at FROM employees ORDER BY employee_id")})


def routes(db: Db, settings: Settings, derive) -> APIRouter:
    api = APIRouter(tags=["funcionários"])

    def tokens(result: dict) -> dict:
        return {**result, "employee": auth.employee_view(result["employee"], settings)}

    @api.post("/auth/login")
    async def login(body: LoginIn):
        """Não precisa de chave. Ao fim de 5 falhas o email fica bloqueado 5 minutos."""
        return tokens(await auth.log_in(db, body.email.lower(), body.password, derive))

    @api.post("/auth/refresh")
    def refresh(body: RefreshIn):
        """Troca o `refresh_token` por tokens novos. Os antigos deixam de valer."""
        return tokens(auth.refresh(db, body.refresh_token))

    @api.get("/auth/me")
    def me(who: Who):
        if who["employee_id"] is None:
            raise DomainError(404, "not_found", "A chave da API não pertence a um funcionário.")
        return auth.employee_view(who, settings)

    @api.post("/auth/logout", status_code=204)
    def logout(who: Who):
        if who["login_id"] is not None:
            db.write(lambda tx: auth.log_out(tx, "login_id", who["login_id"]))

    @api.get("/employees")
    def list_employees():
        return db.read(lambda tx: envelope(tx, settings, "config", [
            {**e, "active": bool(e["active"])} for e in employees(tx).values()]))

    def store(work):
        def checked(tx):
            tx.forget("employees")
            employee_id = work(tx)
            row = need(employees(tx).get(employee_id), "Funcionário não encontrado.")
            return {**row, "active": bool(row["active"])}
        return db.write(checked)

    @api.post("/employees", status_code=201)
    async def create_employee(body: EmployeeIn):
        """Precisa da chave da API ou de uma conta de gestor."""
        password = await auth.hash_password(body.password, derive)

        def work(tx):
            email = body.email.lower()
            if tx.one("SELECT 1 FROM employees WHERE email = ?", email):
                raise DomainError(409, "email_exists", "Já existe um funcionário com este email.")
            return tx.value("INSERT INTO employees (name, email, role, password_hash, created_at)"
                            " VALUES (?,?,?,?,?) RETURNING employee_id",
                            body.name, email, body.role, password, now())
        return store(work)

    @api.patch("/employees/{employee_id}")
    async def patch_employee(employee_id: int, body: EmployeePatch):
        """Mudar a password ou desativar a conta termina as sessões abertas."""
        changes = body.model_dump(exclude_none=True)
        if "password" in changes:
            changes["password_hash"] = await auth.hash_password(changes.pop("password"), derive)

        def work(tx):
            for field, value in changes.items():
                tx.all(f"UPDATE employees SET {field} = ? WHERE employee_id = ?",
                       int(value) if field == "active" else value, employee_id)
            if "password_hash" in changes or body.active is False:
                auth.log_out(tx, "employee_id", employee_id)
            return employee_id
        return store(work)

    return api
