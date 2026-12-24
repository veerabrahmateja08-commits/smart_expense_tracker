# Smart Expense Tracker AI

Flask dashboard with private email/password accounts, PostgreSQL storage, and Gemini voice transaction drafts in English or Telugu. Transaction, budget, and savings records are scoped to the signed-in account by Flask and PostgreSQL row level security.

## Run locally

1. Copy `.env.example` to `.env`. Set a long random `FLASK_SECRET_KEY` and your Gemini API key. Local development uses SQLite automatically unless `DATABASE_URL` is set.
2. Install dependencies and start Flask:

   ```powershell
   uv pip install --python .venv\Scripts\python.exe -r requirements.txt
   .venv\Scripts\python.exe main.py
   ```

3. Open `http://127.0.0.1:5000`, create an account, then sign in.

## Deploy to Render

1. Push the project source to a GitHub repository. `.env` is ignored; do not add it to GitHub.
2. In Render, create a PostgreSQL database and a Python Web Service connected to the repository. Set the build command to `pip install -r requirements.txt`; the included `Procfile` starts Gunicorn.
3. Set the web service's `DATABASE_URL` to the database's **internal connection string**. Generate a private `FLASK_SECRET_KEY`; add `GEMINI_API_KEY` if you want Gemini voice parsing.
4. Run [`database/schema.sql`](database/schema.sql) against the Render database once. It creates the account and finance tables and applies PostgreSQL RLS.
5. Deploy. Render will show the public `onrender.com` URL in the service page.

Password recovery requires SMTP settings: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM`. Set them as private Render environment variables to enable reset emails.

Render's free web service can sleep when idle. Its free PostgreSQL database expires after 30 days, after which stored data is inaccessible unless upgraded; choose a persistent database plan before relying on the app for real records. [Render free plan details](https://render.com/docs/free).

The old `expenses.db` is not used or migrated. Browser-local records from the earlier version are not automatically imported; export them before switching if you need them.

## Security

Passwords are stored as Werkzeug password hashes. Flask uses an HTTP-only, same-site session cookie. Every record query also filters by the signed-in account, and PostgreSQL RLS enforces the per-request database account scope. The app does not use Supabase or a service-role key. Keep `.env` private and store Render settings in its environment variable page.
