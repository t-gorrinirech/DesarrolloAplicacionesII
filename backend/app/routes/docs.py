"""Swagger de la API en `/docs` (como CORE y los demás módulos).

  GET /docs               Swagger UI
  GET /docs/openapi.json  Contrato OpenAPI

Detrás del gateway/nginx del front la API se ve en `/api/v1/teacher/*` (no en `/api/v1/*`): `DOCS_API_BASE` es ese prefijo,
así "Try it out" llama a la URL correcta en cada despliegue. Se mantiene también `/apidocs` (SpecTree).
"""

from __future__ import annotations

import copy
from typing import Any

from flask import Blueprint, Response, current_app, jsonify

from app.extensions import spec

bp = Blueprint("docs", __name__)

INTERNAL_PREFIX = "/api/v1"
SWAGGER_UI_VERSION = "5.17.14"

DESCRIPTION = """\
**Portal Docente (UADEnet) — teacher-service.** Asistencia, exámenes, calificaciones, actas, calendario y compras del docente.

### Cómo probar
1. Obtené un access token en **CORE**: `POST /api/v1/auth/login` (`{"email", "password"}`) → `accessToken`.
2. Botón **Authorize** → pegá el token (sin la palabra `Bearer`).
3. Los endpoints de `/students/*` y `/results` también aceptan un **token de servicio** de CORE (módulos Portal del Alumno, Analítica, Gestión Académica).

### Convenciones
- Errores: `application/problem+json` con `code` estable, `detail` en español y `correlationId`.
- Estados: `400` validación · `401` token ausente/inválido/vencido (o firma del gateway inválida, `GATEWAY_SIGNATURE_INVALID`) · `403` sin permiso o curso ajeno · `404` no existe · `409` conflicto
  (acta duplicada, examen duplicado, curso bloqueado) · `429` demasiados intentos · `502/504` un módulo vecino (GA, Backoffice, Tienda, CORE) falló · `503 UPSTREAM_RATE_LIMITED` un vecino
  agotó su cupo (header `Retry-After`).
- Notas: número JSON con hasta 2 decimales. Dinero: string decimal (`"1500.00"`) + `currency`. Fechas ISO 8601.
- Las compras se abonan **únicamente con saldo institucional** (`paymentMethod = INSTITUTIONAL_BALANCE`).
"""


def public_spec(raw: dict[str, Any], api_base: str) -> dict[str, Any]:
    """Contrato publicado: rutas relativas a `api_base`, esquema Bearer y descripción en español."""
    out = copy.deepcopy(raw)
    out["paths"] = {
        (p.removeprefix(INTERNAL_PREFIX) or "/"): v
        for p, v in out.get("paths", {}).items()
        if p.startswith(INTERNAL_PREFIX)
    }
    out["servers"] = [{"url": api_base}]
    info = out.setdefault("info", {})
    info["title"] = "UADEnet — Portal Docente (teacher-service)"
    info["description"] = DESCRIPTION
    schemes = out.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes["bearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
        "description": "Access token RS256 emitido por CORE (usuario docente o token de servicio).",
    }
    out["security"] = [{"bearerAuth": []}]
    for path, item in out["paths"].items():
        if path in ("/health", "/health/live", "/health/ready"):
            for op in item.values():
                if isinstance(op, dict):
                    op["security"] = []  # públicos
    return out


@bp.get("/docs/openapi.json")
def openapi_json():
    cfg = current_app.extensions["settings"]
    return jsonify(public_spec(spec.spec, cfg.docs_api_base))


_HTML = """<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>UADEnet — Portal Docente · API</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@__V__/swagger-ui.css">
  <style>body{margin:0}</style>
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@__V__/swagger-ui-bundle.js"></script>
  <script>
    window.onload = function () {
      window.ui = SwaggerUIBundle({
        url: '/docs/openapi.json',
        dom_id: '#swagger-ui',
        deepLinking: true,
        persistAuthorization: true,
        tryItOutEnabled: true
      });
    };
  </script>
</body>
</html>
""".replace("__V__", SWAGGER_UI_VERSION)


@bp.get("/docs")
def swagger_ui():
    return Response(_HTML, mimetype="text/html")
