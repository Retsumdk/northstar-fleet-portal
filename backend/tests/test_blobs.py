"""The blob store: bytes come back, hashes name them, and a misconfigured store says so.

DESIGN §0.12 puts photos and signatures behind one small interface with two adapters. The
local adapter is what the demo and the suite use; the S3 adapter is production and is proved
here against an `httpx` mock transport, so no credential and no network are needed to show
the request it would send.
"""

from __future__ import annotations

import hashlib

import httpx
import pytest

from backend.app.config import Settings
from backend.app.storage.blobs import (
    BlobError,
    LocalBlobStore,
    S3BlobStore,
    build_blob_store,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_local_store_names_bytes_by_their_hash(tmp_path) -> None:
    store = LocalBlobStore(tmp_path / "blobs")
    ref = store.put(PNG, "image/png")
    assert ref.sha256 == hashlib.sha256(PNG).hexdigest()
    assert ref.size == len(PNG)
    assert store.exists(ref.sha256) is True
    data, mime = store.get(ref.sha256)
    assert data == PNG and mime == "image/png"


def test_local_store_is_content_addressed_not_call_addressed(tmp_path) -> None:
    store = LocalBlobStore(tmp_path / "blobs")
    first = store.put(PNG, "image/png")
    second = store.put(PNG, "image/png")
    assert first.sha256 == second.sha256
    files = [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()]
    assert len([path for path in files if not path.name.endswith(".mime")]) == 1


def test_local_store_refuses_to_invent_a_missing_blob(tmp_path) -> None:
    store = LocalBlobStore(tmp_path / "blobs")
    assert store.exists("0" * 64) is False
    with pytest.raises(BlobError):
        store.get("0" * 64)


def test_build_blob_store_defaults_to_local_disk(tmp_path) -> None:
    store = build_blob_store(Settings(blob_dir=str(tmp_path / "blobs")))
    assert isinstance(store, LocalBlobStore)


def test_build_blob_store_refuses_s3_without_credentials() -> None:
    with pytest.raises(BlobError) as caught:
        build_blob_store(Settings(blob_store="s3", blob_bucket="northstar-test"))
    assert "AWS_ACCESS_KEY_ID" in str(caught.value)


def test_build_blob_store_refuses_an_unknown_adapter() -> None:
    with pytest.raises(BlobError) as caught:
        build_blob_store(Settings(blob_store="ftp"))
    assert "unknown BLOB_STORE" in str(caught.value)


def _s3(handler) -> S3BlobStore:
    return S3BlobStore(
        bucket="northstar-test",
        region="us-east-1",
        access_key="AKIAEXAMPLE",
        secret_key="secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_s3_adapter_puts_and_gets_the_same_bytes() -> None:
    kept: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=")
        assert request.headers["x-amz-content-sha256"] == hashlib.sha256(
            request.content or b""
        ).hexdigest()
        key = request.url.path
        if request.method == "PUT":
            kept[key] = request.content
            return httpx.Response(200)
        if key in kept:
            return httpx.Response(200, content=kept[key], headers={"content-type": "image/png"})
        return httpx.Response(404)

    store = _s3(handler)
    ref = store.put(PNG, "image/png")
    assert ref.sha256 == hashlib.sha256(PNG).hexdigest()
    assert store.exists(ref.sha256) is True
    data, mime = store.get(ref.sha256)
    assert data == PNG and mime == "image/png"


def test_s3_adapter_reports_missing_and_failing_fetches() -> None:
    store = _s3(lambda request: httpx.Response(404 if request.method == "GET" else 200))
    assert store.exists("1" * 64) is False
    with pytest.raises(BlobError) as missing:
        store.get("1" * 64)
    assert "no blob" in str(missing.value)


def test_s3_adapter_refuses_a_failed_put() -> None:
    store = _s3(lambda request: httpx.Response(403, text="AccessDenied"))
    with pytest.raises(BlobError) as caught:
        store.put(PNG, "image/png")
    assert "S3 PUT 403" in str(caught.value)
