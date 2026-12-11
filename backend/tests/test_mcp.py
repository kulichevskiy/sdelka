"""MCP-сервер: доступ только по API-токену, права и изоляция — те же, что у REST."""

import asyncio
import json

import pytest
from httpx import AsyncClient

from app.main import app
from app.mcp_server import GENERATED_TOOLS
from tests.conftest import invite_and_accept, make_company, make_deal, new_client, register

HEADERS = {"accept": "application/json, text/event-stream"}


@pytest.fixture(scope="session", autouse=True)
async def mcp_lifespan():
    """ASGITransport не запускает lifespan, а без него менеджер сессий MCP не работает.
    Lifespan держит отдельная задача: войти в него и выйти нужно из одной и той же."""
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    await started.wait()
    yield
    stop.set()
    await task


async def issue_token(client: AsyncClient) -> str:
    r = await client.post("/api/auth/api-tokens", json={"name": "Агент"})
    assert r.status_code == 201, r.text
    return r.json()["token"]


async def rpc(token: str | None, method: str, params: dict | None = None):
    """Запрос JSON-RPC к /mcp отдельным клиентом без cookie: только токен."""
    headers = dict(HEADERS)
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    async with await new_client() as c:
        return await c.post("/mcp", json=body, headers=headers)


async def call(token: str, tool: str, **arguments) -> tuple[bool, dict | str]:
    """Вызывает инструмент. Возвращает (успех, данные или текст ошибки)."""
    r = await rpc(token, "tools/call", {"name": tool, "arguments": arguments})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    if result.get("isError"):
        return False, result["content"][0]["text"]
    if result.get("structuredContent") is not None:
        return True, result["structuredContent"]
    text = result["content"][0]["text"] if result.get("content") else ""
    return True, json.loads(text) if text else {}


async def test_requires_valid_token(client):
    await register(client)
    r = await rpc(None, "tools/list")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert (await rpc("sdl_wrong", "tools/list")).status_code == 401

    # Cookie-сессия браузера к MCP не пускает.
    r = await client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=HEADERS
    )
    assert r.status_code == 401

    token = await issue_token(client)
    assert (await rpc(token, "tools/list")).status_code == 200
    token_id = (await client.get("/api/auth/api-tokens")).json()[0]["id"]
    assert (await client.delete(f"/api/auth/api-tokens/{token_id}")).status_code == 204
    assert (await rpc(token, "tools/list")).status_code == 401

    # Вне /api и /mcp ничего нет, и токен для этого ответа не нужен.
    assert (await client.get("/nope")).status_code == 404
    assert (await client.post("/MCP", json={}, headers=HEADERS)).status_code == 404
    assert (await client.post("/mcp/x", json={}, headers=HEADERS)).status_code == 404


async def test_mcp_route_leaves_rest_routing_alone(client):
    """MCP — один маршрут: чужой метод и лишний слэш в REST отвечают как раньше."""
    await register(client)
    assert (await client.put("/api/deals")).status_code == 405
    assert (await client.post("/api/health")).status_code == 405
    r = await client.get("/api/deals/")
    assert r.status_code == 307 and r.headers["location"].endswith("/api/deals")


async def test_internal_error_is_not_leaked(client, monkeypatch):
    """Сбой внутри REST агент видит как 500, без текста исключения."""
    from app.api.routers import stages

    await register(client)
    token = await issue_token(client)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("SECRET postgresql://crm:pw@db/crm")

    monkeypatch.setattr(stages, "_ordered", boom)
    ok, error = await call(token, "list_stages")
    assert not ok and "500" in error and "SECRET" not in error


async def test_concurrent_callers_keep_their_identity(client):
    """Токен подставляется из контекста запроса: параллельные вызовы не путают организации."""
    me = await register(client)
    stranger = await new_client()
    other = await register(stranger)
    tokens = {me["user"]["id"]: await issue_token(client)}
    tokens[other["user"]["id"]] = await issue_token(stranger)
    await make_company(client, "ООО Своя")

    async def check(user_id: str, token: str) -> None:
        ok, who = await call(token, "get_me")
        assert ok and who["user"]["id"] == user_id
        ok, found = await call(token, "search_companies")
        assert ok and found["total"] == (1 if user_id == me["user"]["id"] else 0)

    await asyncio.gather(*(check(uid, tok) for uid, tok in tokens.items() for _ in range(15)))
    await stranger.aclose()


async def test_tool_list(client):
    await register(client)
    r = await rpc(await issue_token(client), "tools/list")
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    generated = {name for name, _ in GENERATED_TOOLS.values()}
    manual = {
        "search_deals",
        "search_companies",
        "search_contacts",
        "list_tasks",
        "list_activities",
    }
    assert set(tools) == generated | manual
    assert all(t["description"] for t in tools.values())
    # Сессия браузера и управление доступом агенту не видны.
    assert not any("session" in t["inputSchema"].get("properties", {}) for t in tools.values())
    assert not any(word in name for name in tools for word in ("token", "invite", "password"))
    assert tools["delete_deal"]["annotations"]["destructiveHint"] is True
    assert tools["search_deals"]["annotations"]["readOnlyHint"] is True
    assert tools["create_deal"]["annotations"]["readOnlyHint"] is False


