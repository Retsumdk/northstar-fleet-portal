"""Every route, every role: the permission matrix is a table, and this file reads it back.

DESIGN M3's definition of done says "every route × every role asserted". The test does not
restate the table — it imports it, so a route that is added without a row fails here, and a row
that drifts from the handler fails here too.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.security import PERMISSIONS, PUBLIC, ROLES

from .conftest import login

SAMPLES = {
    "vehicle_id": "VAN-087",
    "alert_key": "ALR-NOPE-20260101T000000",
    "stop_id": "999999",
}


def routes(app) -> list[tuple[str, str]]:
    """Every method+path the app actually serves, taken from its own OpenAPI document."""
    found: list[tuple[str, str]] = []
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            found.append((method.upper(), path))
    return sorted(found)


def url_for(path: str) -> str:
    for name, value in SAMPLES.items():
        path = path.replace(f"{{{name}}}", value)
    return path


def test_every_served_route_has_a_row_in_the_matrix() -> None:
    app = create_app()
    served = set(routes(app))
    missing = [f"{method} {path}" for method, path in served if (method, path) not in PERMISSIONS]
    assert missing == [], f"routes with no permission row: {missing}"
    stale = [f"{method} {path}" for method, path in PERMISSIONS if (method, path) not in served]
    assert stale == [], f"matrix rows for routes that do not exist: {stale}"


def test_every_matrix_row_names_a_role_that_exists() -> None:
    for key, allowed in PERMISSIONS.items():
        assert allowed == PUBLIC or set(allowed) <= set(ROLES), key


def test_each_route_answers_each_role_the_way_the_matrix_says(
    client: TestClient,
) -> None:
    app = client.app
    headers = {
        role_key: login(client, role_key)
        for role_key in ("manager", "dispatcher", "driver")
    }
    by_role = {
        "fleet_manager": headers["manager"],
        "dispatcher": headers["dispatcher"],
        "driver": headers["driver"],
    }
    checked = 0
    for method, path in routes(app):
        allowed = PERMISSIONS.get((method, path))
        assert allowed is not None, f"{method} {path} is not in the matrix"
        if allowed == PUBLIC:
            continue
        url = url_for(path)
        refused = client.request(method, url)
        assert refused.status_code == 401, (
            f"{method} {url} answered an anonymous caller {refused.status_code}"
        )
        for role, header in by_role.items():
            response = client.request(method, url, headers=header)
            if role in allowed:
                assert response.status_code != 403, f"{method} {url} refused {role}"
                assert response.status_code != 401, f"{method} {url} did not accept {role}"
            else:
                assert response.status_code == 403, (
                    f"{method} {url} let {role} in with {response.status_code}"
                )
            checked += 1
    protected = [key for key, allowed in PERMISSIONS.items() if allowed != PUBLIC]
    assert checked == len(protected) * 3


def test_the_public_routes_need_no_token(client: TestClient) -> None:
    public = [key for key, allowed in PERMISSIONS.items() if allowed == PUBLIC]
    assert ("POST", "/api/v1/auth/login") in public
    assert ("GET", "/healthz") in public
    assert client.get("/healthz").status_code == 200
    assert client.post("/api/v1/auth/login", json={}).status_code == 422  # shape, not identity


def test_a_driver_can_read_their_own_card_but_not_the_fleet(client: TestClient) -> None:
    driver = login(client, "driver")
    me = client.get("/api/v1/auth/me", headers=driver)
    assert me.status_code == 200
    assert me.json()["role"] == "driver"
    assert client.get("/api/v1/fleet", headers=driver).status_code == 403
    assert client.get("/api/v1/alerts", headers=driver).status_code == 403
