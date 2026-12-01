import math
import os
import sqlite3
from datetime import date, datetime

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database.db import create_user, get_db, init_db, seed_db
from database.queries import (
    CATEGORIES,
    get_category_breakdown,
    get_expense_by_id,
    get_recent_transactions,
    get_summary_stats,
    get_user_by_id,
    insert_expense,
    update_expense,
)

app = Flask(__name__)

# Secret key required for session-based flash messages.
# Set SECRET_KEY in the environment for production; this fallback is for local development only.
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-insecure-secret-key")

# Initialize and seed database on startup
with app.app_context():
    init_db()
    seed_db()


def validate_registration(name, email, password):
    """Returns an error message for invalid registration input, or None if valid."""
    if not name or not email or not password:
        return "All fields are required."
    if not 1 <= len(name) <= 100:
        return "Please enter a valid name (1-100 characters)."

    local_part, separator, domain = email.partition("@")
    if not separator or "@" in domain or not local_part or "." not in domain:
        return "Please enter a valid email address."

    if len(password) < 8:
        return "Password must be at least 8 characters."

    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE email = ?", (email,)
        ).fetchone()
    if existing:
        return "An account with this email already exists."

    return None


def parse_date_filter(args):
    """Return (from, to, raw_from, raw_to, errors) for the /profile filter.

    Only real calendar dates in exactly YYYY-MM-DD form are accepted. Invalid
    non-empty values are reported and ignored rather than applied.
    """
    raw_from = (args.get("from") or "").strip()
    raw_to = (args.get("to") or "").strip()
    errors = []

    def parse_one(raw):
        if not raw:
            return None
        try:
            parsed = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            errors.append(f"Enter dates as YYYY-MM-DD. Invalid value: {raw!r}.")
            return None
        # strptime accepts unpadded values such as 2023-11-3; reject those too.
        if parsed.strftime("%Y-%m-%d") != raw:
            errors.append(f"Enter dates as YYYY-MM-DD. Invalid value: {raw!r}.")
            return None
        return raw

    date_from = parse_one(raw_from)
    date_to = parse_one(raw_to)

    if date_from and date_to and date_from > date_to:
        errors.append("Start date must be on or before end date.")
        date_from = date_to = None

    return date_from, date_to, raw_from, raw_to, errors


MAX_EXPENSE_AMOUNT = 1_000_000_000


def _parse_amount(raw):
    """Return (amount, error) for a submitted amount string."""
    if not raw:
        return None, "Amount is required."
    try:
        amount = float(raw)
    except ValueError:
        return None, "Enter a valid amount."
    if not math.isfinite(amount):
        return None, "Enter a valid amount."
    if amount <= 0:
        return None, "Amount must be greater than zero."
    if round(amount, 2) != amount:
        return None, "Amount can have at most two decimal places."
    if amount > MAX_EXPENSE_AMOUNT:
        return None, "Enter a smaller amount."
    # float matches the REAL column; Decimal would need an sqlite3 adapter.
    return amount, None


def _parse_expense_date(raw):
    """Return (date, error) for a submitted date string."""
    if not raw:
        return None, "Date is required."
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None, "Enter the date as YYYY-MM-DD."
    if parsed.strftime("%Y-%m-%d") != raw:
        return None, "Enter the date as YYYY-MM-DD."
    return raw, None


def validate_expense(form):
    """Return (expense, form_values, error) for add-expense form data.

    ``expense`` is ``None`` when validation fails. ``form_values`` always holds
    the trimmed raw values so the form can be re-rendered with the user's
    input intact.
    """
    form_values = {
        "amount": (form.get("amount") or "").strip(),
        "category": (form.get("category") or "").strip(),
        "date": (form.get("date") or "").strip(),
        "description": (form.get("description") or "").strip(),
    }

    amount, error = _parse_amount(form_values["amount"])
    if error:
        return None, form_values, error

    if not form_values["category"]:
        return None, form_values, "Category is required."
    if form_values["category"] not in CATEGORIES:
        return None, form_values, "Choose one of the available categories."

    expense_date, error = _parse_expense_date(form_values["date"])
    if error:
        return None, form_values, error

    if len(form_values["description"]) > 200:
        return None, form_values, "Description must be at most 200 characters."

    expense = {
        "amount": amount,
        "category": form_values["category"],
        "date": expense_date,
        "description": form_values["description"] or None,
    }
    return expense, form_values, None


def _render_add_expense(form_values, error, today):
    """Render the add-expense form with one shared set of template values."""
    return render_template(
        "add_expense.html",
        categories=CATEGORIES,
        form_values=form_values,
        error=error,
        today=today,
    )


def _render_edit_expense(expense, form_values, error):
    """Render the edit-expense form with one shared set of template values."""
    return render_template(
        "edit_expense.html",
        expense=expense,
        categories=CATEGORIES,
        form_values=form_values,
        error=error,
    )