async def test_generated_tools_point_to_real_routes(client):
    """Опечатка в GENERATED_TOOLS молча убрала бы инструмент — ловим её здесь."""
    paths = app.openapi()["paths"]
    for key in GENERATED_TOOLS:
        method, path = key.split(" ")
        assert method.lower() in paths.get(path, {}), key


async def test_crm_flow(client):
    me = await register(client)
    token = await issue_token(client)

    ok, who = await call(token, "get_me")
    assert ok and who["user"]["id"] == me["user"]["id"]

    ok, company = await call(token, "create_company", name="ООО Ромашка")
    assert ok, company
    ok, deal = await call(token, "create_deal", title="Поставка", companyId=company["id"])
    assert ok and deal["ownerId"] == me["user"]["id"]
    ok, deal = await call(token, "update_deal", deal_id=deal["id"], amount=500)
    assert ok and deal["amount"] == 500

    ok, stages = await call(token, "list_stages")
    closing = next(s for s in stages["result"] if s["isClosing"])
    ok, error = await call(token, "move_deal", deal_id=deal["id"], stageId=closing["id"])
    assert not ok and "исход" in error
    ok, moved = await call(
        token, "move_deal", deal_id=deal["id"], stageId=closing["id"], outcome="won"
    )
    assert ok and moved["outcome"] == "won"

    ok, task = await call(
        token, "create_task", dealId=deal["id"], title="Счёт", dueDate="2026-09-10"
    )
    assert ok and task["assigneeId"] == me["user"]["id"]
    ok, activity = await call(
        token, "create_activity", companyId=company["id"], dealId=deal["id"], type="call", note="ок"
    )
    assert ok and activity["authorId"] == me["user"]["id"]

    ok, found = await call(token, "search_deals", q="постав", status="won")
    assert ok and [d["id"] for d in found["items"]] == [deal["id"]]
    assert found["total"] == 1 and found["truncated"] is False
    ok, found = await call(token, "search_deals", status="open")
    assert ok and found["items"] == []
    ok, found = await call(token, "list_tasks", dealId=deal["id"], isDone=False)
    assert ok and [t["id"] for t in found["items"]] == [task["id"]]
    ok, found = await call(token, "list_activities", dealId=deal["id"])
    assert ok and len(found["items"]) == 1
    ok, found = await call(token, "search_companies", q="ромаш")
    assert ok and found["items"][0]["id"] == company["id"]

    ok, _ = await call(token, "delete_deal", deal_id=deal["id"])
    assert ok
    assert (await client.get("/api/deals")).json() == []


async def test_search_reports_truncation(client):
    await register(client)
    token = await issue_token(client)
    company = await make_company(client)
    for i in range(3):
        await make_deal(client, company["id"], f"Сделка {i}")
    ok, found = await call(token, "search_deals", limit=2)
    assert ok and len(found["items"]) == 2
    assert found["total"] == 3 and found["truncated"] is True and "сузьте" in found["hint"]
    ok, error = await call(token, "search_deals", limit=500)
    assert not ok


async def test_member_token_has_member_rights(client):
    await register(client)
    company = await make_company(client)
    deal = await make_deal(client, company["id"])
    member = await invite_and_accept(client)
    token = await issue_token(member)

    ok, error = await call(token, "delete_deal", deal_id=deal["id"])
    assert not ok and "403" in error
    ok, error = await call(token, "create_stage", name="Лишняя")
    assert not ok and "403" in error
    ok, renamed = await call(token, "update_deal", deal_id=deal["id"], title="Новое имя")
    assert ok and renamed["title"] == "Новое имя"
    assert len((await client.get("/api/deals")).json()) == 1
    await member.aclose()


async def test_orgs_are_isolated(client):
    """Токен организации Б не видит и не меняет данные организации А."""
    await register(client)
    company = await make_company(client, "ООО Секрет")
    deal = await make_deal(client, company["id"], "Секретная сделка")
    await client.post(
        "/api/tasks", json={"dealId": deal["id"], "title": "Тайна", "dueDate": "2026-09-10"}
    )

    stranger = await new_client()
    await register(stranger)
    token = await issue_token(stranger)

    for tool, arguments in (
        ("search_deals", {}),
        ("search_deals", {"companyId": company["id"]}),
        ("search_companies", {"q": "секрет"}),
        ("search_contacts", {"companyId": company["id"]}),
        ("list_tasks", {"dealId": deal["id"]}),
        ("list_activities", {"companyId": company["id"]}),
    ):
        ok, found = await call(token, tool, **arguments)
        assert ok and found["items"] == [] and found["total"] == 0, tool

    ok, error = await call(token, "update_deal", deal_id=deal["id"], title="Взлом")
    assert not ok and "404" in error
    ok, error = await call(token, "delete_deal", deal_id=deal["id"])
    assert not ok and "404" in error
    ok, error = await call(token, "move_deal", deal_id=deal["id"], stageId=deal["stageId"])
    assert not ok and "404" in error
    ok, error = await call(token, "create_deal", title="Чужая", companyId=company["id"])
    assert not ok and "422" in error
    ok, error = await call(
        token, "create_task", dealId=deal["id"], title="Чужая", dueDate="2026-09-10"
    )
    assert not ok and "422" in error

    untouched = (await client.get("/api/deals")).json()
    assert [d["title"] for d in untouched] == ["Секретная сделка"]
    assert len((await client.get("/api/tasks")).json()) == 1
    await stranger.aclose()
