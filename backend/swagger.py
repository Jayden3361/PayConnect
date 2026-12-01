"""Serve Swagger UI locally so the interactive API reference works offline."""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.staticfiles import StaticFiles


def install_swagger(app: FastAPI) -> None:
    # swagger-ui-dist 5.36.0 (Apache-2.0). The asset directory includes upstream notices.
    prefix = "/docs-assets"
    app.mount(prefix, StaticFiles(directory=Path(__file__).with_name("swagger_assets")), name="swagger_assets")

    @app.get("/docs", include_in_schema=False)
    def swagger(request: Request):
        root = request.scope.get("root_path", "").rstrip("/")
        return get_swagger_ui_html(
            title=f"{app.title} - Swagger UI",
            openapi_url=f"{root}{app.openapi_url}",
            swagger_js_url=f"{root}{prefix}/swagger-ui-bundle.js",
            swagger_css_url=f"{root}{prefix}/swagger-ui.css",
            swagger_favicon_url=f"{root}{prefix}/favicon-32x32.png",
            oauth2_redirect_url=f"{root}/docs/oauth2-redirect",
            swagger_ui_parameters={"validatorUrl": None},
        )

    app.add_api_route("/docs/oauth2-redirect", get_swagger_ui_oauth2_redirect_html, include_in_schema=False)
