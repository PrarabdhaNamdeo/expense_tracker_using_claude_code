"""Behaviour tests for the Step 08 edit-expense feature.

Every expectation below comes from .opencode/specs/08-edit-expense.md. Each test
runs against a fresh temporary SQLite database, so the project's spendly.db is
never touched and no test depends on another test's side effects.
"""

import importlib
import re
import sqlite3
import sys
from html import unescape
from pathlib import Path
from urllib.parse import urlparse

import pytest
from flask import url_for

from database.queries import (
    CATEGORIES,
    get_expense_by_id,
    get_recent_transactions,
    insert_expense,
    update_expense,
)

DEMO_EMAIL = "demo@spendly.com"
DEMO_PASSWORD = "demo123"
SECOND_EMAIL = "second@example.com"

LOGIN_PATH = "/login"
PROFILE_PATH = "/profile"

VALID_EXPENSE = {
    "amount": "50.00",
    "category": "Food",
    "date": "2026-03-20",
    "description": "Lunch",
}


# --------------------------------------------------------------------------- #
# Fixtures                                                                     #
# --------------------------------------------------------------------------- #


@pytest.fixture()
def db_path(tmp_path, monkeypatch):
    """Isolated temporary DB; app startup initialises and seeds this file."""
    path = Path(tmp_path) / "spendly-test.db"
    monkeypatch.setattr("database.db.DB_PATH", str(path))
    return path


@pytest.fixture()
def app_module(db_path):
    """Reimport the app so its startup hooks see the temporary database."""
    sys.modules.pop("app", None)
    module = importlib.import_module("app")
    module.app.config.update(TESTING=True)
    return module


@pytest.fixture()
def client(app_module):
    with app_module.app.test_client() as test_client:
        yield test_client


@pytest.fixture()
def auth_client(client):
    """Client signed in through the login route, so session user_id is set."""
    response = client.post(
        LOGIN_PATH, data={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}
    )
    assert response.status_code == 302, "the demo account should be able to sign in"
    return client


@pytest.fixture()
def demo_user_id(db_path, client):
    """Primary key of the seeded demo account."""
    row = _fetch_one(db_path, "SELECT id FROM users WHERE email = ?", (DEMO_EMAIL,))
    assert row is not None, "startup seeding must create the demo account"
    return row[0]


@pytest.fixture()
def owned_expense_id(db_path, demo_user_id):
    """An expense belonging to the demo account with unmistakable values."""
    return insert_expense(demo_user_id, 123.45, "Transport", "2026-04-02", "Taxi ride")


@pytest.fixture()
def second_user(db_path, demo_user_id):
    """A second account with one expense the demo user must not be able to edit."""
    conn = sqlite3.connect(str(db_path))
    try:
        cursor = conn.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            ("Second User", SECOND_EMAIL, "not-a-real-hash"),
        )
        user_id = cursor.lastrowid
        cursor = conn.execute(
            "INSERT INTO expenses (user_id, amount, category, date, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, 777.0, "Shopping", "2026-04-03", "Second user secret"),
        )
        expense_id = cursor.lastrowid
        conn.commit()
    finally:
        conn.close()
    return {"id": user_id, "expense_id": expense_id}


# --------------------------------------------------------------------------- #
# Verification helpers                                                         #
# --------------------------------------------------------------------------- #


