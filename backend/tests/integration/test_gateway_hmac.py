"""Firma del gateway de CORE (W-11): X-Core-Signature = hex(HMAC-SHA256(secret, METHOD\\npath\\nsub\\ncid\\nts))."""

import hashlib
import hmac
import uuid

import pytest

from app.config import ConfigError, Settings
from app.security.gateway_hmac import sign
from app.time import now_utc
from tests.conftest import make_app
from tests.helpers import as_teacher

SECRET = "gw-secret"
SUB = "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"


@pytest.fixture(scope="module")
def gw_app(database_url):
    return make_app(database_url, GATEWAY_HMAC_ENABLED="true", GATEWAY_HMAC_SECRET=SECRET)


def _ts(offset_ms: int = 0) -> str:
    return str(int(now_utc().timestamp() * 1000) + offset_ms)


def signed(method="GET", path="/api/v1/courses", sub=SUB, secret=SECRET, ts=None, user_header=None):
    cid, ts = str(uuid.uuid4()), ts or _ts()
    return {
        **as_teacher(sub),
        "X-User-Id": sub if user_header is None else user_header,
        "X-Correlation-Id": cid,
        "X-Core-Timestamp": ts,
        "X-Core-Signature": sign(secret, method, path, sub, cid, ts),
    }


def test_sign_matches_cores_format():
    """Mensaje sin salto de línea final; hex en minúsculas."""
    msg = b"GET\n/api/v1/courses\nu1\nc1\n1700000000000"
    assert (
        sign("k", "get", "/api/v1/courses", "u1", "c1", "1700000000000")
        == hmac.new(b"k", msg, hashlib.sha256).hexdigest()
    )


def test_valid_signature_is_accepted_and_query_is_not_signed(gw_app):
    """AC-6: el path firmado es el que recibe el teacher-service, sin query string."""
    r = gw_app.test_client().get("/api/v1/courses?periodId=8", headers=signed())
    assert r.status_code == 200, r.get_json()


@pytest.mark.parametrize(
    "headers",
    [
        lambda: {**signed(), "X-Core-Signature": "0" * 64},  # firma incorrecta
        lambda: {k: v for k, v in signed().items() if k != "X-Core-Signature"},  # falta la firma
        lambda: signed(secret="otro"),
        lambda: signed(ts=_ts(-6 * 60 * 1000)),  # más de 5 minutos atrás
        lambda: signed(ts=_ts(6 * 60 * 1000)),  # más de 5 minutos adelante
        lambda: signed(path="/api/v1/otra"),
        lambda: signed(method="POST"),
    ],
)
def test_bad_signature_is_401(gw_app, headers):
    """AC-7."""
    r = gw_app.test_client().get("/api/v1/courses", headers=headers())
    assert r.status_code == 401 and r.mimetype == "application/problem+json"
    assert r.get_json()["code"] == "GATEWAY_SIGNATURE_INVALID"


def test_user_id_must_match_jwt_sub(gw_app):
    """AC-8: firma válida para otro usuario que el del token → 401."""
    other = "99999999-9999-4999-8999-999999999999"
    h = {**signed(sub=other), **as_teacher(SUB)}
    r = gw_app.test_client().get("/api/v1/courses", headers=h)
    assert r.status_code == 401 and r.get_json()["code"] == "GATEWAY_SIGNATURE_INVALID"


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/health/ready", "/docs", "/apidocs"])
def test_exempt_paths(gw_app, path):
    """AC-9: health, /docs y /apidocs no exigen firma."""
    r = gw_app.test_client().get(path)
    assert r.status_code != 401


def test_disabled_by_default_changes_nothing(client):
    """AC-9: con GATEWAY_HMAC_ENABLED=false no se mira la firma ni X-User-Id."""
    h = {**as_teacher(), "X-User-Id": "otro", "X-Core-Signature": "x"}
    assert client.get("/api/v1/courses", headers=h).status_code == 200


def test_enabled_without_secret_fails_startup():
    """AC-10."""
    with pytest.raises(ConfigError) as e:
        Settings.from_env(environ={"DATABASE_URL": "x", "GATEWAY_HMAC_ENABLED": "true"})
    assert "GATEWAY_HMAC_SECRET" in str(e.value)


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Core-Signature": "ñ" * 64, "X-Core-Timestamp": "1"},  # compare_digest(str) daría TypeError
        {"X-Core-Signature": "a" * 64, "X-Core-Timestamp": "²"},  # isdigit() pero int() falla
    ],
)
def test_non_ascii_headers_are_401_not_500(gw_app, headers):
    r = gw_app.test_client().get("/api/v1/courses", headers=headers)
    assert r.status_code == 401 and r.get_json()["code"] == "GATEWAY_SIGNATURE_INVALID"


def test_exemption_is_per_segment_not_prefix(gw_app):
    """/api/v1/healthy no hereda la excepción de /api/v1/health."""
    r = gw_app.test_client().get("/api/v1/healthy")
    assert r.status_code == 401 and r.get_json()["code"] == "GATEWAY_SIGNATURE_INVALID"


def test_signed_path_is_the_raw_encoded_one(gw_app):
    """CORE 08/12: el path se firma codificado (`%20`, `ñ` = `%C3%B1`), no decodificado como `request.path`."""
    raw = "/api/v1/courses/a%20b/%C3%B1"
    ok = gw_app.test_client().get(f"{raw}?x=1", headers=signed(path=raw))
    assert ok.status_code != 401, ok.get_json()  # 404: la ruta no existe, pero la firma pasó
    decoded = gw_app.test_client().get(raw, headers=signed(path="/api/v1/courses/a b/ñ"))
    assert decoded.status_code == 401 and decoded.get_json()["code"] == "GATEWAY_SIGNATURE_INVALID"
