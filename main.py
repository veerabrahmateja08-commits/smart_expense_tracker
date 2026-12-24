from datetime import date, timedelta
import json
import os
import re
import smtplib
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from sqlalchemy import Index, text
from werkzeug.middleware.proxy_fix import ProxyFix
from google import genai
from google.genai import types

# Load environment variables from project root .env
load_dotenv()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "local-dev-only-change-this-key")
if os.getenv("RENDER") and not os.getenv("FLASK_SECRET_KEY"):
    raise RuntimeError("Set FLASK_SECRET_KEY in the Render service environment before deployment.")
database_url = os.getenv("DATABASE_URL", "sqlite:///expense_tracker.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.getenv("RENDER"))
db = SQLAlchemy(app)
login_manager = LoginManager(app)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email = db.Column(db.String(320), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class Transaction(db.Model):
    __tablename__ = "transactions"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    type = db.Column(db.String(10), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    transaction_date = db.Column(db.Date, nullable=False)
    payment_mode = db.Column(db.String(12), nullable=False, default="Cash")
    description = db.Column(db.String(500), nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        Index("transactions_user_date_idx", user_id, transaction_date.desc()),
        Index("transactions_user_category_idx", user_id, category),
    )


class MonthlyBudget(db.Model):
    __tablename__ = "monthly_budgets"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    month = db.Column(db.SmallInteger, nullable=False)
    year = db.Column(db.SmallInteger, nullable=False)
    budget_amount = db.Column(db.Numeric(12, 2), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        db.UniqueConstraint("user_id", "month", "year", name="uq_budget_user_month_year"),
        Index("monthly_budgets_user_idx", user_id, year.desc(), month.desc()),
    )


class SavingsGoal(db.Model):
    __tablename__ = "savings_goals"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    goal_name = db.Column(db.String(100), nullable=False)
    target_amount = db.Column(db.Numeric(12, 2), nullable=False)
    current_amount = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    target_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (Index("savings_goals_user_idx", user_id, created_at.desc()),)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, user_id)


@login_manager.unauthorized_handler
def unauthorized():
    return jsonify({"error": "Please sign in to continue."}), 401


def set_database_user_scope():
    if current_user.is_authenticated and db.engine.dialect.name == "postgresql":
        db.session.execute(text("select set_config('app.user_id', :user_id, true)"), {"user_id": str(current_user.id)})

# Gemini AI setup
API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
client = genai.Client(api_key=API_KEY) if API_KEY else None


DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AMOUNT_PATTERN = re.compile(
    r"(?:â‚¹|rs\.?|inr)?\s*(\d+(?:,\d+)+|\d+)(?:\.(\d{1,2}))?\s*(?:rupees?|rs\.?|inr|/-|à°°à±‚à°ªà°¾à°¯à°²à±|à°°à±‚\.?)?",
    re.IGNORECASE,
)

INCOME_KEYWORDS = (
    "salary", "received", "earned", "income", "got", "credit", "credited",
    "bonus", "freelance", "profit", "refund", "pocket money",
    "à°œà±€à°¤à°‚", "à°µà°šà±à°šà°¿à°‚à°¦à°¿", "à°µà°šà±à°šà°¾à°¯à°¿", "à°†à°¦à°¾à°¯à°‚", "à°¸à°‚à°ªà°¾à°¦à°¿à°‚à°šà°¾", "à°¬à±‹à°¨à°¸à±",
)

EXPENSE_KEYWORDS = (
    "spent", "spend", "paid", "pay", "bought", "buy", "purchase", "purchased",
    "cost", "expense", "bill", "recharge", "rent", "ate", "ordered",
    "à°–à°°à±à°šà±", "à°•à°Ÿà±à°Ÿà°¾à°¨à±", "à°•à±Šà°¨à±à°¨à°¾à°¨à±", "à°‡à°šà±à°šà°¾à°¨à±", "à°ªà±†à°Ÿà±à°Ÿà°¾à°¨à±", "à°šà±‡à°¶à°¾à°¨à±",
)

BUDGET_KEYWORDS = ("budget", "à°¬à°¡à±à°œà±†à°Ÿà±")

QUESTION_KEYWORDS = (
    "how much", "what is", "what's", "show", "tell me", "summary", "balance",
    "total", "analyze", "analysis", "report", "advice", "suggest", "tip",
    "how many", "remaining", "left", "à°Žà°‚à°¤", "à°šà±†à°ªà±à°ªà±", "à°šà±‚à°ªà°¿à°‚à°šà±", "à°®à°¿à°—à°¿à°²à°¿à°‚à°¦à°¿",
)

CATEGORY_KEYWORDS = (
    ("Salary", ("salary", "paycheck", "wage", "bonus", "à°œà±€à°¤à°‚")),
    ("Business", ("business", "profit", "client", "sale", "sales", "freelance", "à°µà±à°¯à°¾à°ªà°¾à°°à°‚")),
    ("Food", (
        "food", "lunch", "dinner", "breakfast", "snack", "snacks", "tea", "coffee",
        "biryani", "pizza", "burger", "groceries", "grocery", "vegetables", "milk",
        "fruits", "restaurant", "hotel", "zomato", "swiggy", "meal", "rice", "tiffin",
        "à°­à±‹à°œà°¨", "à°Ÿà°¿à°«à°¿à°¨à±", "à°Ÿà±€", "à°•à°¾à°«à±€", "à°•à±‚à°°à°—à°¾à°¯", "à°ªà°¾à°²à±", "à°•à°¿à°°à°¾à°£à°¾", "à°ªà°‚à°¡à±à°²à±",
    )),
    ("Travel", (
        "travel", "bus", "train", "auto", "cab", "taxi", "uber", "ola", "rapido",
        "petrol", "diesel", "fuel", "flight", "metro", "ticket", "fare", "trip",
        "à°¬à°¸à±à°¸à±", "à°†à°Ÿà±‹", "à°°à±ˆà°²à±", "à°ªà±†à°Ÿà±à°°à±‹à°²à±", "à°¡à±€à°œà°¿à°²à±", "à°ªà±à°°à°¯à°¾à°£", "à°Ÿà°¿à°•à±†à°Ÿà±",
    )),
    ("Bills", (
        "bill", "bills", "electricity", "current", "power", "water", "internet",
        "wifi", "broadband", "recharge", "mobile bill", "gas", "rent", "emi",
        "subscription", "netflix", "spotify",
        "à°¬à°¿à°²à±à°²à±", "à°•à°°à±†à°‚à°Ÿà±", "à°…à°¦à±à°¦à±†", "à°°à±€à°›à°¾à°°à±à°œà±", "à°—à±à°¯à°¾à°¸à±", "à°¨à±€à°³à±à°²à±",
    )),
    ("Medical", (
        "medical", "medicine", "medicines", "doctor", "hospital", "pharmacy",
        "tablet", "tablets", "clinic", "health", "checkup", "test",
        "à°®à°‚à°¦à±", "à°¡à°¾à°•à±à°Ÿà°°à±", "à°¹à°¾à°¸à±à°ªà°¿à°Ÿà°²à±", "à°†à°¸à±à°ªà°¤à±à°°à°¿",
    )),
    ("Education", (
        "education", "school", "college", "book", "books", "fee", "fees",
        "course", "tuition", "class", "pen", "notebook", "exam",
        "à°šà°¦à±à°µà±", "à°«à±€à°œà±", "à°ªà±à°¸à±à°¤à°•", "à°•à°¾à°²à±‡à°œà±€",
    )),
    ("Shopping", (
        "shopping", "clothes", "shirt", "pant", "dress", "saree", "shoes",
        "amazon", "flipkart", "myntra", "phone", "laptop", "watch", "bag", "gift",
        "à°·à°¾à°ªà°¿à°‚à°—à±", "à°¬à°Ÿà±à°Ÿà°²", "à°¬à°Ÿà±à°Ÿà°²à±", "à°«à±‹à°¨à±", "à°¬à°¹à±à°®à°¤à°¿",
    )),
)


def parse_safe_float(value, default=None):
    try:
        num = float(value)
        if num != num or num in (float("inf"), float("-inf")):
            return default
        return num
    except (ValueError, TypeError):
        return default


def safe_date(raw_date, fallback):
    text = str(raw_date or "").strip()
    return text if DATE_PATTERN.match(text) else fallback


def format_inr(amount):
    if float(amount).is_integer():
        return f"â‚¹{int(amount):,}"
    return f"â‚¹{amount:,.2f}"


def normalize_action(raw_action, today):
    if not isinstance(raw_action, dict):
        return None

    action_type = str(raw_action.get("type", "")).strip()

    if action_type == "add_transaction":
        tx = raw_action.get("transaction")
        if not isinstance(tx, dict):
            return None

        amt = parse_safe_float(tx.get("amount"))
        if amt is None or amt <= 0:
            return None

        tx_type = str(tx.get("type", "expense")).strip().lower()
        if tx_type not in ("income", "expense"):
            tx_type = "expense"

        category = str(tx.get("category", "Other")).strip() or "Other"
        note = str(tx.get("note", "")).strip()
        tx_date = safe_date(tx.get("date"), today)

        return {
            "type": "add_transaction",
            "transaction": {
                "type": tx_type,
                "category": category,
                "amount": round(amt, 2),
                "date": tx_date,
                "note": note,
            },
        }

    if action_type == "set_budget":
        amt = parse_safe_float(raw_action.get("budget"))
        if amt is None or amt < 0:
            return None
        return {"type": "set_budget", "budget": round(amt, 2)}

    return None


def build_financial_context(raw_txs, budget_num, today, lang_label):
    if not isinstance(raw_txs, list):
        raw_txs = []

    total_income = 0.0
    total_expense = 0.0
    category_totals = {}
    recent = []

    for tx in raw_txs:
        if not isinstance(tx, dict):
            continue
        amt = parse_safe_float(tx.get("amount"))
        if amt is None or amt <= 0:
            continue

        tx_type = str(tx.get("type", "expense")).strip().lower()
        cat = str(tx.get("category", "Other")).strip() or "Other"

        if tx_type == "income":
            total_income += amt
        else:
            total_expense += amt
            category_totals[cat] = category_totals.get(cat, 0.0) + amt

        recent.append({
            "date": str(tx.get("date", "")),
            "type": tx_type,
            "category": cat,
            "amount": round(amt, 2),
            "note": str(tx.get("note", "")),
        })

    return {
        "today": today,
        "preferred_reply_language": lang_label,
        "total_income_inr": round(total_income, 2),
        "total_expenses_inr": round(total_expense, 2),
        "balance_inr": round(total_income - total_expense, 2),
        "monthly_budget_inr": round(budget_num, 2),
        "expense_by_category_inr": {
            k: round(v, 2) for k, v in category_totals.items()
        },
        "recent_transactions": recent[-15:],
    }


def detect_category(text_lower):
    for category, keywords in CATEGORY_KEYWORDS:
        if any(kw in text_lower for kw in keywords):
            return category
    return "Other"


def extract_amount_from_clause(clause):
    cleaned = re.sub(r"\d{4}-\d{2}-\d{2}", " ", clause)
    match = AMOUNT_PATTERN.search(cleaned)
    if not match:
        return None
    whole = match.group(1).replace(",", "")
    frac = match.group(2)
    value = f"{whole}.{frac}" if frac else whole
    amt = parse_safe_float(value)
    return round(amt, 2) if amt and amt > 0 else None


def resolve_spoken_date(text_lower, today):
    if "yesterday" in text_lower or "à°¨à°¿à°¨à±à°¨" in text_lower:
        try:
            parsed = date.fromisoformat(today)
            return (parsed - timedelta(days=1)).isoformat()
        except ValueError:
            return today
    match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text_lower)
    return match.group(1) if match else today


def fallback_parse_command(message, today, lang_label):
    text = message.strip()
    lower = text.lower()

    if text.endswith("?"):
        return None

    has_question = any(kw in lower for kw in QUESTION_KEYWORDS)
    has_income = any(kw in lower for kw in INCOME_KEYWORDS)
    has_expense = any(kw in lower for kw in EXPENSE_KEYWORDS)
    has_budget = any(kw in lower for kw in BUDGET_KEYWORDS)

    if has_budget and not has_question:
        amt = extract_amount_from_clause(text)
        if amt is not None:
            reply = (
                f"à°¨à±†à°²à°µà°¾à°°à±€ à°¬à°¡à±à°œà±†à°Ÿà± {format_inr(amt)} à°—à°¾ à°¸à±†à°Ÿà± à°šà±‡à°¯à°¬à°¡à°¿à°‚à°¦à°¿."
                if lang_label == "Telugu"
                else f"Monthly budget set to {format_inr(amt)}."
            )
            return reply, [{"type": "set_budget", "budget": amt}]

    if has_question and not (has_income or has_expense):
        return None

    clauses = [
        c.strip()
        for c in re.split(r"\s+(?:and|à°®à°°à°¿à°¯à±)\s+|(?<!\d),|,(?!\d)|;", text, flags=re.IGNORECASE)
        if c.strip()
    ]

    default_date = resolve_spoken_date(lower, today)
    actions = []
    summaries = []

    for clause in clauses:
        clause_lower = clause.lower()
        amt = extract_amount_from_clause(clause)
        if amt is None:
            continue

        c_income = any(kw in clause_lower for kw in INCOME_KEYWORDS)
        c_expense = any(kw in clause_lower for kw in EXPENSE_KEYWORDS)
        category = detect_category(clause_lower)

        # Avoid guessing on vague numbers with no income/expense/category signal
        if not (c_income or c_expense or has_income or has_expense or category != "Other"):
            continue

        if c_income or (has_income and not c_expense):
            tx_type = "income"
            if category == "Other":
                category = "Salary" if "salary" in clause_lower or "à°œà±€à°¤à°‚" in clause_lower else "Other"
        else:
            tx_type = "expense"

        tx_date = (
            resolve_spoken_date(clause_lower, today)
            if (
                "yesterday" in clause_lower
                or "à°¨à°¿à°¨à±à°¨" in clause_lower
                or re.search(r"\b\d{4}-\d{2}-\d{2}\b", clause_lower)
            )
            else default_date
        )
        note = clause[:80].strip()

        actions.append({
            "type": "add_transaction",
            "transaction": {
                "type": tx_type,
                "category": category,
                "amount": amt,
                "date": tx_date,
                "note": note,
            },
        })
        summaries.append(f"{format_inr(amt)} ({category})")

    if not actions:
        return None

    joined = ", ".join(summaries)
    if lang_label == "Telugu":
        reply = f"à°œà±‹à°¡à°¿à°‚à°šà°¬à°¡à°¿à°‚à°¦à°¿: {joined}."
    else:
        reply = f"Added: {joined}."
    return reply, actions


def extract_actions_from_payload(parsed, today):
    raw_list = []
    if isinstance(parsed.get("actions"), list):
        raw_list.extend(parsed["actions"])
    elif isinstance(parsed.get("action"), dict):
        raw_list.append(parsed["action"])

    actions = []
    for item in raw_list:
        normalized = normalize_action(item, today)
        if normalized:
            actions.append(normalized)
    return actions


@app.before_request
def establish_user_scope():
    if current_user.is_authenticated:
        set_database_user_scope()

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/api/auth/me")
def auth_me():
    if not current_user.is_authenticated: return jsonify({"authenticated": False})
    return jsonify({"authenticated": True, "user": {"email": current_user.email}})

@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if len(email) > 320 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email): return jsonify({"error": "Enter a valid email address."}), 400
    if not 8 <= len(password) <= 128: return jsonify({"error": "Use a password with 8 to 128 characters."}), 400
    if User.query.filter_by(email=email).first(): return jsonify({"error": "An account with that email already exists."}), 409
    from werkzeug.security import generate_password_hash
    user = User(email=email, password_hash=generate_password_hash(password))
    db.session.add(user)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify({"error": "Could not create account. Please try again."}), 500
    login_user(user, remember=True, duration=timedelta(days=30))
    return jsonify({"ok": True, "user": {"email": user.email}}), 201

