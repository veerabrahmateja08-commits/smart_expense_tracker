from datetime import date, timedelta
import json
import os
import re
import smtplib
import uuid
import secrets
from datetime import datetime, timezone
from email.message import EmailMessage

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, url_for, session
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
    if db.engine.dialect.name == "postgresql":
        user_id = str(current_user.id) if current_user.is_authenticated else ""
        db.session.execute(text("select set_config('app.user_id', :user_id, true)"), {"user_id": user_id})


def csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token

# Gemini AI setup
API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
client = genai.Client(api_key=API_KEY) if API_KEY else None


DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AMOUNT_PATTERN = re.compile(
    r"(?:₹|rs\.?|inr)?\s*(\d+(?:,\d+)+|\d+)(?:\.(\d{1,2}))?\s*(?:rupees?|rs\.?|inr|/-|రూపాయలు|రూ\.?)?",
    re.IGNORECASE,
)

INCOME_KEYWORDS = (
    "salary", "received", "earned", "income", "got", "credit", "credited",
    "bonus", "freelance", "profit", "refund", "pocket money",
    "జీతం", "వచ్చింది", "వచ్చాయి", "ఆదాయం", "సంపాదించా", "బోనస్",
)

EXPENSE_KEYWORDS = (
    "spent", "spend", "paid", "pay", "bought", "buy", "purchase", "purchased",
    "cost", "expense", "bill", "recharge", "rent", "ate", "ordered",
    "ఖర్చు", "కట్టాను", "కొన్నాను", "ఇచ్చాను", "పెట్టాను", "చేశాను",
)

BUDGET_KEYWORDS = ("budget", "బడ్జెట్")

QUESTION_KEYWORDS = (
    "how much", "what is", "what's", "show", "tell me", "summary", "balance",
    "total", "analyze", "analysis", "report", "advice", "suggest", "tip",
    "how many", "remaining", "left", "ఎంత", "చెప్పు", "చూపించు", "మిగిలింది",
)

