from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app as stage0
from stage1.main import create_app as stage1


class SwaggerAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        attribute = {"script": "src", "link": "href"}.get(tag)
        if attribute and (url := dict(attrs).get(attribute)):
            self.urls.append(url)


@pytest.mark.parametrize("factory", [stage0, stage1])
def test_swagger_serves_all_assets_locally(factory):
    # This reference uses the app's schema and static files without connecting to a database.
    client = TestClient(factory("postgresql+psycopg:///payconnect_docs"))
    docs = client.get("/docs")
    assert docs.status_code == 200
    assets = SwaggerAssets()
    assets.feed(docs.text)
    assert {url.rsplit(".", 1)[-1] for url in assets.urls} == {"js", "css", "png"}
    for url in assets.urls:
        assert url.startswith("/docs-assets/")
        response = client.get(url)
        assert response.status_code == 200 and response.content
    assert "/payments" in client.get("/openapi.json").json()["paths"]
