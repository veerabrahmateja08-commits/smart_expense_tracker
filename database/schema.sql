-- Run this once against the PostgreSQL database used by the Flask app.
-- The Flask app sets app.user_id inside each authenticated request transaction.

create table if not exists users (
  id varchar(36) primary key,
  email varchar(320) not null unique,
  password_hash varchar(255) not null,
  created_at timestamptz not null default now()
);

create table if not exists transactions (
  id varchar(36) primary key,
  user_id varchar(36) not null references users(id) on delete cascade,
  type varchar(10) not null check (type in ('income', 'expense')),
  category varchar(60) not null check (char_length(category) between 1 and 60),
  amount numeric(12,2) not null check (amount > 0),
  transaction_date date not null,
  payment_mode varchar(12) not null default 'Cash' check (payment_mode in ('Cash', 'Card', 'Bank')),
  description varchar(500) not null default '',
  created_at timestamptz not null default now()
);
create index if not exists transactions_user_date_idx on transactions(user_id, transaction_date desc);
create index if not exists transactions_user_category_idx on transactions(user_id, category);

create table if not exists monthly_budgets (
  id varchar(36) primary key,
  user_id varchar(36) not null references users(id) on delete cascade,
  month smallint not null check (month between 1 and 12),
  year smallint not null check (year between 2000 and 2200),
  budget_amount numeric(12,2) not null check (budget_amount >= 0),
  created_at timestamptz not null default now(),
  constraint uq_budget_user_month_year unique(user_id, month, year)
);
create index if not exists monthly_budgets_user_idx on monthly_budgets(user_id, year desc, month desc);

create table if not exists savings_goals (
  id varchar(36) primary key,
  user_id varchar(36) not null references users(id) on delete cascade,
  goal_name varchar(100) not null check (char_length(goal_name) between 1 and 100),
  target_amount numeric(12,2) not null check (target_amount > 0),
  current_amount numeric(12,2) not null default 0 check (current_amount >= 0),
  target_date date,
  created_at timestamptz not null default now()
);
create index if not exists savings_goals_user_idx on savings_goals(user_id, created_at desc);

alter table transactions enable row level security;
alter table transactions force row level security;
drop policy if exists transactions_own_user on transactions;
create policy transactions_own_user on transactions for all
  using (user_id = nullif(current_setting('app.user_id', true), ''))
  with check (user_id = nullif(current_setting('app.user_id', true), ''));

alter table monthly_budgets enable row level security;
alter table monthly_budgets force row level security;
drop policy if exists budgets_own_user on monthly_budgets;
create policy budgets_own_user on monthly_budgets for all
  using (user_id = nullif(current_setting('app.user_id', true), ''))
  with check (user_id = nullif(current_setting('app.user_id', true), ''));

alter table savings_goals enable row level security;
alter table savings_goals force row level security;
drop policy if exists goals_own_user on savings_goals;
create policy goals_own_user on savings_goals for all
  using (user_id = nullif(current_setting('app.user_id', true), ''))
  with check (user_id = nullif(current_setting('app.user_id', true), ''));
