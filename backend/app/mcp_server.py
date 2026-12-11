"""MCP-сервер «Сделки»: AI-агент управляет CRM личным API-токеном пользователя.

Инструменты не ходят в базу сами. Каждый вызов — запрос к REST этого же приложения
внутри процесса, с заголовком Authorization вызывающего. Поэтому токен, RLS, роли и
запрет [браузер] проверяет тот же код, что и для обычного API.
"""

import copy
import uuid
from datetime import date
from typing import Annotated, Any, Literal

import httpx2
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.providers.openapi import MCPType
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

MCP_PATH = "/mcp"

INSTRUCTIONS = (
    "CRM «Сделка». Все действия выполняются от имени владельца токена и только в его "
    "организации. Связи передаются идентификаторами (UUID): найдите нужную запись поиском "
    "и возьмите её id. Справочники — list_stages, list_users, list_custom_fields, "
    "list_loss_reasons. Удаление необратимо, корзины нет."
)

# Инструменты, которые строятся из OpenAPI: «МЕТОД путь» → (имя инструмента, описание
# для агента). Это и список разрешённого: эндпоинт, которого здесь нет, в MCP не попадает.
# Эндпоинты [браузер] сюда не добавлять — с токеном они всё равно ответят 403.
GENERATED_TOOLS: dict[str, tuple[str, str]] = {
    "GET /api/auth/me": ("get_me", "Кто я: пользователь токена, его роль и организация."),
    "GET /api/org": ("get_org", "Организация: название и валюта."),
    "PATCH /api/org": (
        "update_org",
        "Изменить название или валюту организации. Нужны права администратора.",
    ),
    "POST /api/org/demo-data": (
        "load_demo_data",
        "Залить демо-данные в организацию. Нужны права администратора.",
    ),
    "DELETE /api/org/demo-data": (
        "delete_demo_data",
        "Удалить все демо-данные организации. Необратимо. Нужны права администратора.",
    ),
    "GET /api/users": ("list_users", "Участники организации: id, имя, почта, роль, статус."),
    "GET /api/stages": (
        "list_stages",
        "Стадии воронки по порядку. У закрывающей стадии isClosing = true.",
    ),
    "POST /api/stages": (
        "create_stage",
        "Добавить стадию перед закрывающей. Нужны права администратора.",
    ),
    "PATCH /api/stages/{stage_id}": (
        "rename_stage",
        "Переименовать стадию. Нужны права администратора.",
    ),
    "PUT /api/stages/order": (
        "reorder_stages",
        (
            "Задать порядок стадий полным списком id; закрывающая всегда последняя. Нужны "
            "права администратора."
        ),
    ),
    "DELETE /api/stages/{stage_id}": (
        "delete_stage",
        (
            "Удалить стадию. Если на ней есть сделки, обязателен moveTo — стадия, куда их "
            "перенести. Закрывающую удалить нельзя. Необратимо. Нужны права администратора."
        ),
    ),
    "POST /api/companies": ("create_company", "Создать компанию."),
    "PATCH /api/companies/{company_id}": (
        "update_company",
        "Изменить поля компании; передаются только меняемые.",
    ),
    "DELETE /api/companies/{company_id}": (
        "delete_company",
        (
            "Удалить компанию. Откажет, если у неё есть сделки или контакты. Необратимо. "
            "Нужны права администратора."
        ),
    ),
    "POST /api/contacts": ("create_contact", "Создать контакт в компании."),
    "PATCH /api/contacts/{contact_id}": (
        "update_contact",
        "Изменить поля контакта; передаются только меняемые.",
    ),
    "DELETE /api/contacts/{contact_id}": (
        "delete_contact",
        (
            "Удалить контакт; сделки и активности остаются без контакта. Необратимо. Нужны "
            "права администратора."
        ),
    ),
    "POST /api/deals": ("create_deal", "Создать сделку. Она попадает на первую стадию воронки."),
    "PATCH /api/deals/{deal_id}": (
        "update_deal",
        (
            "Изменить поля сделки; передаются только меняемые. Стадию меняет move_deal, не "
            "этот инструмент."
        ),
    ),
    "POST /api/deals/{deal_id}/move": (
        "move_deal",
        (
            "Перенести сделку на другую стадию. Для закрывающей стадии обязателен outcome "
            "(won или lost), для lost — ещё и lostReason. Возврат с закрывающей стадии "
            "сбрасывает исход."
        ),
    ),
    "DELETE /api/deals/{deal_id}": (
        "delete_deal",
        (
            "Удалить сделку вместе с её задачами; активности остаются без сделки. "
            "Необратимо. Нужны права администратора."
        ),
    ),
    "POST /api/tasks": (
        "create_task",
        "Создать задачу по сделке. Исполнитель по умолчанию — владелец токена.",
    ),
    "PATCH /api/tasks/{task_id}": (
        "update_task",
        "Изменить задачу: название, срок, исполнителя или отметку «выполнена».",
    ),
    "DELETE /api/tasks/{task_id}": ("delete_task", "Удалить задачу. Необратимо."),
    "POST /api/activities": (
        "create_activity",
        (
            "Записать активность по компании: звонок, письмо, встречу или заметку. Автор — "
            "владелец токена, дата по умолчанию сегодня."
        ),
    ),
    "DELETE /api/activities/{activity_id}": (
        "delete_activity",
        "Удалить активность. Чужую может удалить только администратор. Необратимо.",
    ),
    "GET /api/custom-fields": (
        "list_custom_fields",
        "Дополнительные поля сделок, контактов и компаний.",
    ),
    "POST /api/custom-fields": (
        "create_custom_field",
        "Добавить дополнительное поле. Нужны права администратора.",
    ),
    "PATCH /api/custom-fields/{field_id}": (
        "update_custom_field",
        "Изменить дополнительное поле. Нужны права администратора.",
    ),
    "DELETE /api/custom-fields/{field_id}": (
        "delete_custom_field",
        (
            "Удалить дополнительное поле; его значения в записях перестают показываться. "
            "Необратимо. Нужны права администратора."
        ),
    ),
    "GET /api/loss-reasons": (
        "list_loss_reasons",
        "Справочник причин проигрыша со счётчиком сделок.",
    ),
    "POST /api/loss-reasons": (
        "create_loss_reason",
        "Добавить причину проигрыша. Нужны права администратора.",
    ),
    "PATCH /api/loss-reasons/{reason_id}": (
        "rename_loss_reason",
        (
            "Переименовать причину проигрыша; у сделок с ней причина тоже меняется. Нужны "
            "права администратора."
        ),
    ),
    "DELETE /api/loss-reasons/{reason_id}": (
        "delete_loss_reason",
        "Удалить причину проигрыша из справочника. Нужны права администратора.",
    ),
}