@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    from werkzeug.security import check_password_hash
    user = User.query.filter_by(email=email).first()
    if not user or not check_password_hash(user.password_hash, password): return jsonify({"error": "Email or password was not correct."}), 401
    login_user(user, remember=True, duration=timedelta(days=30))
    return jsonify({"ok": True, "user": {"email": user.email}})

@app.route("/api/auth/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return jsonify({"ok": True})

@app.route("/api/auth/reset", methods=["POST"])
def request_password_reset():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    host = os.getenv("SMTP_HOST"); sender = os.getenv("SMTP_FROM")
    if not host or not sender: return jsonify({"error": "Password reset email is not configured yet. Ask the site owner to set SMTP settings."}), 503
    user = User.query.filter_by(email=email).first()
    message = "If an account matches that email, a reset link will be sent."
    if not user: return jsonify({"message": message})
    serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])
    token = serializer.dumps(user.id, salt="password-reset")
    reset_url = url_for("home", _external=True) + "#reset=" + token
    email_message = EmailMessage()
    email_message["Subject"] = "Reset your Smart Expense Tracker password"
    email_message["From"] = sender
    email_message["To"] = user.email
    email_message.set_content(f"Use this link to choose a new password. It expires in 30 minutes.\n\n{reset_url}\n\nIf you did not request this, ignore this email.")
    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=12) as smtp:
            if os.getenv("SMTP_USE_TLS", "1").lower() in ("1", "true", "yes"): smtp.starttls()
            username = os.getenv("SMTP_USERNAME"); smtp_password = os.getenv("SMTP_PASSWORD")
            if username and smtp_password: smtp.login(username, smtp_password)
            smtp.send_message(email_message)
    except (OSError, ValueError, smtplib.SMTPException):
        return jsonify({"error": "Could not send reset email. Check the server email settings."}), 502
    return jsonify({"message": message})