CATEGORY_KEYWORDS = (
    ("Salary", ("salary", "paycheck", "wage", "bonus", "జీతం")),
    ("Business", ("business", "profit", "client", "sale", "sales", "freelance", "వ్యాపారం")),
    ("Food", (
        "food", "lunch", "dinner", "breakfast", "snack", "snacks", "tea", "coffee",
        "biryani", "pizza", "burger", "groceries", "grocery", "vegetables", "milk",
        "fruits", "restaurant", "hotel", "zomato", "swiggy", "meal", "rice", "tiffin",
        "భోజన", "టిఫిన్", "టీ", "కాఫీ", "కూరగాయ", "పాలు", "కిరాణా", "పండ్లు",
    )),
    ("Travel", (
        "travel", "bus", "train", "auto", "cab", "taxi", "uber", "ola", "rapido",
        "petrol", "diesel", "fuel", "flight", "metro", "ticket", "fare", "trip",
        "బస్సు", "ఆటో", "రైలు", "పెట్రోల్", "డీజిల్", "ప్రయాణ", "టికెట్",
    )),
    ("Bills", (
        "bill", "bills", "electricity", "current", "power", "water", "internet",
        "wifi", "broadband", "recharge", "mobile bill", "gas", "rent", "emi",
        "subscription", "netflix", "spotify",
        "బిల్లు", "కరెంట్", "అద్దె", "రీఛార్జ్", "గ్యాస్", "నీళ్లు",
    )),
    ("Medical", (
        "medical", "medicine", "medicines", "doctor", "hospital", "pharmacy",
        "tablet", "tablets", "clinic", "health", "checkup", "test",
        "మందు", "డాక్టర్", "హాస్పిటల్", "ఆస్పత్రి",
    )),
    ("Education", (
        "education", "school", "college", "book", "books", "fee", "fees",
        "course", "tuition", "class", "pen", "notebook", "exam",
        "చదువు", "ఫీజు", "పుస్తక", "కాలేజీ",
    )),
    ("Shopping", (
        "shopping", "clothes", "shirt", "pant", "dress", "saree", "shoes",
        "amazon", "flipkart", "myntra", "phone", "laptop", "watch", "bag", "gift",
        "షాపింగ్", "బట్టల", "బట్టలు", "ఫోన్", "బహుమతి",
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
        return f"\u20b9{int(amount):,}"
    return f"\u20b9{amount:,.2f}"


def normalize_action(raw_action, today):
    if not isinstance(raw_action, dict):
        return None

    action_type = str(raw_action.get("type", "")).strip().lower()

    if action_type == "add_transaction" or action_type in ("income", "expense"):
        # Support both nested {"type": "add_transaction", "transaction": {...}}
        # and flat {"type": "add_transaction", "amount": ..., "category": ...}
        if isinstance(raw_action.get("transaction"), dict):
            tx = raw_action["transaction"]
            tx_type = str(tx.get("type", "expense")).strip().lower()
        else:
            tx = raw_action
            raw_tx_type = (
                tx.get("transaction_type")
                or tx.get("tx_type")
                or tx.get("kind")
                or (action_type if action_type in ("income", "expense") else "")
            )
            tx_type = str(raw_tx_type or "").strip().lower()
            if tx_type not in ("income", "expense"):
                hint_text = f"{tx.get('category', '')} {tx.get('note', '')} {tx.get('description', '')}".lower()
                tx_type = "income" if any(k in hint_text for k in INCOME_KEYWORDS) else "expense"

        amt = parse_safe_float(tx.get("amount"))
        if amt is None or amt <= 0:
            return None

        if tx_type not in ("income", "expense"):
            tx_type = "expense"

        category = str(tx.get("category", "Other")).strip() or "Other"
        note = str(tx.get("note", tx.get("description", ""))).strip()
        raw_date = str(tx.get("date", tx.get("transaction_date", ""))).strip()
        if raw_date.lower() in ("today", "ఈరోజు", "నేడు"):
            tx_date = today
        elif raw_date.lower() in ("yesterday", "నిన్న"):
            tx_date = resolve_spoken_date("yesterday", today)
        else:
            tx_date = safe_date(raw_date, today)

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
    if "yesterday" in text_lower or "నిన్న" in text_lower:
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
                f"నెలవారీ బడ్జెట్ {format_inr(amt)} గా సెట్ చేయబడింది."
                if lang_label == "Telugu"
                else f"Monthly budget set to {format_inr(amt)}."
            )
            return reply, [{"type": "set_budget", "budget": amt}]

    if has_question and not (has_income or has_expense):
        return None

    clauses = [
        c.strip()
        for c in re.split(r"\s+(?:and|మరియు)\s+|(?<!\d),|,(?!\d)|;", text, flags=re.IGNORECASE)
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

        if not (c_income or c_expense or has_income or has_expense or category != "Other"):
            continue

        if c_income or (has_income and not c_expense):
            tx_type = "income"
            if category == "Other":
                category = "Salary" if "salary" in clause_lower or "జీతం" in clause_lower else "Other"
        else:
            tx_type = "expense"

        tx_date = (
            resolve_spoken_date(clause_lower, today)
            if (
                "yesterday" in clause_lower
                or "నిన్న" in clause_lower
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
        reply = f"డ్రాఫ్ట్ సిద్ధంగా ఉంది: {joined}. సమీక్షించి Add Transaction నొక్కండి."
    else:
        reply = f"Draft ready: {joined}. Review and click Add Transaction to save."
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
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("csrf_token", "")
        supplied = request.headers.get("X-CSRF-Token", "")
        if not expected or not secrets.compare_digest(expected, supplied):
            return jsonify({"error": "Your session token expired. Refresh the page and try again."}), 403
    set_database_user_scope()

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/api/auth/me")
def auth_me():
    if not current_user.is_authenticated: return jsonify({"authenticated": False, "csrf_token": csrf_token()})
    return jsonify({"authenticated": True, "csrf_token": csrf_token(), "user": {"email": current_user.email}})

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
    session["csrf_token"] = secrets.token_urlsafe(32)
    set_database_user_scope()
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
    session["csrf_token"] = secrets.token_urlsafe(32)
    set_database_user_scope()
    return jsonify({"ok": True, "user": {"email": user.email}})

@app.route("/api/auth/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session["csrf_token"] = secrets.token_urlsafe(32)
    set_database_user_scope()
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
    session["csrf_token"] = secrets.token_urlsafe(32)
    set_database_user_scope()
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
    tx_json = [transaction_json(tx) for tx in transactions]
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
    return {
        "id": tx.id,
        "type": tx.type,
        "category": tx.category,
        "amount": float(tx.amount),
        "transaction_date": tx.transaction_date.isoformat(),
        "payment_mode": tx.payment_mode,
        "description": tx.description,
        "created_at": tx.created_at.isoformat() if tx.created_at else "",
    }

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

def local_assistant_reply(message, today, user_id):
    lower = message.lower()
    today_date = date.fromisoformat(today)
    month_start = today_date.replace(day=1)
    if "previous month" in lower or "last month" in lower or "past month" in lower:
        month_end = month_start - timedelta(days=1)
        month_start = month_end.replace(day=1)
        period_label = month_start.strftime("%B %Y")
        period_transactions = [
            tx for tx in Transaction.query.filter_by(user_id=user_id).all()
            if month_start <= tx.transaction_date <= month_end
        ]
    elif "this month" in lower or "current month" in lower or "monthly" in lower:
        period_label = "this month"
        period_transactions = [
            tx for tx in Transaction.query.filter_by(user_id=user_id).all()
            if month_start <= tx.transaction_date <= today_date
        ]
    else:
        period_label = "all recorded time"
        period_transactions = Transaction.query.filter_by(user_id=user_id).all()

    if any(word in lower for word in ("category", "most", "highest", "largest")) and any(word in lower for word in ("spend", "expense", "cost", "category")):
        totals = {}
        for tx in period_transactions:
            if tx.type == "expense":
                totals[tx.category] = totals.get(tx.category, 0) + float(tx.amount)
        if not totals:
            return f"There are no recorded expenses for {period_label}."
        category, amount = max(totals.items(), key=lambda item: item[1])
        return f"Your highest expense category for {period_label} is {category}, at {format_inr(amount)}."

    if "balance" in lower or "left over" in lower or "leftover" in lower:
        income = sum(float(tx.amount) for tx in period_transactions if tx.type == "income")
        expenses = sum(float(tx.amount) for tx in period_transactions if tx.type == "expense")
        return f"Your recorded balance for {period_label} is {format_inr(income - expenses)}."

    if "income" in lower or "earned" in lower or "salary" in lower:
        total = sum(float(tx.amount) for tx in period_transactions if tx.type == "income")
        return f"Your recorded income for {period_label} is {format_inr(total)}."

    if any(word in lower for word in ("spend", "spent", "expense", "expenses", "cost")):
        total = sum(float(tx.amount) for tx in period_transactions if tx.type == "expense")
        return f"Your recorded expenses for {period_label} total {format_inr(total)}."

    return "I can record an income or expense, or answer questions about spending, income, balance, and categories."


@app.route("/ask", methods=["POST"])
@login_required
def ask():
    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()
    if not message or len(message) > 1000:
        return jsonify({"error": "Enter a short voice request."}), 400

    today = safe_date(data.get("today"), date.today().isoformat())
    language = str(data.get("language", "en-IN"))
    lang_label = "Telugu" if language.startswith("te") else "English"
    user_id = str(current_user.id)

    user_txs = (
        Transaction.query.filter_by(user_id=user_id)
        .order_by(Transaction.transaction_date.desc(), Transaction.created_at.desc())
        .all()
    )
    today_date = date.fromisoformat(today)
    budget_row = MonthlyBudget.query.filter_by(
        user_id=user_id, month=today_date.month, year=today_date.year
    ).first()
    budget_num = float(budget_row.budget_amount) if budget_row else 0.0

    if not client:
        parsed = fallback_parse_command(message, today, lang_label)
        if parsed:
            actions = [a for a in parsed[1] if a.get("type") == "add_transaction"]
            if actions:
                return jsonify({"reply": parsed[0], "actions": actions, "source": "local"})
        return jsonify({"reply": local_assistant_reply(message, today, user_id), "actions": [], "source": "local"})

    tx_dicts = [transaction_json(tx) for tx in user_txs]
    context = build_financial_context(tx_dicts, budget_num, today, lang_label)

    rules = (
        "You are Smart Expense Tracker AI, a concise personal finance voice assistant "
        "using Indian Rupees (INR). Reply briefly (1-2 short sentences) suitable for reading aloud "
        f"in {lang_label}.\n"
        "Always return a valid JSON object matching this EXACT schema:\n"
        '{"reply": "string", "actions": [{"type": "add_transaction", '
        '"transaction": {"type": "expense" or "income", "category": "string", '
        '"amount": positive number, "date": "YYYY-MM-DD", "note": "short description"}}]}\n'
        "Rules:\n"
        "- For clear income or expense requests (e.g. 'Spent 250 on lunch', 'Received 2000 salary'), "
        "include one add_transaction item in 'actions' using the exact nested 'transaction' object above.\n"
        "- Prefer categories: Food, Travel, Shopping, Education, Medical, Bills, Salary, Business, "
        "or a short custom category name if none fit.\n"
        f"- Use today's date '{today}' when no date is specified, and subtract 1 day for yesterday.\n"
        "- Do NOT say 'Added' — instead say 'Draft ready for review' because the user reviews before saving.\n"
        "- Do NOT create an action if the type or amount is missing or uncertain.\n"
        "- For questions about spending, income, balance, or budget, set 'actions' to [] and answer "
        "accurately using the provided Context JSON.\n"
        "- Never return budget actions."
    )

    prompt = (
        f"Context JSON:\n{json.dumps(context, ensure_ascii=False)}\n\n"
        f"User request:\n{message}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=rules,
                response_mime_type="application/json",
            ),
        )
        raw_text = (response.text or "").strip()
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()

        parsed = json.loads(raw_text or "{}")
        if not isinstance(parsed, dict):
            parsed = {}
        actions = [
            a for a in extract_actions_from_payload(parsed, today)
            if a.get("type") == "add_transaction"
        ]
        reply = str(parsed.get("reply", "")).strip() or (
            "Draft ready. Review the fields and click Add Transaction to save."
            if actions
            else "I can record an income or expense, or answer questions about your spending."
        )
        return jsonify({"reply": reply, "actions": actions, "source": "ai"})
    except Exception as exc:
        print("AI ERROR:", type(exc).__name__, str(exc))
        parsed = fallback_parse_command(message, today, lang_label)
        if parsed:
            actions = [a for a in parsed[1] if a.get("type") == "add_transaction"]
            if actions:
                return jsonify({"reply": parsed[0], "actions": actions, "source": "local"})
        return jsonify({"reply": local_assistant_reply(message, today, user_id), "actions": [], "source": "local"})

with app.app_context():
    if db.engine.dialect.name == "sqlite": db.create_all()

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 5000)), debug=os.getenv("FLASK_DEBUG", "0").lower() in ("1", "true", "yes"))
