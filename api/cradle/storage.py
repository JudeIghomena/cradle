"""Original uploaded files, kept in a private Cloudflare R2 bucket under random keys.

The routes depend on the small ObjectStore interface; R2 sits behind it in staging and production and
tests swap in MemoryStore. Keys are generated here, never taken from the request, so a file name can
never choose or guess where a file lives.
"""

import secrets
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

import boto3
from botocore.config import Config
from fastapi import HTTPException

from cradle.core.config import get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


def new_key() -> str:
    """256 random bits: unguessable, and nothing from the user's file name."""
    return f"documents/{secrets.token_urlsafe(32)}"


class R2Store:
    def __init__(self, client: "S3Client", bucket: str):
        self._client = client
        self._bucket = bucket

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key)


class MemoryStore:
    """For tests and local runs without a bucket."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    def get(self, key: str) -> bytes:
        return self.objects[key][0]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)


@lru_cache
def _r2() -> R2Store | None:
    s = get_settings()
    if not (s.r2_account_id and s.r2_access_key_id and s.r2_secret_access_key and s.r2_bucket):
        return None
    client = boto3.client(
        "s3",
        endpoint_url=f"https://{s.r2_account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=s.r2_access_key_id.get_secret_value(),
        aws_secret_access_key=s.r2_secret_access_key.get_secret_value(),
        region_name="auto",
        config=Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5, read_timeout=30),
    )
    return R2Store(client, s.r2_bucket)


def optional_store() -> ObjectStore | None:
    """For work that must not fail without a bucket (profile photos at sign in)."""
    return _r2()


def get_store() -> ObjectStore:
    store = _r2()
    if store is None:
        raise HTTPException(503, "File storage is not set up yet. Try again later.")
    return store