@app.route("/api/auth/password", methods=["PUT"])
def reset_password():
    data = request.get_json(silent=True) or {}; token = str(data.get("token", "")); password = str(data.get("password", ""))
    if not 8 <= len(password) <= 128: return jsonify({"error": "Use a password with 8 to 128 characters."}), 400
    serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])
    try: user_id = serializer.loads(token, salt="password-reset", max_age=1800)
    except (BadSignature, SignatureExpired): return jsonify({"error": "That reset link is invalid or expired. Request a new one."}), 400
    user = db.session.get(User, user_id)
    if not user: return jsonify({"error": "That reset link is invalid or expired. Request a new one."}), 400
    from werkzeug.security import generate_password_hash
    user.password_hash = generate_password_hash(password)
    db.session.commit(); login_user(user, remember=True, duration=timedelta(days=30))
    return jsonify({"ok": True, "user": {"email": user.email}})

@app.route("/api/data", methods=["GET", "DELETE"])
@login_required
def account_data():
    user_id = str(current_user.id)
    if request.method == "DELETE":
        Transaction.query.filter_by(user_id=user_id).delete()
        MonthlyBudget.query.filter_by(user_id=user_id).delete()
        SavingsGoal.query.filter_by(user_id=user_id).delete()
        db.session.commit()
        return jsonify({"ok": True})
    today = date.today()
    transactions = Transaction.query.filter_by(user_id=user_id).order_by(Transaction.transaction_date.desc(), Transaction.created_at.desc()).all()
    budget = MonthlyBudget.query.filter_by(user_id=user_id, month=today.month, year=today.year).first()
    goal = SavingsGoal.query.filter_by(user_id=user_id).order_by(SavingsGoal.created_at.desc()).first()
    tx_json = [{"id": tx.id, "type": tx.type, "category": tx.category, "amount": float(tx.amount), "transaction_date": tx.transaction_date.isoformat(), "payment_mode": tx.payment_mode, "description": tx.description} for tx in transactions]
    goal_json = {"goal_name": goal.goal_name, "target_amount": float(goal.target_amount), "current_amount": float(goal.current_amount)} if goal else {"goal_name": "", "target_amount": 0, "current_amount": 0}
    return jsonify({"transactions": tx_json, "budget": float(budget.budget_amount) if budget else 0, "goal": goal_json, "user": {"email": current_user.email}})