DEFAULT_LIMIT = 50
LimitArg = Annotated[
    int, Field(ge=1, le=100, description="Сколько записей вернуть, не больше 100.")
]
QueryArg = Annotated[
    str | None, Field(max_length=200, description="Подстрока названия, без учёта регистра.")
]
READ_ONLY = ToolAnnotations(read_only_hint=True)


def _authorization(request: httpx2.Request) -> None:
    """Подписывает внутренний запрос к REST токеном того, кто вызвал инструмент.
    Cookie не передаётся: MCP работает только с API-токеном."""
    token = get_http_headers(include={"authorization"}).get("authorization")
    if token:
        request.headers["authorization"] = token


async def _sign(request: httpx2.Request) -> None:
    _authorization(request)


def internal_client(app: ASGIApp, *, sign: bool) -> httpx2.AsyncClient:
    """Клиент для запросов к REST внутри процесса. Клиент один на всех вызывающих, поэтому
    ничего от запроса к запросу не хранит."""

    async def forget_cookies(_response: httpx2.Response) -> None:
        # Cookie из ответа одному пользователю не должна уйти в запрос другого.
        client.cookies.clear()

    client = httpx2.AsyncClient(
        # Необработанное исключение REST — это ответ 500, как для обычного клиента, а не
        # текст исключения в ответе инструмента.
        transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://api.internal",
        event_hooks={"request": [_sign] if sign else [], "response": [forget_cookies]},
    )
    return client


