import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from starlette.routing import Route

from app.api.routers import (
    activities,
    auth,
    companies,
    contacts,
    deals,
    health,
    org,
    settings,
    stages,
    tasks,
    users,
)
from app.mcp_server import MCP_PATH, RequireApiToken, build_mcp

logging.basicConfig(level=logging.INFO)
# Инструменты MCP ходят в REST внутри процесса — строка лога на каждый такой запрос лишняя.
logging.getLogger("httpx2").setLevel(logging.WARNING)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Менеджер сессий MCP живёт, пока живёт приложение.
        async with app.state.mcp_app.lifespan(app):
            yield

    app = FastAPI(
        lifespan=lifespan,
        title="Сделка API",
        version="0.1.0",
        description=(
            "API CRM «Сделка». Запросы подписываются личным токеном из раздела "
            "«Настройки → API-токены»: заголовок `Authorization: Bearer sdl_…`. Токен действует "
            "от имени пользователя и видит только его организацию."
        ),
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    api = APIRouter(prefix="/api")
    for r in (
        health,
        auth,
        org,
        users,
        stages,
        companies,
        contacts,
        deals,
        tasks,
        activities,
        settings,
    ):
        api.include_router(r.router)
    app.include_router(api)

    # MCP строится из готового OpenAPI, поэтому подключается последним. Без состояния сессии:
    # перезапуск api при деплое не рвёт подключения агентов.
    mcp_app = build_mcp(app).http_app(path=MCP_PATH, stateless_http=True, json_response=True)
    app.state.mcp_app = mcp_app
    # Один маршрут, а не mount("/"): иначе MCP перехватил бы 405 и редиректы остальных путей.
    app.router.routes.append(Route(MCP_PATH, endpoint=RequireApiToken(mcp_app, api=app)))
    return app


app = create_app()