def transaction_payload(data):
    amount = parse_safe_float(data.get("amount")); tx_type = str(data.get("type", "")).lower()
    category = str(data.get("category", "")).strip(); tx_date = str(data.get("date", data.get("transaction_date", "")))
    note = str(data.get("note", data.get("description", ""))).strip(); mode = str(data.get("mode", data.get("payment_mode", "Cash"))).strip()
    if amount is None or not 0 < amount <= 100000000 or tx_type not in ("income", "expense"): raise ValueError("Enter a valid type and amount.")
    if not category or len(category) > 60 or len(note) > 500 or not DATE_PATTERN.fullmatch(tx_date): raise ValueError("Check the category, date, and description.")
    if mode not in ("Cash", "Card", "Bank"): raise ValueError("Choose a valid payment mode.")
    try: parsed_date = date.fromisoformat(tx_date)
    except ValueError as exc: raise ValueError("Enter a valid date.") from exc
    return {"type": tx_type, "category": category, "amount": round(amount, 2), "transaction_date": parsed_date, "payment_mode": mode, "description": note}

def transaction_json(tx):
    return {"id": tx.id, "type": tx.type, "category": tx.category, "amount": float(tx.amount), "transaction_date": tx.transaction_date.isoformat(), "payment_mode": tx.payment_mode, "description": tx.description}

