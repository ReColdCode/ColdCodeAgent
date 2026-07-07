from __future__ import annotations

import logging
import sys
import time
from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import Response


QUIET_ACCESS_PATH_SUFFIXES = (
    "/runs",
    "/events",
    "/events/stream",
)

QUIET_ACCESS_METHODS = {"GET", "OPTIONS", "HEAD"}


def is_quiet_access_request(method: str, path: str, status_code: int | None = None) -> bool:
    if method not in QUIET_ACCESS_METHODS:
        return False
    if status_code is not None and status_code >= 400:
        return False
    return (
        path.endswith(QUIET_ACCESS_PATH_SUFFIXES)
        or ("/api/chat/runs/" in path and "/events" in path)
        or ("/api/chat/sessions/" in path and path.endswith("/runs"))
    )


class UvicornAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        if '"' in rendered:
            parts = rendered.split('"')
            if len(parts) >= 2:
                request_line = parts[1]
                request_parts = request_line.split()
                if len(request_parts) >= 2:
                    method = request_parts[0]
                    path = request_parts[1].split("?", 1)[0]
                    status_code = None
                    tail = rendered.split('"', 2)[-1].strip().split()
                    if tail:
                        try:
                            status_code = int(tail[0])
                        except (TypeError, ValueError):
                            status_code = None
                    if is_quiet_access_request(method, path, status_code):
                        return False

        if not (
            isinstance(record.args, tuple)
            and len(record.args) >= 5
            and isinstance(record.args[2], str)
            and isinstance(record.args[3], str)
        ):
            return True

        method = record.args[2]
        path = record.args[3].split("?", 1)[0]
        try:
            status_code = int(record.args[4])
        except (TypeError, ValueError):
            status_code = None
        return not is_quiet_access_request(method, path, status_code)


def configure_logging() -> None:
    formatter = logging.Formatter(
        fmt=(
            "%(asctime)s.%(msecs)03d | %(levelname)-7s | "
            "%(name)s:%(funcName)s:%(lineno)d - %(message)s"
        ),
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)

    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.addFilter(UvicornAccessFilter())
    uvicorn_access.disabled = True


async def access_log_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000
    path = request.url.path
    if is_quiet_access_request(request.method, path, response.status_code):
        return response

    logging.getLogger("app.access").info(
        "HTTP %s %s -> %s %.2fms client=%s",
        request.method,
        path,
        response.status_code,
        duration_ms,
        request.client.host if request.client else "-",
    )
    return response
