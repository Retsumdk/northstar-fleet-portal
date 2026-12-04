"""Vehicle master import: clean rows in, mismatched summary reported, nothing trusted blindly."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.imports.vehicles import parse_vehicle_csv

from .conftest import FIXTURES, import_master, login


def test_the_sample_master_imports_eight_rows(client: TestClient, app) -> None:
    response = import_master(client, login(client, "manager"))
    assert response.status_code == 200
    report = response.json()
    assert (report["added"], report["updated"], report["unchanged"]) == (8, 0, 0)
    assert report["rejected"] == []
    with app.state.session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM vehicles")).scalar_one() == 8
        row = session.execute(
            text(
                "SELECT corridor, target_temp_f, assigned_driver_name, driver_phone "
                "FROM vehicles WHERE vehicle_id = 'VAN-087'"
            )
        ).one()
    assert row.corridor == "MD-Baltimore"
    assert row.target_temp_f == 35.0
    assert row.assigned_driver_name == "J. Carter"
    assert row.driver_phone == "+1-555-014-8821"


def test_the_corridor_summary_mismatch_is_reported(client: TestClient) -> None:
    warnings = " | ".join(import_master(client, login(client, "manager")).json()["warnings"])
    assert "declares 35 active vans but the master has 8 rows" in warnings
    assert (
        "VA-Fairfax" in warnings and "no master row in that corridor reads above 38.0" in warnings
    )
    assert "MD-Bethesda is absent from the corridor summary" in warnings


def test_without_a_summary_the_import_says_so(client: TestClient) -> None:
    report = import_master(client, login(client, "manager"), summary=False).json()
    warnings = " | ".join(report["warnings"])
    assert "no corridor summary was supplied" in warnings


def test_a_dry_run_writes_nothing(client: TestClient, app) -> None:
    files = {
        "file": ("master.csv", (FIXTURES / "vehicle_master_sample.csv").read_bytes(), "text/csv")
    }
    response = client.post(
        "/api/v1/admin/vehicles/import?dry_run=true",
        files=files,
        headers=login(client, "manager"),
    )
    assert response.status_code == 200
    assert response.json()["added"] == 8
    assert response.json()["dry_run"] is True
    with app.state.session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM vehicles")).scalar_one() == 0


def test_a_second_import_is_unchanged_and_audited(client: TestClient, app) -> None:
    import_master(client, login(client, "manager"))
    second = import_master(client, login(client, "manager"))
    assert (second.json()["added"], second.json()["unchanged"]) == (0, 8)
    with app.state.session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM audit_log")).scalar_one() == 2


def test_a_bad_row_is_rejected_with_its_line_number(client: TestClient, app) -> None:
    body = (FIXTURES / "vehicle_master_sample.csv").read_text()
    body += "VAN-999,SHORTVIN,,Nobody,,MD-Baltimore,not-a-number,40,,\n"
    response = client.post(
        "/api/v1/admin/vehicles/import",
        files={"file": ("master.csv", body.encode(), "text/csv")},
        headers=login(client, "manager"),
    )
    assert response.status_code == 200
    report = response.json()
    assert report["added"] == 8
    assert report["rejected"][0]["row"] == 10
    assert "Target Temp" in report["rejected"][0]["reason"]
    assert "Samsara Device ID is empty" in report["rejected"][0]["reason"]


def test_a_missing_required_column_is_named() -> None:
    parsed = parse_vehicle_csv("Vehicle ID,VIN\nVAN-087,1FTBW2CM5MKA10487\n")
    assert parsed.rows == []
    assert "missing required column(s)" in parsed.warnings[0]


def test_live_formula_columns_are_ignored_with_a_warning() -> None:
    parsed = parse_vehicle_csv((FIXTURES / "vehicle_master_sample.csv").read_text())
    assert any("live columns" in warning for warning in parsed.warnings)
    assert parsed.rows[0].observed_temp_f == 41.0  # read for the corridor check only


def test_the_import_needs_a_fleet_manager_login(
    client: TestClient, manager, dispatcher, driver
) -> None:
    files = {
        "file": ("master.csv", (FIXTURES / "vehicle_master_sample.csv").read_bytes(), "text/csv")
    }
    anonymous = client.post("/api/v1/admin/vehicles/import", files=files)
    assert anonymous.status_code == 401
    refused = client.post("/api/v1/admin/vehicles/import", files=files, headers=dispatcher)
    assert refused.status_code == 403
    refused_driver = client.post("/api/v1/admin/vehicles/import", files=files, headers=driver)
    assert refused_driver.status_code == 403
    allowed = client.post("/api/v1/admin/vehicles/import", files=files, headers=manager)
    assert allowed.status_code == 200
    assert allowed.json()["added"] == 8
