"""SMS: the recording gateway for tests and demos, Twilio's real request shape for production."""

from __future__ import annotations

import httpx
import pytest

from backend.app.alerts.sms import (
    RecordingGateway,
    SmsResult,
    TwilioGateway,
    alert_body,
    build_gateway,
    normalise_numbers,
)
from backend.app.config import Settings


def test_the_recording_gateway_keeps_what_it_would_have_sent() -> None:
    gateway = RecordingGateway()
    assert gateway.send("+15550100", "hello") == SmsResult(ok=True, provider_id="rec_1")
    assert gateway.bodies == ["hello"]
    assert gateway.messages[0].to == "+15550100"


def test_the_recording_gateway_can_be_told_to_fail() -> None:
    gateway = RecordingGateway(fail_with="carrier rejected the message")
    result = gateway.send("+15550100", "hello")
    assert result.ok is False
    assert result.error == "carrier rejected the message"
    assert gateway.messages[0].ok is False


def test_twilio_receives_the_documented_form_post() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"sid": "SM123", "status": "queued"})

    gateway = TwilioGateway(
        account_sid="AC123",
        auth_token="token",
        from_number="+15550001",
        transport=httpx.MockTransport(handler),
    )
    result = gateway.send("+15550002", "Northstar cold-chain ALERT")

    assert result.ok is True and result.provider_id == "SM123"
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.twilio.com/2010-04-01/Accounts/AC123/Messages.json"
    assert request.headers["authorization"].startswith("Basic ")
    body = request.content.decode()
    assert "From=%2B15550001" in body
    assert "To=%2B15550002" in body
    assert "Body=Northstar+cold-chain+ALERT" in body


def test_twilio_reports_an_api_error_instead_of_raising() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "The 'To' number is not valid"})

    gateway = TwilioGateway(
        account_sid="AC123",
        auth_token="token",
        from_number="+15550001",
        transport=httpx.MockTransport(handler),
    )
    result = gateway.send("bad-number", "hi")
    assert result.ok is False
    assert result.error is not None and "not valid" in result.error


def test_twilio_without_credentials_fails_closed() -> None:
    result = TwilioGateway(account_sid="", auth_token="", from_number="").send("+1", "hi")
    assert result.ok is False
    assert result.error == "twilio credentials are not configured"


def test_the_gateway_is_recording_by_default_and_honest_when_twilio_is_incomplete() -> None:
    assert isinstance(build_gateway(Settings()), RecordingGateway)
    half = build_gateway(Settings(sms_provider="twilio", twilio_account_sid="AC1"))
    # A half-configured Twilio must not fall back to the recorder: that would look healthy
    # while nobody is texted. It refuses the send, and the refusal is written to the record.
    assert isinstance(half, TwilioGateway)
    assert half.send("+15550001", "x").ok is False
    full = Settings(
        sms_provider="twilio",
        twilio_account_sid="AC1",
        twilio_auth_token="t",
        twilio_from_number="+15550001",
    )
    assert isinstance(build_gateway(full), TwilioGateway)


def test_recipients_are_trimmed_and_deduplicated() -> None:
    messy: list[str] = [" +15550001 ", "", "+15550001", "+15550002"]
    assert normalise_numbers(messy) == ["+15550001", "+15550002"]


def test_the_message_fits_one_sms_and_names_the_van() -> None:
    body = alert_body("VAN-087", 41.0, 12.0)
    assert "VAN-087" in body
    assert "41.0F" in body
    assert "12 min" in body
    assert len(body) <= 320
    with pytest.raises(TypeError):
        alert_body("VAN-087", None, 12.0)  # type: ignore[arg-type]