@app.route("/api/transactions", methods=["POST"])
@login_required
def create_transaction():
    try: payload = transaction_payload(request.get_json(silent=True) or {})
    except ValueError as exc: return jsonify({"error": str(exc)}), 400
    tx = Transaction(user_id=str(current_user.id), **payload)
    db.session.add(tx); db.session.flush()
    result = transaction_json(tx)
    db.session.commit()
    return jsonify(result), 201

@app.route("/api/transactions/<tx_id>", methods=["PATCH", "DELETE"])
@login_required
def modify_transaction(tx_id):
    tx = Transaction.query.filter_by(id=tx_id, user_id=str(current_user.id)).first()
    if not tx: return jsonify({"error": "Transaction not found."}), 404
    if request.method == "DELETE":
        db.session.delete(tx); db.session.commit(); return jsonify({"ok": True})
    try: payload = transaction_payload(request.get_json(silent=True) or {})
    except ValueError as exc: return jsonify({"error": str(exc)}), 400
    for key, value in payload.items(): setattr(tx, key, value)
    db.session.flush()
    result = transaction_json(tx)
    db.session.commit()
    return jsonify(result)

@app.route("/api/budget", methods=["PUT"])
@login_required
def put_budget():
    amount = parse_safe_float((request.get_json(silent=True) or {}).get("budget"))
    if amount is None or not 0 <= amount <= 100000000: return jsonify({"error": "Enter a valid budget."}), 400
    today = date.today(); user_id = str(current_user.id)
    budget = MonthlyBudget.query.filter_by(user_id=user_id, month=today.month, year=today.year).first()
    if budget is None: budget = MonthlyBudget(user_id=user_id, month=today.month, year=today.year); db.session.add(budget)
    budget.budget_amount = round(amount, 2); db.session.flush()
    result = float(budget.budget_amount)
    db.session.commit()
    return jsonify({"budget": result})

