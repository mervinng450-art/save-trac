-- Skema Database SQLite untuk Personal Expense & Savings Tracker
-- Otomatis dijalankan oleh server.py saat pertama kali start.
-- Nominal disimpan dalam integer sen (rupiah x 100) agar bebas bug pembulatan floating-point.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    username                TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_salt           TEXT    NOT NULL,
    password_hash           TEXT    NOT NULL,
    target_tabungan_cents   INTEGER NOT NULL DEFAULT 0 CHECK (target_tabungan_cents >= 0),
    batas_pengeluaran_cents INTEGER NOT NULL DEFAULT 0 CHECK (batas_pengeluaran_cents >= 0),
    created_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT    PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at  TEXT    NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transactions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    tanggal      TEXT    NOT NULL, -- Format ISO YYYY-MM-DD
    jenis        TEXT    NOT NULL CHECK (jenis IN ('Pemasukan', 'Pengeluaran')),
    kategori     TEXT    NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0 AND amount_cents <= 10000000000000000),
    catatan      TEXT    NOT NULL DEFAULT '-',
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_tx_user_tanggal ON transactions(user_id, tanggal DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_tx_user_jenis ON transactions(user_id, jenis);
CREATE INDEX IF NOT EXISTS idx_tx_user_kategori ON transactions(user_id, kategori COLLATE NOCASE);
