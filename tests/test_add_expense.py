"""Behaviour tests for the Step 07 add-expense feature.

Every expectation below comes from .opencode/specs/07-add-expense.md. Each test
runs against a fresh temporary SQLite database, so the project's spendly.db is
never touched and no test depends on another test's side effects.
"""

import importlib
import re
import sqlite3
import sys
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import urlparse

import pytest
from flask import url_for

from database.queries import CATEGORIES, insert_expense

DEMO_EMAIL = "demo@spendly.com"
DEMO_PASSWORD = "demo123"
SECOND_EMAIL = "second@example.com"
SECOND_PASSWORD = "second123"

# Route paths as stated in the spec.
ADD_PATH = "/expenses/add"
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
def demo_user_id(db_path, client):
    """Primary key of the seeded demo account."""
    row = _fetch_one(db_path, "SELECT id FROM users WHERE email = ?", (DEMO_EMAIL,))
    assert row is not None, "startup seeding must create the demo account"
    return row[0]


@pytest.fixture()
def auth_client(client):
    """Client signed in through the login route, so session user_id is set."""
    response = client.post(
        LOGIN_PATH, data={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}
    )
    assert response.status_code == 302, "the demo account should be able to sign in"
    return client


# --------------------------------------------------------------------------- #
# Verification helpers                                                         #
# --------------------------------------------------------------------------- #


