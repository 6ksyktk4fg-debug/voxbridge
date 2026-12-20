-- VoxBridge AI — schéma SQLite (idempotent, exécuté à chaque démarrage)
-- settings.tts_speed : ajouté par rapport au schéma de la spec (vitesse choisie par /vitesse).
-- Les bases existantes sont migrées par ALTER TABLE dans app/db.py.
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    tg_id INTEGER UNIQUE,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER PRIMARY KEY,
    source_lang TEXT,
    target_lang TEXT,
    mode TEXT,
    voice TEXT,
    conversation_mode INTEGER,
    conv_lang_a TEXT,
    conv_lang_b TEXT,
    conv_turn TEXT,
    tts_speed REAL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    kind TEXT,
    source_lang TEXT,
    target_lang TEXT,
    transcript TEXT,
    translation TEXT,
    state TEXT,
    audio_id TEXT,
    timings_json TEXT,
    chars_tts INTEGER,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS audios (
    id TEXT PRIMARY KEY,
    job_id TEXT,
    path_mp3 TEXT,
    path_ogg TEXT,
    duration_s REAL,
    bytes INTEGER,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    provider TEXT,
    stage TEXT,
    model TEXT,
    units REAL,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS voice_profiles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    voice_id TEXT,
    name TEXT,
    source TEXT,
    is_default INTEGER,
    created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audios_created ON audios(created_at);
CREATE INDEX IF NOT EXISTS idx_usage_created ON usage(created_at);