@app.route("/api/goals", methods=["PUT", "DELETE"])
@login_required
def put_goal():
    user_id = str(current_user.id)
    goal = SavingsGoal.query.filter_by(user_id=user_id).order_by(SavingsGoal.created_at.desc()).first()
    if request.method == "DELETE":
        if goal: db.session.delete(goal); db.session.commit()
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}; name = str(data.get("goal_name", "")).strip(); amount = parse_safe_float(data.get("target_amount"))
    if not name or len(name) > 100 or amount is None or not 0 < amount <= 100000000: return jsonify({"error": "Enter a goal name and valid target."}), 400
    if goal is None: goal = SavingsGoal(user_id=user_id, goal_name=name, target_amount=round(amount, 2)); db.session.add(goal)
    else: goal.goal_name = name; goal.target_amount = round(amount, 2)
    db.session.flush()
    result = {"goal_name": goal.goal_name, "target_amount": float(goal.target_amount), "current_amount": float(goal.current_amount)}
    db.session.commit()
    return jsonify(result)

@app.route("/ask", methods=["POST"])
@login_required
def ask():
    data = request.get_json(silent=True) or {}; message = str(data.get("message", "")).strip()
    if not message or len(message) > 1000: return jsonify({"error": "Enter a short voice request."}), 400
    language = str(data.get("language", "en-IN")); today = date.today().isoformat(); lang_label = "Telugu" if language.startswith("te") else "English"
    if not client:
        parsed = fallback_parse_command(message, today, lang_label)
        if parsed: return jsonify({"reply": parsed[0], "actions": parsed[1], "source": "local"})
        return jsonify({"error": "Gemini is not configured. Add GEMINI_API_KEY to the server environment."}), 503
    rules = ("You are a voice transaction entry assistant, not a finance chatbot. Extract transaction drafts and return JSON {reply, actions}. For clear income or expense requests output add_transaction actions with type, amount, category, date and note. Do not create a transaction if type or amount is uncertain. For questions or anything without a clear transaction, return no actions and ask the user to describe an income or expense. Never return budget actions. Use today's date when omitted. " + f"Reply briefly in {lang_label}.")
    try:
        response = client.models.generate_content(model=GEMINI_MODEL, contents=message, config=types.GenerateContentConfig(system_instruction=rules, response_mime_type="application/json"))
        parsed = json.loads(response.text or "{}"); actions = [a for a in extract_actions_from_payload(parsed, today) if a.get("type") == "add_transaction"]
        return jsonify({"reply": str(parsed.get("reply", "Review the suggested transaction.")), "actions": actions, "source": "ai"})
    except Exception:
        parsed = fallback_parse_command(message, today, lang_label)
        if parsed: return jsonify({"reply": parsed[0], "actions": parsed[1], "source": "local"})
        return jsonify({"error": "I could not identify a certain transaction. Please try again."}), 422

with app.app_context():
    if db.engine.dialect.name == "sqlite": db.create_all()

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 5000)), debug=os.getenv("FLASK_DEBUG", "0").lower() in ("1", "true", "yes"))
