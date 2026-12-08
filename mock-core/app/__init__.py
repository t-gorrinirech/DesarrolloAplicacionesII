"""mock-core: simulador externo de CORE + Gestión Académica + Backoffice para el Portal Docente.

Es un servicio APARTE del teacher-service (otro proceso, otra imagen, otro schema de base de datos):
el portal le habla solo por HTTP/Socket.IO, igual que lo haría con los módulos reales.
"""

from __future__ import annotations

import logging
import uuid

from flask import Flask, g, request
from sqlalchemy import create_engine, text

from .config import Settings
from .db import db
from .errors import register_error_handlers


def _engine_options(cfg: Settings) -> dict:
    opts: dict = {"pool_pre_ping": True}
    if cfg.database_url.startswith("sqlite"):
        return {}
    if cfg.db_schema:
        opts["connect_args"] = {"options": f"-csearch_path={cfg.db_schema}"}
    return opts


def _ensure_schema(cfg: Settings) -> None:
    if not cfg.db_schema or cfg.database_url.startswith("sqlite"):
        return
    if not cfg.db_schema.replace("_", "").isalnum():
        raise RuntimeError("DB_SCHEMA solo admite letras, números y guion bajo")
    engine = create_engine(cfg.database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{cfg.db_schema}"'))
    finally:
        engine.dispose()


def _register_cors(app: Flask, origins: tuple[str, ...]) -> None:
    if not origins:
        return

    @app.before_request
    def _preflight():
        if request.method == "OPTIONS" and request.headers.get("Origin") in origins:
            return "", 204
        return None

    @app.after_request
    def _cors(resp):
        origin = request.headers.get("Origin")
        if origin in origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, Idempotency-Key"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp


def create_app(settings: Settings | None = None) -> Flask:
    cfg = settings or Settings.from_env()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = Flask(__name__)
    app.extensions["settings"] = cfg
    app.config["SQLALCHEMY_DATABASE_URI"] = cfg.database_url
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = _engine_options(cfg)
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

    _ensure_schema(cfg)
    db.init_app(app)

    @app.before_request
    def _correlation():
        g.correlation_id = request.headers.get("X-Correlation-Id") or str(uuid.uuid4())

    _register_cors(app, cfg.cors_origins)

    from .ecosystem import fixtures  # noqa: F401  (valida que las fixtures cargan)
    from .realtime import init_realtime
    from .routes_core import bp as core_bp
    from .routes_neighbors import GaState, backoffice, dataset, dining, ga

    app.extensions["ga_state"] = GaState(dataset(cfg.mock_dataset))
    app.register_blueprint(core_bp)
    app.register_blueprint(ga)
    app.register_blueprint(backoffice)
    app.register_blueprint(dining)
    register_error_handlers(app)
    init_realtime(app)

    with app.app_context():
        db.create_all()  # tablas propias del simulador (no usa Alembic: es un mock descartable)
        if cfg.seed_on_start:
            from .seed import load_seed

            created = load_seed(cfg.mock_dataset)
            logging.getLogger("mock_core").info("seed: %s identidades nuevas", created)
    return app
