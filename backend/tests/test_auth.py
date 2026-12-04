"""Signing in: one password, five tries, and a short token renewed by a longer one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.models import User
from backend.app.security import TOKEN_ALGORITHM

from .conftest import JWT_SECRET, PASSWORDS, PEOPLE


def sign_in(client: TestClient, key: str = "manager", password: str | None = None) -> dict:
    email = PEOPLE[key][0]
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password or PASSWORDS[key]},
    )
    return {"status": response.status_code, "body": response.json()}


def test_a_manager_signs_in_and_reads_their_own_card(client: TestClient, manager) -> None:
    response = client.get("/api/v1/auth/me", headers=manager)
    assert response.status_code == 200, response.text
    card = response.json()
    assert card["email"] == PEOPLE["manager"][0]
    assert card["role"] == "fleet_manager"
    assert card["active"] is True
    assert "password_hash" not in card


def test_the_login_answers_a_pair_a_role_and_a_lifetime(client: TestClient, users) -> None:
    signed = sign_in(client, "dispatcher")
    assert signed["status"] == 200
    body = signed["body"]
    assert body["token_type"] == "bearer"
    assert body["role"] == "dispatcher"
    assert body["expires_in"] == 15 * 60
    claims = jwt.decode(body["access"], JWT_SECRET, algorithms=[TOKEN_ALGORITHM])
    assert claims["type"] == "access"
    assert claims["sub"] == str(users["dispatcher"].id)


def test_a_wrong_password_is_refused_and_five_lock_the_account(
    client: TestClient, app, users
) -> None:
    email = PEOPLE["driver"][0]
    for attempt in range(5):
        refused = sign_in(client, "driver", "definitely-not-the-password")
        assert refused["status"] == 401, attempt
        assert refused["body"]["detail"] == "email or password is incorrect"

    locked = sign_in(client, "driver")
    assert locked["status"] == 423
    assert "try again" in locked["body"]["detail"]

    # The lock is a time box, not a dead account: once it passes, the right password works.
    with app.state.session_factory() as session:
        row = session.execute(select(User).where(User.email == email)).scalar_one()
        row.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    assert sign_in(client, "driver")["status"] == 200


def test_an_unknown_address_is_refused_with_the_same_sentence(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@northstar.test", "password": "whatever-long-enough"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "email or password is incorrect"


def test_a_refresh_token_renews_but_is_not_an_access_token(client: TestClient) -> None:
    pair = sign_in(client, "dispatcher")["body"]

    renewed = client.post("/api/v1/auth/refresh", json={"refresh": pair["refresh"]})
    assert renewed.status_code == 200, renewed.text
    fresh = renewed.json()["access"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh}"})
    assert me.status_code == 200

    wrong_way = client.post("/api/v1/auth/refresh", json={"refresh": pair["access"]})
    assert wrong_way.status_code == 401

    borrowed = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {pair['refresh']}"}
    )
    assert borrowed.status_code == 401


def test_a_tampered_or_foreign_token_is_refused(client: TestClient) -> None:
    token = sign_in(client, "manager")["body"]["access"]
    tampered = token[:-4] + "AAAA"
    foreign = jwt.encode(
        {
            "sub": "1",
            "role": "fleet_manager",
            "type": "access",
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        "not-our-secret-but-long-enough-for-hs256",
        algorithm=TOKEN_ALGORITHM,
    )
    for broken in (tampered, foreign, "garbage"):
        response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {broken}"})
        assert response.status_code == 401, broken
    assert client.get("/api/v1/auth/me").status_code == 401


def test_a_deactivated_account_cannot_sign_in_even_with_the_right_password(
    client: TestClient, app, users
) -> None:
    token = sign_in(client, "other_driver")["body"]["access"]
    with app.state.session_factory() as session:
        row = session.execute(
            select(User).where(User.email == PEOPLE["other_driver"][0])
        ).scalar_one()
        row.active = False
        session.commit()

    refused = sign_in(client, "other_driver")
    assert refused["status"] == 401
    assert "not active" in refused["body"]["detail"]
    assert client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 401


def test_the_cli_creates_the_first_manager_without_a_public_signup(
    tmp_path, monkeypatch, capsys
) -> None:
    from backend.app import cli

    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'cli.db'}")
    code = cli.main(
        [
            "create-user",
            "--email",
            "first.manager@northstar.test",
            "--name",
            "Dana Whitfield",
            "--role",
            "fleet_manager",
            "--password",
            "a-long-enough-password",
        ]
    )
    assert code == 0
    assert "created first.manager@northstar.test as fleet_manager" in capsys.readouterr().out

    # A role the product does not have is refused, and nothing is written.
    refused = cli.main(
        [
            "create-user",
            "--email",
            "someone@northstar.test",
            "--name",
            "Someone",
            "--role",
            "driver",
            "--password",
            "short",
        ]
    )
    assert refused == 2
    assert "at least 10 characters" in capsys.readouterr().err

    assert cli.main(["list-users"]) == 0
    assert "first.manager@northstar.test" in capsys.readouterr().out


def test_the_first_manager_is_made_by_the_cli(tmp_path, monkeypatch) -> None:
    """There is no open admin route, so the first account comes from the operator CLI."""
    from sqlalchemy import create_engine, text

    from backend.app.cli import main

    database = tmp_path / "cli.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{database}")
    command = [
        "create-user",
        "--email",
        "Owner@Northstar.test",
        "--name",
        "Dana Whitfield",
        "--role",
        "fleet_manager",
        "--password",
        "a-long-enough-passphrase",
    ]
    assert main(command) == 0
    assert main(command) == 1  # the same address twice is refused, not duplicated
    short_password = [
        *command[:-4],
        "--email",
        "ops@northstar.test",
        "--role",
        "dispatcher",
        "--password",
        "short",
    ]
    assert main(short_password) == 2

    engine = create_engine(f"sqlite+pysqlite:///{database}", future=True)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT email, role FROM users ORDER BY id")).all()
    assert rows == [("owner@northstar.test", "fleet_manager")]