def _fetch_one(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _expense_rows(db_path, where=None, params=()):
    sql = "SELECT id, user_id, amount, category, date, description FROM expenses"
    if where:
        sql += " WHERE " + where
    sql += " ORDER BY id"
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _post(client, **overrides):
    data = dict(VALID_EXPENSE)
    for key, value in overrides.items():
        if value is None:  # explicit "field absent from the form" case
            data.pop(key, None)
        else:
            data[key] = value
    return client.post(ADD_PATH, data=data)


def _path(app_module, endpoint, **values):
    with app_module.app.test_request_context():
        return url_for(endpoint, **values)


def _assert_redirect(response, expected_path):
    assert response.status_code == 302, (
        f"expected a 302 redirect, got {response.status_code}"
    )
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
        (tag_text for tag_text in _tags(html, tag) if re.search(name_pattern, tag_text, re.I)),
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


def _option_values(html):
    select_tag = _tag_named(html, "select", "category")
    assert select_tag is not None, "the form must contain a category <select>"
    start = html.find(select_tag)
    end = html.find("</select>", start)
    block = html[start:end] if end != -1 else html[start:]
    values = re.findall(
        r'<option\b[^>]*\bvalue\s*=\s*["\']([^"\']*)["\']', block, re.I
    )
    return [value for value in values if value]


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
    assert [text for text in _visible_error_texts(html) if text], (
        "a validation failure must re-render the form with a visible error message"
    )


def _has_add_expense_link(html, app_module):
    target = re.escape(_path(app_module, "add_expense"))
    pattern = (
        rf'<a\b[^>]*href\s*=\s*["\']{target}["\'][^>]*>.*?Add Expense.*?</a>'
    )
    return bool(re.search(pattern, html, re.I | re.S))


# --------------------------------------------------------------------------- #
# insert_expense query helper                                                  #
# --------------------------------------------------------------------------- #


def test_insert_expense_stores_complete_row_for_user(db_path, demo_user_id):
    before = len(_expense_rows(db_path))

    new_id = insert_expense(demo_user_id, 50.0, "Food", "2026-03-20", "Lunch")

    rows = _expense_rows(db_path, "id = ?", (new_id,))
    assert new_id is not None, "insert_expense should return the new row id"
    assert len(_expense_rows(db_path)) == before + 1
    assert rows[0][1:] == (demo_user_id, 50.0, "Food", "2026-03-20", "Lunch")


def test_insert_expense_stores_null_when_description_is_none(db_path, demo_user_id):
    new_id = insert_expense(demo_user_id, 10.0, "Other", "2026-03-21", None)

    row = _fetch_one(
        db_path, "SELECT description FROM expenses WHERE id = ?", (new_id,)
    )
    assert row is not None, "the inserted row must be queryable in the database"
    assert row[0] is None


# --------------------------------------------------------------------------- #
# Authentication guards                                                        #
# --------------------------------------------------------------------------- #


def test_get_add_expense_while_signed_out_redirects_to_login(client, app_module):
    response = client.get(ADD_PATH)

    _assert_redirect(response, _path(app_module, "login"))


def test_post_add_expense_while_signed_out_redirects_to_login(client, app_module):
    response = _post(client)

    _assert_redirect(response, _path(app_module, "login"))


def test_signed_out_post_add_expense_does_not_insert_a_row(client, db_path):
    before = len(_expense_rows(db_path))

    _post(client)

    assert len(_expense_rows(db_path)) == before


# --------------------------------------------------------------------------- #
# GET /expenses/add                                                            #
# --------------------------------------------------------------------------- #


def test_get_add_expense_renders_post_form_with_all_fields(auth_client, app_module):
    response = auth_client.get(ADD_PATH)
    html = _html(response)

    assert response.status_code == 200
    form = re.search(r"<form\b[^>]*>", html, re.I)
    assert form is not None, "the page must render a form"
    assert re.search(r'\bmethod\s*=\s*["\']post["\']', form.group(0), re.I)
    assert re.search(
        r'\baction\s*=\s*["\']' + re.escape(ADD_PATH) + r'["\']', form.group(0), re.I
    )
    for field in ("amount", "category", "date", "description"):
        assert re.search(
            r'\bname\s*=\s*["\']' + field + r'["\']', html, re.I
        ), f"the form must include a field named {field!r}"


def test_get_add_expense_category_select_has_exactly_the_seven_fixed_categories(
    auth_client,
):
    html = _html(auth_client.get(ADD_PATH))

    assert _option_values(html) == list(CATEGORIES)
    for category in CATEGORIES:
        assert f">{category}</option>" in html


def test_get_add_expense_amount_input_requires_positive_cents(auth_client):
    tag = _tag_named(_html(auth_client.get(ADD_PATH)), "input", "amount")

    assert tag is not None, "an amount input is required"
    assert (_attr(tag, "type") or "").lower() == "number"
    assert _attr(tag, "step") == "0.01"
    assert _attr(tag, "min") == "0.01"
    assert re.search(r"\brequired\b", tag, re.I)


def test_get_add_expense_date_input_defaults_to_today(auth_client):
    tag = _tag_named(_html(auth_client.get(ADD_PATH)), "input", "date")

    assert tag is not None, "a date input is required"
    assert (_attr(tag, "type") or "").lower() == "date"
    assert re.search(r"\brequired\b", tag, re.I)
    assert _attr(tag, "value") == date.today().isoformat()


def test_get_add_expense_description_input_is_optional_with_200_char_limit(
    auth_client,
):
    tag = _tag_named(_html(auth_client.get(ADD_PATH)), "input", "description")

    assert tag is not None, "a description input is required"
    assert _attr(tag, "maxlength") == "200"
    assert not re.search(r"\brequired\b", tag, re.I)


def test_get_add_expense_shows_save_button_and_cancel_link(auth_client, app_module):
    html = _html(auth_client.get(ADD_PATH))

    assert "Save Expense" in _visible_text(html)
    assert re.search(
        r'<a\b[^>]*href\s*=\s*["\']'
        + re.escape(_path(app_module, "profile"))
        + r'["\']',
        html,
        re.I,
    ), "a cancel link back to the profile page is required"


def test_get_add_expense_form_has_no_error_message_initially(auth_client):
    assert not [
        text for text in _visible_error_texts(_html(auth_client.get(ADD_PATH))) if text
    ]


def test_navbar_shows_add_expense_link_when_signed_in(auth_client, app_module):
    assert _has_add_expense_link(_html(auth_client.get("/")), app_module)


def test_navbar_hides_add_expense_link_when_signed_out(client, app_module):
    assert not _has_add_expense_link(_html(client.get("/")), app_module)


def test_nav_link_is_active_on_add_expense_page(auth_client, app_module):
    html = _html(auth_client.get(ADD_PATH))

    assert re.search(
        r'<a\b[^>]*href\s*=\s*["\']'
        + re.escape(_path(app_module, "add_expense"))
        + r'["\'][^>]*class="active"',
        html,
        re.I,
    )


def test_profile_page_has_add_expense_button(auth_client, app_module):
    html = _html(auth_client.get(_path(app_module, "profile")))

    assert _has_add_expense_link(html, app_module), (
        "the profile page must link to the add-expense form"
    )


# --------------------------------------------------------------------------- #
# POST /expenses/add — happy paths                                             #
# --------------------------------------------------------------------------- #


def test_post_valid_expense_redirects_to_profile_and_persists_row(
    auth_client, app_module, db_path, demo_user_id
):
    before = len(_expense_rows(db_path, "user_id = ?", (demo_user_id,)))

    response = _post(auth_client)

    _assert_redirect(response, _path(app_module, "profile"))
    rows = _expense_rows(db_path, "user_id = ?", (demo_user_id,))
    assert len(rows) == before + 1
    assert rows[-1][1:] == (demo_user_id, 50.0, "Food", "2026-03-20", "Lunch")


def test_saved_expense_appears_in_profile_transaction_list(auth_client, app_module):
    _post(auth_client)

    text = _visible_text(_html(auth_client.get(_path(app_module, "profile"))))
    assert "Lunch" in text
    assert re.search(r"₹\s*50\.00", text)


@pytest.mark.parametrize(
    "description_override, expected",
    [
        pytest.param(None, None, id="absent"),
        pytest.param("", None, id="empty"),
        pytest.param("   ", None, id="whitespace-only"),
        pytest.param("  Lunch  ", "Lunch", id="surrounding-whitespace"),
    ],
)
def test_post_description_is_optional_and_stripped(
    auth_client, app_module, db_path, description_override, expected
):
    response = _post(auth_client, description=description_override)

    _assert_redirect(response, _path(app_module, "profile"))
    assert _expense_rows(db_path)[-1][5] == expected


@pytest.mark.parametrize("category", CATEGORIES, ids=CATEGORIES)
def test_post_accepts_each_of_the_seven_fixed_categories(
    auth_client, db_path, category
):
    response = _post(auth_client, category=category)

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][3] == category


