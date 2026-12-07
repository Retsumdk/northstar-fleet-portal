"""Content-addressed blob storage for pre-trip photos, POD photos and signatures.

A blob is named by the SHA-256 of its bytes, so the hash recorded on an audit row *is* the
proof that the stored file is the one that was signed for (DESIGN §0.12). Two adapters:

- `LocalBlobStore` writes under a directory (development, the demo, and the test suite).
- `S3BlobStore` writes to an S3 bucket with SigV4 over `httpx`, so production needs no extra
  dependency and no AWS SDK. Both are selected by `BLOB_STORE` in the environment.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx


class BlobError(Exception):
    """A store that could not keep or return the bytes it was given."""


@dataclass(frozen=True)
class BlobRef:
    sha256: str
    size: int
    mime: str


class BlobStore(Protocol):
    def put(self, data: bytes, mime: str) -> BlobRef: ...

    def get(self, sha256: str) -> tuple[bytes, str]: ...

    def exists(self, sha256: str) -> bool: ...


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _content_type_sidecar(root: Path, sha256: str) -> Path:
    return root / sha256[:2] / f"{sha256}.mime"


class LocalBlobStore:
    """Bytes on disk, two levels of fan-out, content addressed. Mime kept beside the bytes."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, sha256: str) -> Path:
        return self.root / sha256[:2] / sha256

    def put(self, data: bytes, mime: str) -> BlobRef:
        sha = digest(data)
        path = self._path(sha)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
            _content_type_sidecar(self.root, sha).write_text(mime or "application/octet-stream")
        return BlobRef(sha256=sha, size=len(data), mime=mime)

    def get(self, sha256: str) -> tuple[bytes, str]:
        path = self._path(sha256)
        if not path.exists():
            raise BlobError(f"no blob {sha256}")
        mime_path = _content_type_sidecar(self.root, sha256)
        mime = mime_path.read_text().strip() if mime_path.exists() else "application/octet-stream"
        return path.read_bytes(), mime

    def exists(self, sha256: str) -> bool:
        return self._path(sha256).exists()


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, date: str, region: str, service: str) -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


class S3BlobStore:
    """S3 over plain HTTP with SigV4. One bucket, one prefix, content-addressed keys."""

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        access_key: str,
        secret_key: str,
        prefix: str = "northstar",
        endpoint: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.bucket = bucket
        self.region = region
        self.access_key = access_key
        self.secret_key = secret_key
        self.prefix = prefix.strip("/")
        self.endpoint = (endpoint or f"https://{bucket}.s3.{region}.amazonaws.com").rstrip("/")
        self._client = client or httpx.Client(timeout=20.0)

    def _key(self, sha256: str) -> str:
        return f"{self.prefix}/{sha256[:2]}/{sha256}" if self.prefix else f"{sha256[:2]}/{sha256}"

    def _url(self, sha256: str) -> str:
        return f"{self.endpoint}/{quote(self._key(sha256))}"

    def _signed_headers(
        self, method: str, url: str, payload_hash: str, mime: str
    ) -> dict[str, str]:
        now = datetime.now(UTC)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        parsed = httpx.URL(url)
        host = parsed.host
        canonical_uri = parsed.path or "/"
        headers = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if method == "PUT":
            headers["content-type"] = mime or "application/octet-stream"
        signed_names = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_request = "\n".join(
            [method, canonical_uri, "", canonical_headers, signed_names, payload_hash]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signature = hmac.new(
            _signing_key(self.secret_key, date_stamp, self.region, "s3"),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed_names}, Signature={signature}"
        )
        return headers

    def put(self, data: bytes, mime: str) -> BlobRef:
        sha = digest(data)
        url = self._url(sha)
        headers = self._signed_headers("PUT", url, sha, mime)
        response = self._client.put(url, content=data, headers=headers)
        if response.status_code >= 300:
            raise BlobError(f"S3 PUT {response.status_code}: {response.text[:200]}")
        return BlobRef(sha256=sha, size=len(data), mime=mime)

    def get(self, sha256: str) -> tuple[bytes, str]:
        url = self._url(sha256)
        headers = self._signed_headers("GET", url, hashlib.sha256(b"").hexdigest(), "")
        response = self._client.get(url, headers=headers)
        if response.status_code == 404:
            raise BlobError(f"no blob {sha256}")
        if response.status_code >= 300:
            raise BlobError(f"S3 GET {response.status_code}: {response.text[:200]}")
        mime = response.headers.get("content-type", "application/octet-stream")
        return response.content, mime

    def exists(self, sha256: str) -> bool:
        try:
            self.get(sha256)
        except BlobError:
            return False
        return True


def build_blob_store(settings: object) -> BlobStore:
    """Pick the adapter the environment asks for; local disk when it asks for nothing."""
    kind = str(getattr(settings, "blob_store", "local")).strip().lower()
    if kind == "s3":
        bucket = getattr(settings, "blob_bucket", None)
        access = getattr(settings, "aws_access_key_id", None)
        secret = getattr(settings, "aws_secret_access_key", None)
        if not (bucket and access and secret):
            raise BlobError(
                "BLOB_STORE=s3 needs BLOB_BUCKET, AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY"
            )
        return S3BlobStore(
            bucket=str(bucket),
            region=str(getattr(settings, "aws_region", "us-east-1")),
            access_key=str(access),
            secret_key=str(secret),
            prefix=str(getattr(settings, "blob_prefix", "northstar")),
            endpoint=getattr(settings, "s3_endpoint", None),
        )
    if kind != "local":
        raise BlobError(f"unknown BLOB_STORE {kind!r} (expected local or s3)")
    return LocalBlobStore(str(getattr(settings, "blob_dir", "./blobs")))
