"""Copy-safe diagnostics shared by HTTP clients and the TUI."""
from __future__ import annotations

import http.client
import re
import socket
import ssl
import urllib.error
import urllib.parse
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Diagnostic:
    stage: str
    host: str
    category: str
    status: Optional[int] = None

    def __str__(self) -> str:
        status = f" | HTTP {self.status}" if self.status is not None else ""
        return f"{self.stage} | {self.host} | {self.category}{status}"


def hostname(url: str) -> str:
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return "unknown host"
    # Reject malformed host tokens rather than rendering them in a terminal.
    if host and re.fullmatch(r"[a-z0-9.-]{1,253}", host):
        return host
    return "unknown host"


def classify(stage: str, host: str, error: Exception) -> Diagnostic:
    """Use exception types only; messages may contain URLs or credentials."""
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, urllib.error.HTTPError):
            return Diagnostic(stage, host, "rate-limited" if current.code == 429 else "http", current.code)
        if isinstance(current, (TimeoutError, socket.timeout)):
            return Diagnostic(stage, host, "timeout")
        if isinstance(current, ssl.SSLError):
            return Diagnostic(stage, host, "tls")
        if isinstance(current, socket.gaierror):
            return Diagnostic(stage, host, "dns")
        for cause in (current.__cause__, current.__context__, getattr(current, "reason", None)):
            if isinstance(cause, Exception):
                pending.append(cause)
    return Diagnostic(stage, host, "connection")


TRANSPORT_ERRORS = (OSError, http.client.HTTPException)
