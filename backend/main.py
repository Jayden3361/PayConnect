from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .database import Base, build_engine
from .swagger import install_swagger
from .payments.routes import router
from .payments.services import PaymentNotFound, RefundConflict


def create_app(database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        engine = build_engine(database_url)
        try:
            Base.metadata.create_all(engine)
            application.state.engine = engine
            yield
        finally:
            engine.dispose()

    application = FastAPI(title="PayConnect", version="0.1.0", lifespan=lifespan, docs_url=None)
    install_swagger(application)
    application.include_router(router)

    @application.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.exception_handler(PaymentNotFound)
    async def not_found(request: Request, exc: PaymentNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Payment not found."})

    @application.exception_handler(RefundConflict)
    async def refund_conflict(request: Request, exc: RefundConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    return application


app = create_app()
