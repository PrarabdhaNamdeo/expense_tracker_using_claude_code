"""Tests for the protected Analytics coming-soon page."""

import sys

import pytest


@pytest.fixture
def analytics_client(tmp_path, monkeypatch):
    db_path = tmp_path / "spendly-analytics-test.db"
    monkeypatch.setattr("database.db.DB_PATH", str(db_path))

    sys.modules.pop("app", None)
    import app as app_module

    app_module.app.config.update(TESTING=True)
    with app_module.app.test_client() as client:
        yield client


def test_analytics_redirects_when_signed_out(analytics_client):
    response = analytics_client.get("/analytics")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_analytics_is_hidden_when_signed_out(analytics_client):
    body = analytics_client.get("/").get_data(as_text=True)
    assert 'href="/analytics"' not in body


def test_analytics_renders_for_signed_in_user(analytics_client):
    with analytics_client.session_transaction() as session:
        session["user_id"] = 1
        session["user_name"] = "Demo User"

    response = analytics_client.get("/analytics")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Advanced Analytics" in body
    assert "Coming Soon" in body
    assert "We're crafting something special" in body
    assert 'href="/analytics" class="active"' in body
