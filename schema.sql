CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL  -- bcrypt hash, as in storage.py
);

CREATE TABLE IF NOT EXISTS participants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    gender TEXT NOT NULL,
    age INTEGER NOT NULL,
    va_right TEXT,
    va_left TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS tests (
    test_id TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL,
    headset TEXT,
    eye TEXT,
    started_at TEXT,
    ended_at TEXT,
    outcome TEXT,
    results TEXT,          -- final outcome per trial: "ok skipped - ..."
    device_id TEXT,
    trial_set TEXT,        -- e.g. vfc12-v1 (2 Dec 2026)
    plan TEXT,             -- JSON [{trial, eye, test, kind, trajectoryId}]
    FOREIGN KEY (participant_id) REFERENCES participants (id)
);

-- One row per start of a test (trial), including skips and repeats (same as storage.py).
CREATE TABLE IF NOT EXISTS attempts (
    test_id TEXT NOT NULL,
    trial INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    outcome TEXT NOT NULL,  -- ok | skipped | repeated
    phase TEXT,             -- main | retake
    trajectory_id TEXT,
    duration_ms INTEGER,
    completed_at TEXT NOT NULL,
    PRIMARY KEY (test_id, trial, attempt)
);

-- Trial uploads from the headset (same as relay/uploads.py).
CREATE TABLE IF NOT EXISTS trials (
    test_id TEXT NOT NULL,
    trial INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    participant TEXT,
    device_id TEXT,
    eye_occluded TEXT,
    samples INTEGER NOT NULL,
    valid_percent REAL NOT NULL,
    bytes INTEGER NOT NULL,
    path TEXT NOT NULL,
    received_at TEXT NOT NULL,
    client TEXT,
    test_no INTEGER,        -- 1-12 within the eye
    kind TEXT,              -- smooth | saccadic
    trajectory_id TEXT,
    PRIMARY KEY (test_id, trial, attempt)
);

-- Kept in step with storage.py init_db() and relay/uploads.py. The local server builds its own tables and
-- does not read this file; it is for the (untested) Cloudflare D1 setup in wrangler.toml.
-- No user is seeded here: a plain-text password would not work with bcrypt, and a known default password
-- should not ship. Create the first user with tools/set_password.py (or an equivalent for D1).