def _fetch_one(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _fetch_all(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _expense_row(db_path, expense_id):
    return _fetch_one(
        db_path,
        "SELECT id, user_id, amount, category, date, description "
        "FROM expenses WHERE id = ?",
        (expense_id,),
    )


def _path(app_module, endpoint, **values):
    with app_module.app.test_request_context():
        return url_for(endpoint, **values)


def _edit_path(app_module, expense_id):
    return _path(app_module, "edit_expense", id=expense_id)


def _post(client, expense_id, **overrides):
    data = dict(VALID_EXPENSE)
    for key, value in overrides.items():
        if value is None:  # explicit "field absent from the form" case
            data.pop(key, None)
        else:
            data[key] = value
    return client.post(f"/expenses/{expense_id}/edit", data=data)


def _assert_redirect(response, expected_path):
    assert (
        response.status_code == 302
    ), f"expected a 302 redirect, got {response.status_code}"
    assert urlparse(response.headers["Location"]).path == expected_path


def _html(response):
    return response.get_data(as_text=True)


def _visible_text(html):
    raw = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _tags(html, tag):
    return re.findall(rf"<{tag}\b[^>]*>", html, re.I)


def _tag_named(html, tag, name):
    name_pattern = r'\bname\s*=\s*["\']' + re.escape(name) + r'["\']'
    return next(
        (
            tag_text
            for tag_text in _tags(html, tag)
            if re.search(name_pattern, tag_text, re.I)
        ),
        None,
    )


def _attr(tag, attribute):
    if not tag:
        return None
    match = re.search(
        r"\b" + re.escape(attribute) + r'\s*=\s*["\']([^"\']*)["\']', tag, re.I
    )
    return match.group(1) if match else None


def _input_value(html, name):
    return _attr(_tag_named(html, "input", name), "value")


def _selected_option(html):
    for tag in _tags(html, "option"):
        if re.search(r"\bselected\b", tag, re.I):
            value = _attr(tag, "value")
            if value is not None:
                return value
    return None


_ERROR_BLOCK_RE = re.compile(
    r"<(\w+)\b[^>]*?(?:"
    r'class\s*=\s*["\'][^"\']*\b(?:error|errors|invalid|alert)\b[^"\']*["\']'
    r'|role\s*=\s*["\']alert["\']'
    r")[^>]*>(.*?)</\1>",
    re.I | re.S,
)


def _visible_error_texts(html):
    texts = []
    for match in _ERROR_BLOCK_RE.finditer(html):
        stripped = re.sub(r"<[^>]+>", " ", match.group(2))
        texts.append(re.sub(r"\s+", " ", unescape(stripped)).strip())
    return texts


def _assert_error_shown(html):
    assert [
        text for text in _visible_error_texts(html) if text
    ], "a validation failure must re-render the form with a visible error message"


def _has_edit_link(html, app_module, expense_id):
    target = re.escape(_edit_path(app_module, expense_id))
    return bool(
        re.search(
            rf'<a\b[^>]*href\s*=\s*["\']{target}["\'][^>]*>\s*Edit\s*</a>',
            html,
            re.I,
        )
    )


# --------------------------------------------------------------------------- #
# Query helpers                                                                #
# --------------------------------------------------------------------------- #


def test_get_expense_by_id_returns_the_owned_expense(
    db_path, demo_user_id, owned_expense_id
):
    row = get_expense_by_id(owned_expense_id, demo_user_id)

    assert row is not None
    assert row["id"] == owned_expense_id
    assert row["user_id"] == demo_user_id
    assert row["amount"] == pytest.approx(123.45)
    assert row["category"] == "Transport"
    assert row["date"] == "2026-04-02"
    assert row["description"] == "Taxi ride"


def test_get_expense_by_id_returns_none_for_wrong_user(second_user, demo_user_id):
    assert get_expense_by_id(second_user["expense_id"], demo_user_id) is None


def test_get_expense_by_id_returns_none_for_missing_id(demo_user_id):
    assert get_expense_by_id(999999, demo_user_id) is None


def test_update_expense_saves_new_values_for_owner(
    db_path, demo_user_id, owned_expense_id
):
    update_expense(
        owned_expense_id, demo_user_id, 99.0, "Health", "2026-05-01", "Checkup"
    )

    assert _expense_row(db_path, owned_expense_id)[1:] == (
        demo_user_id,
        99.0,
        "Health",
        "2026-05-01",
        "Checkup",
    )


def test_update_expense_does_not_change_another_users_row(
    db_path, second_user, owned_expense_id
):
    before = _expense_row(db_path, owned_expense_id)

    update_expense(
        owned_expense_id, second_user["id"], 99.0, "Food", "2026-05-01", "Hacked"
    )

    assert _expense_row(db_path, owned_expense_id) == before


def test_get_recent_transactions_includes_the_expense_id(
    db_path, demo_user_id, owned_expense_id
):
    transactions = get_recent_transactions(demo_user_id, limit=50)

    matching = next(item for item in transactions if item["id"] == owned_expense_id)
    assert matching["description"] == "Taxi ride"
    assert matching["amount"] == pytest.approx(123.45)


# --------------------------------------------------------------------------- #
# Authentication guards                                                        #
# --------------------------------------------------------------------------- #


def test_get_edit_expense_while_signed_out_redirects_to_login(
    client, app_module, owned_expense_id
):
    response = client.get(_edit_path(app_module, owned_expense_id))

    _assert_redirect(response, _path(app_module, "login"))


def test_post_edit_expense_while_signed_out_redirects_to_login(
    client, app_module, db_path, owned_expense_id
):
    before = _expense_row(db_path, owned_expense_id)

    response = _post(client, owned_expense_id, amount="999.00")

    _assert_redirect(response, _path(app_module, "login"))
    assert _expense_row(db_path, owned_expense_id) == before


# --------------------------------------------------------------------------- #
# GET /expenses/<id>/edit                                                      #
# --------------------------------------------------------------------------- #


def test_get_edit_expense_renders_prefilled_post_form(
    auth_client, app_module, owned_expense_id
):
    response = auth_client.get(_edit_path(app_module, owned_expense_id))
    html = _html(response)

    assert response.status_code == 200
    form = re.search(r"<form\b[^>]*>", html, re.I)
    assert form is not None, "the page must render a form"
    assert re.search(r'\bmethod\s*=\s*["\']post["\']', form.group(0), re.I)
    assert re.search(
        r'\baction\s*=\s*["\']'
        + re.escape(_edit_path(app_module, owned_expense_id))
        + r'["\']',
        form.group(0),
        re.I,
    )
    for field in ("amount", "category", "date", "description"):
        assert re.search(
            r'\bname\s*=\s*["\']' + field + r'["\']', html, re.I
        ), f"the form must include a field named {field!r}"
    assert _input_value(html, "amount") == "123.45"
    assert _input_value(html, "date") == "2026-04-02"
    assert _input_value(html, "description") == "Taxi ride"
    assert _selected_option(html) == "Transport"


def test_get_edit_expense_category_select_has_the_seven_fixed_categories(
    auth_client, app_module, owned_expense_id
):
    html = _html(auth_client.get(_edit_path(app_module, owned_expense_id)))

    select_tag = _tag_named(html, "select", "category")
    assert select_tag is not None, "the form must contain a category <select>"
    start = html.find(select_tag)
    end = html.find("</select>", start)
    block = html[start:end] if end != -1 else html[start:]
    option_values = re.findall(
        r'<option\b[^>]*\bvalue\s*=\s*["\']([^"\']*)["\']', block, re.I
    )
    assert [value for value in option_values if value] == list(CATEGORIES)


def test_get_edit_expense_amount_and_date_inputs_match_add_expense(
    auth_client, app_module, owned_expense_id
):
    html = _html(auth_client.get(_edit_path(app_module, owned_expense_id)))

    amount = _tag_named(html, "input", "amount")
    assert amount is not None
    assert (_attr(amount, "type") or "").lower() == "number"
    assert _attr(amount, "step") == "0.01"
    assert _attr(amount, "min") == "0.01"
    assert re.search(r"\brequired\b", amount, re.I)

    expense_date = _tag_named(html, "input", "date")
    assert expense_date is not None
    assert (_attr(expense_date, "type") or "").lower() == "date"
    assert re.search(r"\brequired\b", expense_date, re.I)

    description = _tag_named(html, "input", "description")
    assert description is not None
    assert _attr(description, "maxlength") == "200"
    assert not re.search(r"\brequired\b", description, re.I)


def test_get_edit_expense_shows_save_button_and_cancel_link(
    auth_client, app_module, owned_expense_id
):
    html = _html(auth_client.get(_edit_path(app_module, owned_expense_id)))

    assert "Save Changes" in _visible_text(html)
    assert re.search(
        r'<a\b[^>]*href\s*=\s*["\']'
        + re.escape(_path(app_module, "profile"))
        + r'["\']',
        html,
        re.I,
    ), "a cancel link back to the profile page is required"


def test_get_edit_expense_has_no_error_message_initially(
    auth_client, app_module, owned_expense_id
):
    html = _html(auth_client.get(_edit_path(app_module, owned_expense_id)))
    assert not [text for text in _visible_error_texts(html) if text]


def test_get_edit_expense_uses_rupee_currency(
    auth_client, app_module, owned_expense_id
):
    html = _html(auth_client.get(_edit_path(app_module, owned_expense_id)))
    assert "₹" in html
    assert "£" not in html
    assert "$" not in html


def test_get_edit_expense_for_another_users_expense_returns_404(
    auth_client, app_module, second_user
):
    response = auth_client.get(_edit_path(app_module, second_user["expense_id"]))
    assert response.status_code == 404


def test_get_edit_expense_for_missing_id_returns_404(auth_client, app_module):
    response = auth_client.get(_edit_path(app_module, 999999))
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# POST /expenses/<id>/edit                                                     #
# --------------------------------------------------------------------------- #


def test_post_valid_changes_redirect_and_update(
    auth_client, app_module, db_path, owned_expense_id
):
    response = _post(
        auth_client,
        owned_expense_id,
        amount="200.50",
        category="Health",
        date="2026-06-01",
        description="  Doctor  ",
    )

    _assert_redirect(response, _path(app_module, "profile"))
    assert _expense_row(db_path, owned_expense_id)[2:] == (
        200.50,
        "Health",
        "2026-06-01",
        "Doctor",
    )


def test_updated_expense_appears_in_the_profile_list(
    auth_client, app_module, owned_expense_id
):
    _post(
        auth_client,
        owned_expense_id,
        amount="200.50",
        category="Health",
        date="2026-06-01",
        description="Doctor visit",
    )

    text = _visible_text(_html(auth_client.get(_path(app_module, "profile"))))
    assert "Doctor visit" in text
    assert re.search(r"₹\s*200\.50", text)


def test_post_edit_for_another_users_expense_returns_404_and_leaves_row_unchanged(
    auth_client, app_module, db_path, second_user
):
    before = _expense_row(db_path, second_user["expense_id"])

    response = _post(
        auth_client, second_user["expense_id"], amount="1.00", description="Stolen"
    )

    assert response.status_code == 404
    assert _expense_row(db_path, second_user["expense_id"]) == before


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"amount": ""}, id="missing-amount"),
        pytest.param({"amount": "0"}, id="zero-amount"),
        pytest.param({"amount": "-5"}, id="negative-amount"),
        pytest.param({"amount": "abc"}, id="non-numeric-amount"),
        pytest.param({"category": ""}, id="missing-category"),
        pytest.param({"category": "Bogus"}, id="invalid-category"),
        pytest.param({"date": ""}, id="missing-date"),
        pytest.param({"date": "not-a-date"}, id="invalid-date"),
        pytest.param({"date": "2026-02-30"}, id="impossible-date"),
        pytest.param({"description": "x" * 201}, id="description-too-long"),
    ],
)
def test_invalid_post_rerenders_form_with_error_and_no_update(
    auth_client, db_path, owned_expense_id, override
):
    before = _expense_row(db_path, owned_expense_id)

    response = _post(auth_client, owned_expense_id, **override)
    html = _html(response)

    assert response.status_code == 200
    _assert_error_shown(html)
    assert _expense_row(db_path, owned_expense_id) == before
    for field, value in override.items():
        if not value:
            continue
        if field == "category":
            assert _selected_option(html) == value
        else:
            assert (
                _input_value(html, field) == value
            ), f"the rejected value for {field!r} must be pre-filled"