# ------------------------------------------------------------------ #
# Step 05 — profile data helpers                                      #
# Each marked block is owned by exactly one implementation subagent.  #
# ------------------------------------------------------------------ #


# ===== SUBAGENT 1: TRANSACTION HISTORY (only edit this block) =====
def build_transactions(user_id, date_from=None, date_to=None):
    return get_recent_transactions(
        user_id, limit=10, date_from=date_from, date_to=date_to
    )


# ===== SUBAGENT 2: SUMMARY (only edit this block) =====
def build_summary(user_id, date_from=None, date_to=None):
    return get_summary_stats(user_id, date_from=date_from, date_to=date_to)


# ===== SUBAGENT 3: CATEGORY BREAKDOWN (only edit this block) =====
def build_categories(user_id, date_from=None, date_to=None):
    return get_category_breakdown(user_id, date_from=date_from, date_to=date_to)


@app.context_processor
def inject_nav_user():
    """Share the signed-in username with base.html."""
    if session.get("user_id"):
        return {"nav_user": session.get("user_name")}
    return {"nav_user": None}


# ------------------------------------------------------------------ #
# Routes                                                              #
# ------------------------------------------------------------------ #


@app.route("/")
def landing():
    return render_template("landing.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("profile"))

    if request.method == "GET":
        return render_template("register.html")

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    error = validate_registration(name, email, password)
    if error:
        return render_template("register.html", error=error, name=name, email=email)

    try:
        create_user(name, email, generate_password_hash(password))
    except sqlite3.IntegrityError:
        # Handles the race between the duplicate check and the INSERT.
        return render_template(
            "register.html",
            error="An account with this email already exists.",
            name=name,
            email=email,
        )

    flash("Account created successfully. Please sign in.", "success")
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("profile"))

    if request.method == "GET":
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    if not email or not password:
        return render_template(
            "login.html", error="Email and password are required.", email=email
        )

    with get_db() as conn:
        user = conn.execute(
            "SELECT id, name, email, password_hash FROM users WHERE email = ?",
            (email,),
        ).fetchone()

    if user is None or not check_password_hash(user["password_hash"], password):
        return render_template(
            "login.html", error="Invalid email or password.", email=email
        )

    session.clear()
    session["user_id"] = user["id"]
    session["user_name"] = user["name"]
    flash("Signed in successfully.", "success")
    return redirect(url_for("profile"))


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


# ------------------------------------------------------------------ #
# Placeholder routes — students will implement these                  #
# ------------------------------------------------------------------ #


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("landing"))


@app.route("/profile")
def profile():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    user_id = session["user_id"]
    user = get_user_by_id(user_id)
    if user is None:
        session.clear()
        return redirect(url_for("login"))

    date_from, date_to, filter_from, filter_to, filter_errors = parse_date_filter(
        request.args
    )

    return render_template(
        "profile.html",
        user=user,
        summary=build_summary(user_id, date_from, date_to),
        transactions=build_transactions(user_id, date_from, date_to),
        categories=build_categories(user_id, date_from, date_to),
        filter_from=filter_from,
        filter_to=filter_to,
        filter_errors=filter_errors,
        filter_active=bool(date_from or date_to),
    )


@app.route("/analytics")
def analytics():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    return render_template("analytics.html")


@app.route("/expenses/add", methods=["GET", "POST"])
def add_expense():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    today = date.today().isoformat()
    if request.method == "GET":
        return _render_add_expense({}, None, today)

    expense, form_values, error = validate_expense(request.form)
    if error:
        return _render_add_expense(form_values, error, today)

    insert_expense(
        session["user_id"],
        expense["amount"],
        expense["category"],
        expense["date"],
        expense["description"],
    )
    flash("Expense added successfully.", "success")
    return redirect(url_for("profile"))


@app.route("/expenses/<int:id>/edit", methods=["GET", "POST"])
def edit_expense(id):
    if not session.get("user_id"):
        return redirect(url_for("login"))

    expense = get_expense_by_id(id, session["user_id"])
    if expense is None:
        abort(404)

    if request.method == "GET":
        form_values = {
            key: expense[key] or ""
            for key in ("amount", "category", "date", "description")
        }
        return _render_edit_expense(expense, form_values, None)

    values, form_values, error = validate_expense(request.form)
    if error:
        return _render_edit_expense(expense, form_values, error)

    update_expense(
        id,
        session["user_id"],
        values["amount"],
        values["category"],
        values["date"],
        values["description"],
    )
    flash("Expense updated successfully.", "success")
    return redirect(url_for("profile"))


@app.route("/expenses/<int:id>/delete")
def delete_expense(id):
    return "Delete expense — coming in Step 9"


if __name__ == "__main__":
    app.run(debug=True, port=5001)