def test_post_amount_with_two_decimal_places_is_saved(auth_client, db_path):
    response = _post(auth_client, amount="12.34")

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][2] == pytest.approx(12.34)


def test_post_amount_at_maximum_is_saved(auth_client, db_path):
    response = _post(auth_client, amount="1000000000.00")

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][2] == pytest.approx(1_000_000_000)


def test_post_description_at_200_characters_is_saved(auth_client, db_path):
    description = "x" * 200

    response = _post(auth_client, description=description)

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][5] == description


def test_post_assigns_expense_to_signed_in_user_not_a_form_value(
    auth_client, db_path, demo_user_id
):
    response = _post(auth_client, user_id="999999")

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][1] == demo_user_id


def test_post_expense_belongs_to_the_currently_signed_in_user(
    client, db_path, app_module
):
    registered = client.post(
        "/register",
        data={
            "name": "Second User",
            "email": SECOND_EMAIL,
            "password": SECOND_PASSWORD,
        },
    )
    assert registered.status_code == 302
    signed_in = client.post(
        LOGIN_PATH, data={"email": SECOND_EMAIL, "password": SECOND_PASSWORD}
    )
    assert signed_in.status_code == 302
    second_row = _fetch_one(
        db_path, "SELECT id FROM users WHERE email = ?", (SECOND_EMAIL,)
    )
    assert second_row is not None

    response = _post(client, description="Second user lunch")

    _assert_redirect(response, _path(app_module, "profile"))
    newest = _expense_rows(db_path)[-1]
    assert newest[1] == second_row[0]
    assert newest[5] == "Second user lunch"


def test_post_sql_injection_text_is_stored_literally(auth_client, db_path):
    payload = "'); DROP TABLE expenses; --"

    response = _post(auth_client, description=payload)

    assert response.status_code == 302
    assert _expense_rows(db_path)[-1][5] == payload
    assert _fetch_one(db_path, "SELECT COUNT(*) FROM expenses") is not None


# --------------------------------------------------------------------------- #
# POST /expenses/add — validation errors                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"amount": ""}, id="missing-amount"),
        pytest.param({"amount": "0"}, id="zero-amount"),
        pytest.param({"amount": "-5"}, id="negative-amount"),
        pytest.param({"amount": "abc"}, id="non-numeric-amount"),
        pytest.param({"amount": "nan"}, id="nan-amount"),
        pytest.param({"amount": "1e308"}, id="amount-over-maximum"),
        pytest.param({"amount": "12.345"}, id="more-than-two-decimals"),
        pytest.param({"category": ""}, id="missing-category"),
        pytest.param({"category": "Bogus"}, id="unknown-category"),
        pytest.param({"date": ""}, id="missing-date"),
        pytest.param({"date": "not-a-date"}, id="non-date-string"),
        pytest.param({"date": "2026-02-30"}, id="impossible-calendar-date"),
        pytest.param({"date": "2026-3-2"}, id="unpadded-date"),
        pytest.param({"description": "x" * 201}, id="description-over-200-chars"),
    ],
)
def test_invalid_expense_rerenders_form_with_error_and_no_insert(
    auth_client, db_path, override
):
    before = len(_expense_rows(db_path))

    response = _post(auth_client, **override)
    html = _html(response)

    assert response.status_code == 200
    _assert_error_shown(html)
    assert len(_expense_rows(db_path)) == before
    for field, value in override.items():
        if not value:
            continue
        if field == "category":
            assert _selected_option(html) == value
        else:
            assert _input_value(html, field) == value, (
                f"the rejected value for {field!r} must be pre-filled"
            )


def test_invalid_expense_keeps_every_submitted_value_visible(auth_client):
    response = _post(
        auth_client,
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
