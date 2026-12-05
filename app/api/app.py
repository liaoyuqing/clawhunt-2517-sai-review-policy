"""应用装配。"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine

from app.api.routes import router
from app.db.session import database_url, make_engine, session_factory
from app.iam.auth import UnauthenticatedError, build_resolver


def create_app(
    *,
    engine: Engine | None = None,
    dsn: str | None = None,
    seed: bool = False,
    iam_resolver: Any | None = None,
) -> FastAPI:
    app = FastAPI(
        title="S5-SAI-003 招商 AI 复核级别策略",
        version="1.0.0",
        description="策略表 CRUD 与 resolve_review_level 判定接口",
    )
    eng = engine or make_engine(dsn or database_url())
    app.state.engine = eng
    app.state.session_factory = session_factory(eng)
    app.state.iam_resolver = iam_resolver or build_resolver()

    if seed:
        from app.db.session import create_all
        from app.policy.seed import seed_default_policies

        create_all(eng)
        with app.state.session_factory() as session:
            seed_default_policies(session)
            session.commit()

    app.include_router(router)

    @app.exception_handler(UnauthenticatedError)
    async def _unauth(_request: Request, exc: UnauthenticatedError) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"detail": {"code": "unauthenticated", "message": str(exc)}},
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "dsn_kind": "sqlite" if str(eng.url).startswith("sqlite") else "postgres"}

    return app


def app_factory() -> FastAPI:  # pragma: no cover - uvicorn 入口
    return create_app(seed=os.environ.get("SAI_SEED_ON_START", "1") == "1")
