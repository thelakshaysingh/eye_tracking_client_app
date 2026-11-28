CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL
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
    results TEXT
);

-- Seed initial admin user
INSERT OR IGNORE INTO users (username, password) VALUES ('admin', 'admin');