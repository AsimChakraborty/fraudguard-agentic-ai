"""Integration tests for the bundled PWA served at /ui/."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient


def test_root_redirects_to_ui(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui/"


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/ui/", "text/html"),
        ("/ui/styles.css", "text/css"),
        ("/ui/app.js", "javascript"),
        ("/ui/sw.js", "javascript"),
        ("/ui/manifest.webmanifest", "application/manifest+json"),
        ("/ui/icons/icon.svg", "image/svg+xml"),
    ],
)
def test_ui_assets_are_served(client: TestClient, path: str, content_type: str) -> None:
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 200, path
    assert content_type in response.headers["content-type"]
    assert response.content


def test_ui_index_is_pwa_shell(client: TestClient) -> None:
    response = client.get("/ui/")
    assert response.status_code == 200
    body = response.text
    assert "<html" in body.lower()
    assert 'rel="manifest"' in body
    app_js = client.get("/ui/app.js")
    assert "sw.js" in app_js.text


def test_manifest_declares_pwa_scope(client: TestClient) -> None:
    response = client.get("/ui/manifest.webmanifest")
    manifest = json.loads(response.content)
    assert manifest["start_url"] == "/ui/"
    assert manifest["scope"] == "/ui/"
    assert manifest["display"] == "standalone"
    assert manifest["icons"]

    for icon in manifest["icons"]:
        icon_response = client.get(f"/ui/{icon['src']}")
        assert icon_response.status_code == 200, icon["src"]


def test_ui_mount_does_not_shadow_api(client: TestClient) -> None:
    assert client.get("/api/v1/cases").status_code == 401
    assert client.get("/health").status_code == 200
