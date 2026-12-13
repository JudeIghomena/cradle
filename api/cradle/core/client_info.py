"""Where a request came from, for the audit log: the city Cloudflare saw and short browser and OS names.

The Worker sends the city as X-Cradle-City (percent encoded, any client value removed first); it is read
only after the edge guard has checked the Worker's shared secret. The User-Agent is reduced to a short
name such as "Chrome" and "macOS" here and never stored whole.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import unquote

from fastapi import Request

CITY_HEADER = "x-cradle-city"
CITY_CHARS = 80


@dataclass(frozen=True)
class ClientInfo:
    city: str | None = None
    browser: str | None = None
    os: str | None = None


NOWHERE = ClientInfo()
_current: ContextVar[ClientInfo] = ContextVar("client_info", default=NOWHERE)

# Order matters: Edge and Opera say Chrome too, Chrome says Safari, iOS says Mac OS X, Android says Linux.
_BROWSERS = (
    ("edg/", "Edge"),
    ("edga/", "Edge"),
    ("edgios/", "Edge"),
    ("opr/", "Opera"),
    ("samsungbrowser/", "Samsung Internet"),
    ("firefox/", "Firefox"),
    ("fxios/", "Firefox"),
    ("crios/", "Chrome"),
    ("chrome/", "Chrome"),
    ("chromium/", "Chrome"),
    ("safari/", "Safari"),
)
_SYSTEMS = (
    ("iphone", "iOS"),
    ("ipad", "iPadOS"),
    ("android", "Android"),
    ("windows", "Windows"),
    ("cros", "ChromeOS"),
    ("mac os x", "macOS"),
    ("macintosh", "macOS"),
    ("linux", "Linux"),
)


def browser_of(user_agent: str) -> str | None:
    ua = user_agent.lower()
    return next((name for marker, name in _BROWSERS if marker in ua), None)


def os_of(user_agent: str) -> str | None:
    ua = user_agent.lower()
    return next((name for marker, name in _SYSTEMS if marker in ua), None)


def city_of(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        city = unquote(raw, errors="strict")
    except UnicodeDecodeError:
        return None
    city = "".join(ch for ch in city if ch.isprintable()).strip()[:CITY_CHARS].strip()
    return city or None


def from_request(request: Request) -> ClientInfo:
    """Call only after came_through_worker: before that the city header is anyone's."""
    user_agent = request.headers.get("user-agent", "")[:512]
    return ClientInfo(
        city=city_of(request.headers.get(CITY_HEADER)),
        browser=browser_of(user_agent),
        os=os_of(user_agent),
    )


def set_current(info: ClientInfo) -> None:
    _current.set(info)


def current() -> ClientInfo:
    return _current.get()
