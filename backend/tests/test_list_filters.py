"""Фильтры и limit у списков: без параметров эндпоинты отдают всё, как раньше."""

from tests.conftest import make_company, make_deal, new_client, register


async def test_deals_filters_and_limit(client):
    me = await register(client)
    romashka = await make_company(client, "ООО Ромашка")
    vasilek = await make_company(client, "ООО Василёк")
    first = await make_deal(client, romashka["id"], "Поставка 100% хлопка")
    second = await make_deal(client, romashka["id"], "Поставка льна")
    third = await make_deal(client, vasilek["id"], "Аудит")
    stages = (await client.get("/api/stages")).json()
    closing = next(s for s in stages if s["isClosing"])
    await client.post(
        f"/api/deals/{second['id']}/move", json={"stageId": closing["id"], "outcome": "won"}
    )
    await client.post(
        f"/api/deals/{third['id']}/move",
        json={"stageId": closing["id"], "outcome": "lost", "lostReason": "Дорого"},
    )

    async def ids(**params) -> set[str]:
        r = await client.get("/api/deals", params=params)
        assert r.status_code == 200, r.text
        return {d["id"] for d in r.json()}

    everything = {first["id"], second["id"], third["id"]}
    r = await client.get("/api/deals")
    assert {d["id"] for d in r.json()} == everything and "x-total-count" not in r.headers

    assert await ids(q="поставка") == {first["id"], second["id"]}
    # % и _ ищутся буквально, а не как шаблон.
    assert await ids(q="100%") == {first["id"]}
    assert await ids(q="%") == {first["id"]}
    assert await ids(q="_") == set()
    assert await ids(companyId=vasilek["id"]) == {third["id"]}
    assert await ids(stageId=closing["id"]) == {second["id"], third["id"]}
    assert await ids(ownerId=me["user"]["id"]) == everything
    assert await ids(status="open") == {first["id"]}
    assert await ids(status="won") == {second["id"]}
    assert await ids(status="lost") == {third["id"]}
    assert await ids(q="поставка", status="won") == {second["id"]}

    r = await client.get("/api/deals", params={"companyId": romashka["id"], "limit": 1})
    assert len(r.json()) == 1 and r.headers["x-total-count"] == "2"
    assert (await client.get("/api/deals", params={"limit": 0})).status_code == 422
    assert (await client.get("/api/deals", params={"limit": 101})).status_code == 422
    assert (await client.get("/api/deals", params={"status": "closed"})).status_code == 422


async def test_companies_and_contacts_filters(client):
    await register(client)
    romashka = await make_company(client, "ООО Ромашка")
    vasilek = await make_company(client, "ИП Василёк")
    for name, company in (("Игорь Петров", romashka), ("Ольга Петрова", vasilek)):
        r = await client.post("/api/contacts", json={"name": name, "companyId": company["id"]})
        assert r.status_code == 201

    r = await client.get("/api/companies", params={"q": "ромаш"})
    assert [c["id"] for c in r.json()] == [romashka["id"]]
    r = await client.get("/api/companies", params={"limit": 1})
    assert len(r.json()) == 1 and r.headers["x-total-count"] == "2"

    r = await client.get("/api/contacts", params={"q": "петров"})
    assert len(r.json()) == 2
    r = await client.get("/api/contacts", params={"q": "петров", "companyId": vasilek["id"]})
    assert [c["name"] for c in r.json()] == ["Ольга Петрова"]


async def test_tasks_and_activities_filters(client):
    me = await register(client)
    company = await make_company(client)
    other_company = await make_company(client, "ООО Василёк")
    deal = await make_deal(client, company["id"])
    other = await make_deal(client, other_company["id"], "Другая")
    for deal_id, title, due in (
        (deal["id"], "Позвонить", "2026-09-10"),
        (deal["id"], "Отправить КП", "2026-09-20"),
        (other["id"], "Встреча", "2026-09-15"),
    ):
        body = {"dealId": deal_id, "title": title, "dueDate": due}
        r = await client.post("/api/tasks", json=body)
        assert r.status_code == 201
    tasks = (await client.get("/api/tasks")).json()
    assert [t["title"] for t in tasks] == ["Позвонить", "Встреча", "Отправить КП"]
    await client.patch(f"/api/tasks/{tasks[0]['id']}", json={"isDone": True})

    async def titles(**params) -> list[str]:
        r = await client.get("/api/tasks", params=params)
        assert r.status_code == 200, r.text
        return [t["title"] for t in r.json()]

    assert await titles(dealId=deal["id"]) == ["Позвонить", "Отправить КП"]
    assert await titles(isDone="false") == ["Встреча", "Отправить КП"]
    assert await titles(isDone="true") == ["Позвонить"]
    assert await titles(dueBefore="2026-09-15") == ["Позвонить", "Встреча"]
    assert await titles(assigneeId=me["user"]["id"], limit=2) == ["Позвонить", "Встреча"]
    assert await titles(assigneeId=company["id"]) == []

    for company_id, deal_id, note in (
        (company["id"], deal["id"], "по сделке"),
        (company["id"], None, "по компании"),
        (other_company["id"], other["id"], "чужая"),
    ):
        r = await client.post(
            "/api/activities",
            json={"companyId": company_id, "dealId": deal_id, "type": "call", "note": note},
        )
        assert r.status_code == 201
    r = await client.get("/api/activities", params={"dealId": deal["id"]})
    assert [a["note"] for a in r.json()] == ["по сделке"]
    r = await client.get("/api/activities", params={"companyId": company["id"]})
    assert {a["note"] for a in r.json()} == {"по сделке", "по компании"}
    r = await client.get("/api/activities", params={"limit": 2})
    assert len(r.json()) == 2 and r.headers["x-total-count"] == "3"


async def test_filters_do_not_cross_orgs(client):
    """Фильтр по id чужой организации ничего не находит, счётчик чужие записи не считает."""
    await register(client)
    company = await make_company(client)
    deal = await make_deal(client, company["id"], "Секретная сделка")
    await client.post(
        "/api/tasks", json={"dealId": deal["id"], "title": "Тайна", "dueDate": "2026-09-10"}
    )
    await client.post(
        "/api/activities", json={"companyId": company["id"], "type": "note", "note": "тайна"}
    )

    stranger = await new_client()
    await register(stranger)
    for path, params in (
        ("/api/deals", {"companyId": company["id"]}),
        ("/api/deals", {"q": "секретная"}),
        ("/api/companies", {"q": "ромашка"}),
        ("/api/contacts", {"companyId": company["id"]}),
        ("/api/tasks", {"dealId": deal["id"]}),
        ("/api/activities", {"companyId": company["id"]}),
    ):
        r = await stranger.get(path, params={**params, "limit": 10})
        assert r.status_code == 200, r.text
        assert r.json() == [] and r.headers["x-total-count"] == "0", path
    await stranger.aclose()
