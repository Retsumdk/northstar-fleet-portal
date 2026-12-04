"""SMS behind one interface so the rule can be proved without a phone bill.

`RecordingGateway` is the default: it keeps every message in memory and is what the demo
and the tests use. `TwilioGateway` is the production one — the request shape is asserted
against a mocked httpx transport in `tests/test_sms.py`, because no Twilio credentials
exist yet (DESIGN §0.10); the client supplies them at go-live.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import httpx

from ..config import Settings

TWILIO_MESSAGES_URL = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"


@dataclass(frozen=True)


class SmsResult:
    ok: bool
    provider_id: str | None = None
    error: str | None = None


class SmsGateway(Protocol):
    def send(self, to: str, body: str) -> SmsResult: ...


@dataclass(frozen=True)


class SentMessage:
    to: str
    body: str
    ok: bool
    provider_id: str | None = None
    error: str | None = None


@dataclass


class RecordingGateway:
    """Offline gateway: records what would have been sent, and can be told to fail."""

    messages: list[SentMessage] = field(default_factory=list)
    fail_with: str | None = None

    def send(self, to: str, body: str) -> SmsResult:
        if self.fail_with is not None:
            self.messages.append(SentMessage(to=to, body=body, ok=False, error=self.fail_with))
            return SmsResult(ok=False, error=self.fail_with)
        provider_id = f"rec_{len(self.messages) + 1}"
        self.messages.append(SentMessage(to=to, body=body, ok=True, provider_id=provider_id))
        return SmsResult(ok=True, provider_id=provider_id)

    @property
    def bodies(self) -> list[str]:
        return [message.body for message in self.messages]


@dataclass


class TwilioGateway:
    """Twilio's documented REST form, one POST per message, HTTP Basic with the SID/token."""

    account_sid: str
    auth_token: str
    from_number: str
    timeout_seconds: float = 10.0
    transport: httpx.BaseTransport | None = None

    def send(self, to: str, body: str) -> SmsResult:
        if not self.account_sid or not self.auth_token or not self.from_number:
            return SmsResult(ok=False, error="twilio credentials are not configured")
        url = TWILIO_MESSAGES_URL.format(sid=self.account_sid)
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self.transport) as client:
                response = client.post(
                    url,
                    data={"From": self.from_number, "To": to, "Body": body},
                    auth=(self.account_sid, self.auth_token),
                )
        except httpx.HTTPError as exc:  # a network problem is a failed send, not a crash
            return SmsResult(ok=False, error=f"twilio request failed: {exc}")
        if response.status_code in (200, 201):
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            return SmsResult(ok=True, provider_id=str(payload.get("sid") or ""))
        detail = response.text[:200]
        try:
            parsed = response.json()
            if isinstance(parsed, dict) and parsed.get("message"):
                detail = str(parsed["message"])
        except ValueError:
            pass
        return SmsResult(ok=False, error=f"twilio {response.status_code}: {detail}")


def build_gateway(settings: Settings) -> SmsGateway:
    """Recording unless Twilio is configured *and* every one of its three values is set.

    A half-configured Twilio does not quietly fall back to the recorder: the alert is then
    recorded as `sms_failed` with the reason, which is visible, instead of pretending a
    message went out because the default gateway would have written one to memory.
    """
    if settings.sms_provider != "twilio":
        return RecordingGateway()
    return TwilioGateway(
        account_sid=settings.twilio_account_sid or "",
        auth_token=settings.twilio_auth_token or "",
        from_number=settings.twilio_from_number or "",
    )


def normalise_numbers(values: list[str] | tuple[str, ...] | None) -> list[str]:
    """Trim, drop blanks, drop duplicates, keep order — one number per recipient."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values or []:
        number = str(value).strip()
        if not number or number in seen:
            continue
        seen.add(number)
        out.append(number)
    return out


def alert_body(vehicle_id: str, temp_f: float, minutes: float, threshold_f: float = 38.0) -> str:
    """Short enough to arrive whole, specific enough to act on without opening the portal."""
    return (
        f"Northstar cold-chain ALERT: {vehicle_id} at {temp_f:.1f}F for {minutes:.0f} min "
        f"(limit {threshold_f:.1f}F). Acknowledge in the Fleet Portal now."
    )[:320]
