"""Fetching a label from DailyMed by its set id, for the netops "Add a shared label" dialog.

Only the fixed host below is ever contacted, over https, with no redirects (a 3xx is a plain failure, so
DailyMed can never send the API somewhere else), a 10 second budget per request and a byte cap read as
the body streams. The endpoints (DailyMed web services v2, verified 2026-12-13, Architecture.md 3.2.1):

    metadata  GET https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{SETID}/media.json
              -> data.setid, data.title, data.spl_version, data.published_date
    label PDF GET https://dailymed.nlm.nih.gov/dailymed/downloadpdffile.cfm?setId={SETID}

The set id is checked against a lowercase UUID before any request, so nothing a person types reaches a
URL beyond those 36 characters.
"""

import json
import re
import time
from dataclasses import dataclass
from functools import lru_cache

import httpx

HOST = "dailymed.nlm.nih.gov"
METADATA_URL = "https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{set_id}/media.json"
PDF_URL = "https://dailymed.nlm.nih.gov/dailymed/downloadpdffile.cfm"
TIMEOUT_SECONDS = 10.0
METADATA_MAX_BYTES = 1024 * 1024
SET_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
USER_AGENT = "Cradle label import"

BAD_SET_ID = "Enter the label's DailyMed set ID: 32 letters and digits in five groups joined by dashes."
NOT_FOUND = "DailyMed has no label with this set ID. Check it and try again."
UNREACHABLE = "DailyMed could not be reached. Try again in a minute."
MISMATCH = "DailyMed answered with a different label for this set ID, so nothing was added."
TOO_LARGE = "This label's PDF is larger than {mb} MB, so it was not added."


class DailyMedError(Exception):
    """The message is plain and safe to show; status is the HTTP status the API answers with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class LabelInfo:
    set_id: str
    title: str
    version: str


def normalise_set_id(raw: str) -> str:
    set_id = raw.strip().lower()
    if not SET_ID.fullmatch(set_id):
        raise DailyMedError(422, BAD_SET_ID)
    return set_id


class DailyMedClient:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self._client = httpx.Client(
            timeout=httpx.Timeout(TIMEOUT_SECONDS),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        )

    def _get(self, url: str, params: dict[str, str] | None, cap: int, too_large: str) -> bytes:
        request = self._client.build_request("GET", url, params=params)
        if request.url.scheme != "https" or request.url.host != HOST:  # constants, but never trust a refactor
            raise DailyMedError(502, UNREACHABLE)
        deadline = time.monotonic() + TIMEOUT_SECONDS
        try:
            response = self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise DailyMedError(502, UNREACHABLE) from exc
        try:
            if response.status_code == 404:
                raise DailyMedError(404, NOT_FOUND)
            if response.status_code != 200:  # a redirect included: never followed
                raise DailyMedError(502, UNREACHABLE)
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > cap:
                raise DailyMedError(413, too_large)
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > cap:
                    raise DailyMedError(413, too_large)
                if time.monotonic() > deadline:
                    raise DailyMedError(502, UNREACHABLE)
            return bytes(body)
        except httpx.HTTPError as exc:
            raise DailyMedError(502, UNREACHABLE) from exc
        finally:
            response.close()

    def metadata(self, set_id: str) -> LabelInfo:
        raw = self._get(METADATA_URL.format(set_id=set_id), None, METADATA_MAX_BYTES, UNREACHABLE)
        try:
            data = json.loads(raw)["data"]
            found = str(data["setid"]).strip().lower()
            title = " ".join(str(data["title"]).split())
            version = str(data.get("spl_version", "")).strip()
        except (ValueError, KeyError, TypeError) as exc:
            raise DailyMedError(502, UNREACHABLE) from exc
        if found != set_id:  # must describe exactly the label asked for
            raise DailyMedError(502, MISMATCH)
        if not title:
            raise DailyMedError(502, UNREACHABLE)
        return LabelInfo(set_id=set_id, title=title[:300], version=version[:20])

    def label_pdf(self, set_id: str, max_bytes: int) -> bytes:
        message = TOO_LARGE.format(mb=max_bytes // (1024 * 1024))
        return self._get(PDF_URL, {"setId": set_id}, max_bytes, message)


@lru_cache
def get_dailymed() -> DailyMedClient:
    """FastAPI dependency; tests replace it with a client on an httpx mock transport."""
    return DailyMedClient()