def test_invalid_post_keeps_every_submitted_value_visible(
    auth_client, app_module, owned_expense_id
):
    response = _post(
        auth_client,
        owned_expense_id,
        amount="abc",
        category="Bogus",
        date="nope",
        description="keep this text",
    )
    html = _html(response)

    assert response.status_code == 200
    assert _input_value(html, "amount") == "abc"
    assert _selected_option(html) == "Bogus"
    assert _input_value(html, "date") == "nope"
    assert _input_value(html, "description") == "keep this text"


@pytest.mark.parametrize(
    "description_override",
    [
        pytest.param(None, id="absent"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="whitespace-only"),
    ],
)
def test_post_without_description_saves_null(
    auth_client, app_module, db_path, owned_expense_id, description_override
):
    response = _post(auth_client, owned_expense_id, description=description_override)

    _assert_redirect(response, _path(app_module, "profile"))
    assert _expense_row(db_path, owned_expense_id)[5] is None


# --------------------------------------------------------------------------- #
# Profile edit links                                                           #
# --------------------------------------------------------------------------- #


def test_profile_table_has_an_edit_link_for_each_of_the_users_transactions(
    auth_client, app_module, db_path, demo_user_id, owned_expense_id, second_user
):
    html = _html(auth_client.get(_path(app_module, "profile")))

    assert "Actions" in html
    ids = [
        row[0]
        for row in _fetch_all(
            db_path, "SELECT id FROM expenses WHERE user_id = ?", (demo_user_id,)
        )
    ]
    assert owned_expense_id in ids
    for expense_id in ids:
        assert _has_edit_link(
            html, app_module, expense_id
        ), f"row {expense_id} must link to its edit page"
    assert not _has_edit_link(html, app_module, second_user["expense_id"])


def test_profile_empty_state_spans_all_five_columns(auth_client, app_module):
    html = _html(auth_client.get("/profile?from=2030-01-01"))

    assert 'colspan="5"' in html
