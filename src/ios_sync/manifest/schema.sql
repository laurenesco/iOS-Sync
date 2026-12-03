-- Manifest schema (T04). Executed by Manifest.__init__; every statement is idempotent.
-- Times are ISO-8601 UTC strings. Hashes are lowercase hex SHA-256.

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
    unit_id    TEXT PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('photo', 'video', 'live_photo', 'other')),
    chunk_id   TEXT REFERENCES chunks (chunk_id),
    created_at TEXT NOT NULL
);

-- One row per device file. device_path is POSIX, relative to the device root.
CREATE TABLE IF NOT EXISTS items (
    device_path  TEXT PRIMARY KEY,
    unit_id      TEXT NOT NULL REFERENCES units (unit_id),
    state        TEXT NOT NULL CHECK (state IN (
                     'discovered', 'copying', 'copied', 'verified', 'adopted',
                     'safe_to_delete', 'deleted_confirmed', 'failed')),
    size         INTEGER NOT NULL,
    sha256       TEXT,
    dest_path    TEXT,                 -- absolute Windows path on the laptop
    chunk_id     TEXT REFERENCES chunks (chunk_id),
    flags        TEXT NOT NULL DEFAULT '[]',   -- JSON list of strings
    capture_date TEXT,                 -- camera-local time, ISO-8601 (extra column, not in ItemRow)
    utc_offset_minutes INTEGER,
    date_source  TEXT,
    verify_checks TEXT,                -- JSON dict from the last record_verify
    last_error   TEXT,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_state ON items (state, chunk_id);
CREATE INDEX IF NOT EXISTS idx_items_unit ON items (unit_id);
CREATE INDEX IF NOT EXISTS idx_items_chunk ON items (chunk_id);
CREATE INDEX IF NOT EXISTS idx_items_sha ON items (sha256);

-- Append-only audit log.
CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'  -- JSON
);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;

-- Files already in the adopted archive (from_iphone). Laptop path is absolute.
CREATE TABLE IF NOT EXISTS adopted (
    path   TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    size   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adopted_sha ON adopted (sha256);

-- Defence in depth for CLAUDE.md rule 6: even a raw UPDATE cannot put an item into
-- safe_to_delete unless it was verified (or already safe), and rows are never inserted
-- as safe_to_delete. The Python layer (Manifest.transition) enforces the full table
-- and the Live Photo unit rule on top of this.
CREATE TRIGGER IF NOT EXISTS items_safe_only_from_verified
BEFORE UPDATE OF state ON items
WHEN NEW.state = 'safe_to_delete' AND OLD.state NOT IN ('verified', 'safe_to_delete')
BEGIN
    SELECT RAISE(ABORT, 'safe_to_delete only reachable from verified');
END;

CREATE TRIGGER IF NOT EXISTS items_no_insert_safe
BEFORE INSERT ON items
WHEN NEW.state IN ('safe_to_delete', 'deleted_confirmed')
BEGIN
    SELECT RAISE(ABORT, 'items must not be inserted as safe_to_delete');
END;
