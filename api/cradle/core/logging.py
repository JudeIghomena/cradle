"""Structured JSON logs. Never log tokens, cookies, keys, emails or document text; log user ids.

Every line written while a request is handled carries its request_id (and path): the edge middleware binds
them in structlog's context variables when the request starts and clears them when it ends (main.py).
Background tasks a request starts are wrapped with in_request_context, so their lines carry the request id
of the request that started them, whichever thread runs them.
"""

import logging
from collections.abc import Callable

import structlog


def configure_logging() -> None:
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


log = structlog.get_logger("cradle")


def in_request_context[**P, R](task: Callable[P, R]) -> Callable[P, R]:
    """The task, run with the log context (request_id, path) bound when it was scheduled."""
    bound = structlog.contextvars.get_contextvars()

    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        tokens = structlog.contextvars.bind_contextvars(**bound)
        try:
            return task(*args, **kwargs)
        finally:
            structlog.contextvars.reset_contextvars(**tokens)

    return run