def _error_text(response: httpx2.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    return f"{response.status_code}: {detail or response.text[:500]}"


def build_mcp(app: FastAPI) -> FastMCP:
    client = internal_client(app, sign=True)
    # Копия схемы без cookie-параметров: сессия браузера в MCP не участвует, и агенту
    # незачем видеть аргумент session у каждого инструмента.
    spec = copy.deepcopy(app.openapi())
    for operations in spec["paths"].values():
        for operation in operations.values():
            operation["parameters"] = [
                p for p in operation.get("parameters", []) if p.get("in") != "cookie"
            ]
    names = {
        operation["operationId"]: GENERATED_TOOLS[f"{method.upper()} {path}"][0]
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
        if f"{method.upper()} {path}" in GENERATED_TOOLS
    }

    def route_type(route, _default: MCPType) -> MCPType:
        key = f"{route.method.upper()} {route.path}"
        return MCPType.TOOL if key in GENERATED_TOOLS else MCPType.EXCLUDE

    def describe(route, component) -> None:
        method = route.method.upper()
        component.description = GENERATED_TOOLS[f"{method} {route.path}"][1]
        component.annotations = ToolAnnotations(
            read_only_hint=method == "GET", destructive_hint=method == "DELETE"
        )

    mcp = FastMCP.from_openapi(
        openapi_spec=spec,
        client=client,
        name="Сделка",
        instructions=INSTRUCTIONS,
        route_map_fn=route_type,
        mcp_component_fn=describe,
        mcp_names=names,
        # Заголовки клиента в REST не пробрасываем, кроме Authorization (см. _sign).
        forward_client_headers=False,
    )

    async def search(path: str, limit: int, **filters: Any) -> dict[str, Any]:
        params = {
            k: str(v).lower() if isinstance(v, bool) else str(v)
            for k, v in filters.items()
            if v is not None
        }
        response = await client.get(path, params={**params, "limit": limit})
        if response.status_code != 200:
            raise ToolError(_error_text(response))
        items = response.json()
        total = int(response.headers.get("x-total-count", len(items)))
        result: dict[str, Any] = {"items": items, "total": total, "truncated": total > len(items)}
        if result["truncated"]:
            result["hint"] = (
                f"Показано {len(items)} из {total}. Страниц нет — сузьте фильтры, "
                "чтобы увидеть остальные."
            )
        return result

    @mcp.tool(annotations=READ_ONLY)
    async def search_deals(
        q: QueryArg = None,
        stageId: Annotated[
            uuid.UUID | None, Field(description="Стадия, id из list_stages.")
        ] = None,
        ownerId: Annotated[
            uuid.UUID | None, Field(description="Ответственный, id из list_users.")
        ] = None,
        companyId: Annotated[uuid.UUID | None, Field(description="Компания.")] = None,
        status: Annotated[
            Literal["open", "won", "lost"] | None,
            Field(description="open — в работе, won — выиграна, lost — проиграна."),
        ] = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Найти сделки. Фильтры сочетаются по «И», новые сверху. Без фильтров — последние
        сделки организации."""
        return await search(
            "/api/deals",
            limit,
            q=q,
            stageId=stageId,
            ownerId=ownerId,
            companyId=companyId,
            status=status,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def search_companies(
        q: QueryArg = None, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Найти компании по названию, новые сверху."""
        return await search("/api/companies", limit, q=q)

    @mcp.tool(annotations=READ_ONLY)
    async def search_contacts(
        q: Annotated[
            str | None, Field(max_length=200, description="Подстрока имени, без учёта регистра.")
        ] = None,
        companyId: Annotated[uuid.UUID | None, Field(description="Компания.")] = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Найти контакты по имени или компании, новые сверху."""
        return await search("/api/contacts", limit, q=q, companyId=companyId)

    @mcp.tool(annotations=READ_ONLY)
    async def list_tasks(
        dealId: Annotated[uuid.UUID | None, Field(description="Сделка.")] = None,
        assigneeId: Annotated[
            uuid.UUID | None, Field(description="Исполнитель, id из list_users.")
        ] = None,
        isDone: Annotated[
            bool | None, Field(description="true — выполненные, false — открытые.")
        ] = None,
        dueBefore: Annotated[
            date | None, Field(description="Срок не позже этой даты, включительно.")
        ] = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Задачи по сроку, ближайшие сверху. Фильтры сочетаются по «И»."""
        return await search(
            "/api/tasks",
            limit,
            dealId=dealId,
            assigneeId=assigneeId,
            isDone=isDone,
            dueBefore=dueBefore,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def list_activities(
        dealId: Annotated[uuid.UUID | None, Field(description="Сделка.")] = None,
        companyId: Annotated[uuid.UUID | None, Field(description="Компания.")] = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Активности (звонки, письма, встречи, заметки), свежие сверху."""
        return await search("/api/activities", limit, dealId=dealId, companyId=companyId)

    return mcp


class RequireApiToken:
    """Пускает к MCP только с действующим API-токеном. Проверка — запрос /api/auth/me
    внутри процесса: решает тот же код, что и для REST."""

    def __init__(self, inner: ASGIApp, api: ASGIApp) -> None:
        self.inner = inner
        self.client = internal_client(api, sign=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        token = headers.get("authorization", "")
        detail = "Нужен API-токен: заголовок Authorization: Bearer sdl_…"
        if token.lower().startswith("bearer "):
            check = await self.client.get("/api/auth/me", headers={"authorization": token})
            if check.status_code == 200:
                await self.inner(scope, receive, send)
                return
            if check.status_code == 401:
                detail = check.json().get("detail", detail)
        response = JSONResponse(
            {"detail": detail}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)
