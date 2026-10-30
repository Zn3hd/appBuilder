"""Local API host and browser-origin checks; originless CLI clients are allowed."""
import os
from urllib.parse import urlsplit

from starlette.responses import JSONResponse


def _origin(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Invalid origin")
    return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


class LocalRequestSecurity:
    def __init__(self, app):
        self.app = app
        self.hosts = {host.strip().lower() for host in os.environ.get(
            "AI_WORKBENCH_ALLOWED_HOSTS", "localhost,127.0.0.1,::1"
        ).split(",") if host.strip()}
        if not self.hosts or "*" in self.hosts:
            raise ValueError("AI_WORKBENCH_ALLOWED_HOSTS must contain explicit hostnames.")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {}
        for key, value in scope["headers"]:
            headers.setdefault(key.lower(), []).append(value.decode("latin-1"))
        try:
            hosts = headers.get(b"host", [])
            if len(hosts) != 1:
                raise ValueError("Invalid host")
            own_origin = _origin(f"{scope['scheme']}://{hosts[0]}")
            if own_origin[1] not in self.hosts:
                raise ValueError("Untrusted host")
        except ValueError:
            return await JSONResponse({"detail": "Untrusted Host header."}, status_code=400)(scope, receive, send)
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origins = headers.get(b"origin", [])
            try:
                if (len(origins) > 1 or (origins and _origin(origins[0]) != own_origin)
                        or any(value.lower() == "cross-site" for value in headers.get(b"sec-fetch-site", []))):
                    raise ValueError("Cross-origin mutation")
            except ValueError:
                return await JSONResponse({"detail": "Cross-origin state changes are not allowed."}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)
