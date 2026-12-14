-- SuryaSaathi schema. Portable between Postgres (Supabase) and SQLite (local/tests).
-- Timestamps are ISO-8601 UTC strings ("2026-12-14T09:30:00+00:00"): they sort and
-- compare correctly as text, and the same SQL runs on both engines. JSON is TEXT.
-- At prototype scale (hundreds of leads) this costs nothing; see docs/architecture.md.

CREATE TABLE IF NOT EXISTS leads (
    id TEXT PRIMARY KEY,
    name TEXT,
    channel TEXT NOT NULL,              -- telegram | web
    channel_id TEXT NOT NULL,           -- telegram chat id or web session id
    phone TEXT,
    email TEXT,
    stage TEXT NOT NULL DEFAULT 'new',  -- new|qualifying|qualified|estimate_shared|survey_booked|lost|opted_out
    score INTEGER NOT NULL DEFAULT 0,
    facts TEXT NOT NULL DEFAULT '{}',
    consent INTEGER NOT NULL DEFAULT 0, -- consent to follow-up messages
    consent_at TEXT,
    opted_out_at TEXT,
    bot_muted INTEGER NOT NULL DEFAULT 0,  -- a human has taken over
    synthetic INTEGER NOT NULL DEFAULT 0,
    summary TEXT,
    summary_at TEXT,
    last_inbound_at TEXT,
    last_outbound_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (channel, channel_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES leads(id),
    role TEXT NOT NULL,                 -- user | assistant | system_note | human
    text TEXT NOT NULL,
    trace_id TEXT,
    external_id TEXT UNIQUE,            -- telegram update id: blocks duplicate processing
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_lead ON messages(lead_id, created_at);

CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    kw REAL NOT NULL,
    name TEXT NOT NULL,
    price INTEGER NOT NULL,             -- INR, invented demo data
    panel TEXT,
    inverter TEXT,
    warranty TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    as_of TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subsidies (
    scheme TEXT NOT NULL,               -- central | odisha_topup
    kw_min REAL NOT NULL,               -- applies to systems of at least this size
    amount INTEGER NOT NULL,
    source TEXT,
    as_of TEXT NOT NULL,
    PRIMARY KEY (scheme, kw_min)
);

CREATE TABLE IF NOT EXISTS offers (
    code TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    amount INTEGER NOT NULL,            -- flat INR off, approved by management
    min_kw REAL NOT NULL DEFAULT 0,
    valid_until TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES leads(id),
    slot_at TEXT NOT NULL,
    status TEXT NOT NULL,               -- confirmed | cancelled
    created_at TEXT NOT NULL
);
-- Double-booking guard enforced by the database, not by the model.
CREATE UNIQUE INDEX IF NOT EXISTS uq_bookings_slot ON bookings(slot_at) WHERE status = 'confirmed';

CREATE TABLE IF NOT EXISTS followups (
    id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES leads(id),
    due_at TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- nurture | requested | reminder | human_callback
    channel TEXT NOT NULL,              -- telegram | email | outbox | human
    reason TEXT NOT NULL,
    context TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sending | sent | cancelled | skipped
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_followups_due ON followups(status, due_at);

CREATE TABLE IF NOT EXISTS handoffs (
    id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES leads(id),
    reason TEXT NOT NULL,
    summary TEXT,
    status TEXT NOT NULL DEFAULT 'open',     -- open | taken | closed
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id TEXT PRIMARY KEY,
    trace_id TEXT,
    lead_id TEXT,
    purpose TEXT,                       -- turn | summary | report | followup | eval | judge
    provider TEXT,
    model TEXT,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    latency_ms INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0,          -- shadow cost at paid rates; actual spend is 0
    cached INTEGER DEFAULT 0,
    router TEXT,                      -- why this model was chosen / which were skipped
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS traces (
    trace_id TEXT PRIMARY KEY,
    lead_id TEXT,
    data TEXT NOT NULL,                 -- facts known, tools called, models, firewall verdicts
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    lead_id TEXT,
    type TEXT NOT NULL,
    data TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type, created_at);

CREATE TABLE IF NOT EXISTS kb_chunks (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    text TEXT NOT NULL,
    embedding TEXT                      -- JSON float list; NULL means keyword search only
);

CREATE TABLE IF NOT EXISTS dispositions (
    lead_id TEXT PRIMARY KEY REFERENCES leads(id),
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    report_date TEXT PRIMARY KEY,       -- one report per IST date
    body TEXT NOT NULL,
    data TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flagged (
    id TEXT PRIMARY KEY,
    trace_id TEXT,
    lead_id TEXT,
    transcript TEXT NOT NULL,
    bad_reply TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Free-tier router: per-model usage in the current minute and day (UTC), shared by every process.
CREATE TABLE IF NOT EXISTS quota_usage (
    model_id TEXT NOT NULL,
    win TEXT NOT NULL,                  -- m202612141530 (minute) or d20261214 (day)
    requests INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (model_id, win)
);
