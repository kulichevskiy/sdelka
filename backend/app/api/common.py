import uuid
from typing import Annotated

from fastapi import HTTPException, Query, Response
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def get_or_404[T](db: AsyncSession, model: type[T], id: uuid.UUID, org_id: uuid.UUID) -> T:
    """Чужой объект неотличим от несуществующего — так тенанты не узнают друг о друге."""
    row = (
        await db.execute(select(model).where(model.id == id, model.org_id == org_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "Не найдено")
    return row


async def ensure_exists(
    db: AsyncSession, model, id: uuid.UUID | None, org_id: uuid.UUID, what: str
):
    """Проверка ссылки из тела запроса: чужой id → 422, а не 500 от составного FK."""
    if id is None:
        return
    row = (
        await db.execute(select(model.id).where(model.id == id, model.org_id == org_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(422, f"{what} не найден")


def apply_patch(row, patch) -> None:
    for key, value in patch.model_dump(exclude_unset=True).items():
        setattr(row, key, value)


# Фильтры списков необязательны: без параметров эндпоинт отдаёт всё, как раньше.
Limit = Annotated[
    int | None,
    Query(ge=1, le=100, description="Не больше стольких записей. Без параметра — все."),
]
Search = Annotated[
    str | None, Query(max_length=200, description="Подстрока названия, без учёта регистра.")
]


def contains(column, q: str) -> ColumnElement[bool]:
    """ILIKE по подстроке; % и _ из запроса ищутся буквально."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


async def fetch_list(db: AsyncSession, query: Select, limit: int | None, response: Response):
    """Строки списка. С limit в заголовке X-Total-Count — сколько записей подошло под
    фильтры всего: по нему клиент понимает, что выдача обрезана."""
    if limit is not None:
        total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
        response.headers["X-Total-Count"] = str(total)
        query = query.limit(limit)
    return (await db.execute(query)).scalars().all()
