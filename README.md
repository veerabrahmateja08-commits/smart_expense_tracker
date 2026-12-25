# Smart Expense Tracker AI

Private multi-user Flask expense tracker with PostgreSQL storage and optional Gemini voice transaction drafts in English or Telugu. Each registered account sees and manages only its own transactions, monthly budget, and savings goal.

## Run locally

1. Copy `.env.example` to `.env`. Set a long random `FLASK_SECRET_KEY` and your Gemini API key. Local development uses SQLite automatically unless `DATABASE_URL` is set.
2. Install dependencies and start Flask:

   ```powershell
   uv pip install --python .venv\Scripts\python.exe -r requirements.txt
   .venv\Scripts\python.exe main.py
   ```

3. Open `http://127.0.0.1:5000`, then create an account or sign in. The dashboard and finance APIs require authentication.

## Deploy to Render

1. Push the project source to a GitHub repository. `.env` is ignored; do not add it to GitHub.
2. In Render, create a PostgreSQL database and a Python Web Service connected to the repository. Set the build command to `pip install -r requirements.txt`; the included `Procfile` starts Gunicorn.
3. Set the web service's `DATABASE_URL` to the database's **internal connection string**. Generate a private `FLASK_SECRET_KEY`; add `GEMINI_API_KEY` if you want Gemini voice parsing.
4. Run [`database/schema.sql`](database/schema.sql) against the Render database once when creating a new database. It creates the account and finance tables and applies PostgreSQL RLS. For an existing database, review and apply only the needed RLS policy statements; this application change does not drop or recreate tables or delete records.
5. Deploy. Render will show the public `onrender.com` URL in the service page.

Render's free web service can sleep when idle. Its free PostgreSQL database expires after 30 days, after which stored data is inaccessible unless upgraded; choose a persistent database plan before relying on the app for real records. [Render free plan details](https://render.com/docs/free).

The old `expenses.db` is not used or migrated. Browser-local records from the earlier version are not automatically imported; export them before switching if you need them.

## Security

Transactions, budgets, and savings goals are associated with the authenticated account and filtered by its user ID. PostgreSQL RLS adds a second ownership check using the transaction-local `app.user_id` setting. Use a database role that does not have superuser or `BYPASSRLS` privileges. Cookie-authenticated write requests require a session CSRF token, sent by the included browser app. Keep `.env` private and store Render settings in its environment variable page. Password reset email requires the SMTP settings shown in `.env.example`.

Password recovery requires `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM`. Set them as private environment variables to enable reset emails.

Records previously written to the former public shared account are left intact. They are not automatically assigned to a new private account; decide who owns those records before doing any manual data migration.
