from __future__ import annotations

import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from app.errors import StudentDirectoryUnavailable, UpstreamError

from .base import StudentDirectoryClient, StudentProfile
from .http import HttpClient

log = logging.getLogger("app.integrations.student_directory_live")


class StudentDirectoryLive(StudentDirectoryClient):
    """Backoffice user directory (module 8): GET {BACKOFFICE}{prefix}/users/{userId}, service token.

    Prefijo /internal/v1: es la única ruta de Backoffice que acepta un token de servicio de CORE
    (teacher-service tiene backoffice:people:read). En /api/v1/** Backoffice responde 403 a los tokens de servicio.

    Response: {userId, email, firstName, lastName, documentId, fileNumber, roles, status, siteId, careerId}.
    Backoffice has no batch-by-ids endpoint, so ids are fetched in parallel. 404 = unknown id (absent);
    400 too: Backoffice rejects ids it does not recognise (p. ej. un id del padrón de GA que no es UUID).
    401/403/5xx/timeout = directorio caído (StudentDirectoryUnavailable).
    """

    def __init__(self, http: HttpClient, concurrency: int = 6, path_prefix: str = "/internal/v1"):
        self.http = http
        self.concurrency = concurrency
        self.path_prefix = path_prefix

    def _one(self, sid: str) -> StudentProfile | None:
        resp = self.http.request(
            "GET",
            f"{self.path_prefix}/users/{quote(sid, safe='')}",
            template=f"{self.path_prefix}/users/{{userId}}",
        )
        if resp.status_code in (400, 404):
            log.warning("directory_user_not_found", extra={"upstreamStatus": resp.status_code})
            return None
        if resp.status_code >= 400:
            raise StudentDirectoryUnavailable()
        p = resp.json() or {}
        first, last = p.get("firstName") or "", p.get("lastName") or ""
        return StudentProfile(
            student_id=str(p.get("userId") or sid),
            first_name=first,
            last_name=last,
            full_name=f"{first} {last}".strip() or sid,
            document=p.get("documentId"),
            file_number=str(p.get("fileNumber") or "S/D"),
            email=p.get("email"),
        )

    def get_profiles(self, student_ids: Sequence[str]) -> dict[str, StudentProfile]:
        ids = list(dict.fromkeys(student_ids))
        if not ids:
            return {}
        try:
            with ThreadPoolExecutor(max_workers=min(self.concurrency, len(ids))) as pool:
                found = list(pool.map(self._one, ids))
        except UpstreamError as e:
            if e.code == "UPSTREAM_RATE_LIMITED":
                raise  # 503 + Retry-After tal cual (W-62)
            raise StudentDirectoryUnavailable() from e
        return {p.student_id: p for p in found if p is not None}
