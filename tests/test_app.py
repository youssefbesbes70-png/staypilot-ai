import pytest
from fastapi.testclient import TestClient

from backend.config import PROJECT_ROOT
from backend.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.db")) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_home_redirects_to_guest(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/guest"


def test_guest_serves_synthetic_page(client):
    response = client.get("/guest", follow_redirects=True)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert b"fictional reservation" in response.content


def test_operations_page(client):
    response = client.get("/operations")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<h1>Operations</h1>" in response.text


def test_documentation(client):
    assert client.get("/docs").status_code == 200
    assert "/api/health" in client.get("/openapi.json").json()["paths"]
