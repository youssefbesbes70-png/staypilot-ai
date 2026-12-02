import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.agents.provider import GeminiProvider, Settings
from backend.main import create_app
from backend.portfolio import COOKIE, PortfolioAccess


@pytest.mark.skipif(not os.getenv("STAYPILOT_TEST_DATABASE_URL"), reason="requires disposable PostgreSQL")
def test_public_portfolio_across_instances(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["STAYPILOT_TEST_DATABASE_URL"])
    monkeypatch.setenv("STAYPILOT_DEMO_PASSWORD", "portfolio-test-long-stable-hmac-secret")
    monkeypatch.setenv("STAYPILOT_PUBLIC_DEMO", "1")
    monkeypatch.setenv("STAYPILOT_PUBLIC_PAID_SESSION_DAY", "1")
    monkeypatch.setenv("STAYPILOT_PUBLIC_RESETS_SESSION_MIN", "1")
    origin = {"Origin": "https://testserver"}
    def client():
        return TestClient(create_app(llm_provider=GeminiProvider(Settings())), base_url="https://testserver")

    with client() as a, client() as b, client() as other_worker:
        assert a.get("/api/tickets").status_code == 401
        assert a.get("/docs").status_code == 404
        assert a.get("/openapi.json").status_code == 404
        assert a.get("/api/arbio/people").status_code == 404
        with ThreadPoolExecutor(2) as pool:
            pages = list(pool.map(lambda browser: browser.get("/"), (a, b)))
        assert all(page.status_code == 200 and "Reset Demo" in page.text for page in pages)
        assert a.cookies[COOKIE] != b.cookies[COOKIE]
        other_worker.cookies.update(a.cookies)
        for browser in (a, b, other_worker):
            assert browser.get("/guest/demo").status_code == 200
            assert browser.get("/operations").status_code == 200
        route = "/api/guest/support/messages"
        def send(browser, message, key):
            return browser.post(route, json={"message": message, "request_id": key}, headers=origin)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(send, a, "There is no hot water.", "a")
            second = pool.submit(send, b, "The bathroom is dirty.", "b")
            assert first.result().status_code == second.result().status_code == 200
        assert [x["issue_type"] for x in other_worker.get("/api/tickets").json()] == ["no_hot_water"]
        assert [x["issue_type"] for x in b.get("/api/tickets").json()] == ["dirty_bathroom"]
        assert other_worker.get("/api/operations/cases").json()
        assert a.post("/api/operations/analytics/sync", headers=origin).status_code == 429
        assert send(a, "The Wi-Fi is not working.", "fallback").json()["mode"] == "deterministic"
        replay = a.post("/api/arbio/scenarios/runs", headers=origin, json={"scenarios": ["S04"]})
        assert replay.status_code == 201
        path = "/api/arbio/scenarios/runs/" + replay.json()["run_id"]
        assert b.get(path).status_code == 404
        assert other_worker.get(path).status_code == 200
        assert a.post("/demo/reset").status_code == 403
        assert a.post("/demo/reset", headers=origin).status_code == 200
        assert other_worker.get(path).status_code == 404
        assert other_worker.get("/api/tickets").json() == []
        assert other_worker.get("/api/operations/cases").json() == []
        assert len(b.get("/api/tickets").json()) == 1
        assert a.post("/demo/reset", headers=origin).status_code == 429

        store = a.app.state.portfolio_store
        schema = "spv_" + store.fingerprint("visitor:" + a.cookies[COOKIE])[:32]
        with store.engine.connect() as socket, store.engine.connect() as message, store.engine.connect() as excess:
            assert PortfolioAccess.reserve(socket, schema, False, True, 3, socket=True)
            assert PortfolioAccess.reserve(message, schema, False, True, 3)
            assert not PortfolioAccess.reserve(excess, schema, False, True, 3, socket=True)
        with store.engine.begin() as conn:
            conn.execute(text("UPDATE public.staypilot_visitors SET expires=1 WHERE tenant=:schema"), {"schema": schema})
        old_cookie = a.cookies[COOKIE]
        assert a.get("/api/tickets").status_code == 401
        assert a.get("/").status_code == 200
        assert a.cookies[COOKIE] != old_cookie
        with store.engine.begin() as conn:
            assert conn.scalar(text("SELECT to_regnamespace(:schema)"), {"schema": schema}) is None
