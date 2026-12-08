"""Firma del gateway de CORE (W-11, respuesta de CORE del 04/12). Apagada por default (`GATEWAY_HMAC_ENABLED`).

CORE reenvía `/api/v1/teacher/*` a nuestro `/api/v1/*` y agrega:
  X-Core-Signature  = hex en minúsculas de HMAC-SHA256(secret, "METHOD\\npath\\nsub\\nX-Correlation-Id\\nX-Core-Timestamp")
  X-Core-Timestamp  = epoch en milisegundos
  X-User-Id         = `sub` del JWT, nunca vacío: UUID del usuario o `service:<módulo>` (CORE, 08/12)
`path` es el que recibe el teacher-service, CODIFICADO tal como llega (`/a%20b`, `ñ` = `%C3%B1`) y sin query string
(CORE, 08/12). `request.path` de Flask viene decodificado: se usa el path crudo (`RAW_URI`/`REQUEST_URI`).
El body no se firma. Sin salto de línea final.
`secret` = `TEACHER_GATEWAY_SIGNING_SECRET` de CORE (nuestro `GATEWAY_HMAC_SECRET`), distinto del `clientSecret`.
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import quote, urlsplit

from flask import Flask, Request, request

from app.errors import Unauthorized
from app.time import now_utc

MAX_SKEW_MS = 5 * 60 * 1000
EXEMPT_PREFIXES = ("/api/v1/health", "/docs", "/apidocs")
INVALID_CODE = "GATEWAY_SIGNATURE_INVALID"


def sign(secret: str, method: str, path: str, sub: str, correlation_id: str, timestamp: str) -> str:
    message = "\n".join((method.upper(), path, sub, correlation_id, timestamp))
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def raw_path(req: Request) -> str:
    """Path crudo, sin decodificar y sin query. gunicorn y werkzeug dejan el request-target en RAW_URI/REQUEST_URI."""
    raw = req.environ.get("RAW_URI") or req.environ.get("REQUEST_URI")
    if raw:
        # request-target en forma absoluta (`http://host/x`): quedarse con el path
        return urlsplit(raw).path if "://" in raw else raw.split("?", 1)[0]
    return quote(req.script_root + req.path, safe="/!$&'()*+,;=:@-._~")


def verify(req: Request, secret: str) -> bool:
    signature = req.headers.get("X-Core-Signature", "").strip().lower()
    timestamp = req.headers.get("X-Core-Timestamp", "").strip()
    # isascii + isdecimal: "²" o una firma no ASCII serían 500 (int() / compare_digest) en vez de 401.
    if not (secret and signature.isascii() and timestamp.isascii() and timestamp.isdecimal()):
        return False
    now_ms = int(now_utc().timestamp() * 1000)
    if abs(now_ms - int(timestamp)) > MAX_SKEW_MS:
        return False
    expected = sign(
        secret,
        req.method,
        raw_path(req),
        req.headers.get("X-User-Id", ""),
        req.headers.get("X-Correlation-Id", ""),
        timestamp,
    )
    return hmac.compare_digest(signature.encode(), expected.encode())


def _exempt(path: str) -> bool:
    """Match exacto o por segmento: una ruta futura como `/api/v1/healthy` no hereda la excepción."""
    return any(path == p or path.startswith(p + "/") for p in EXEMPT_PREFIXES)


def register_gateway_hmac(app: Flask) -> None:
    cfg = app.extensions["settings"]
    if not cfg.gateway_hmac_enabled:
        return

    @app.before_request
    def _check():
        # OPTIONS: el preflight CORS no lo firma nadie (y no llega a ninguna ruta de negocio).
        if request.method == "OPTIONS" or _exempt(request.path):
            return None
        if not verify(request, cfg.gateway_hmac_secret):
            raise Unauthorized("El pedido no viene firmado por el gateway de CORE.", code=INVALID_CODE)
        return None
