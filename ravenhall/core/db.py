"""Database connection, tables, history and the settings a person can change."""
import base64
import hashlib
import os
import time
from contextlib import contextmanager

from cryptography.fernet import Fernet, InvalidToken
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
  key text PRIMARY KEY, name text NOT NULL, list_url text NOT NULL,
  enabled boolean NOT NULL, can_scan boolean NOT NULL, note text NOT NULL DEFAULT '',
  health text NOT NULL DEFAULT 'not checked', last_error text, last_scan timestamptz);
CREATE TABLE IF NOT EXISTS campaigns(
  id bigserial PRIMARY KEY, source_key text NOT NULL, external_id text NOT NULL,
  url text, title text NOT NULL, state text NOT NULL DEFAULT 'found',
  extra text NOT NULL DEFAULT '', facts jsonb NOT NULL DEFAULT '{}', score int, verdict text, reasons jsonb NOT NULL DEFAULT '[]',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_key, external_id));
CREATE TABLE IF NOT EXISTS briefs(
  id bigserial PRIMARY KEY, campaign_id bigint NOT NULL REFERENCES campaigns ON DELETE CASCADE,
  version int NOT NULL, body text NOT NULL, extra text NOT NULL DEFAULT '', fingerprint text NOT NULL,
  read_by text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(campaign_id, version));
CREATE TABLE IF NOT EXISTS rules(
  id bigserial PRIMARY KEY, brief_id bigint NOT NULL REFERENCES briefs ON DELETE CASCADE,
  key text NOT NULL, label text NOT NULL, value text NOT NULL, checked_by text NOT NULL,
  quote text, status text NOT NULL, question text, answer text, blocking boolean NOT NULL DEFAULT false,
  before text NOT NULL DEFAULT 'clip');
CREATE TABLE IF NOT EXISTS jobs(
  id bigserial PRIMARY KEY, kind text NOT NULL, payload jsonb NOT NULL DEFAULT '{}', dedupe text,
  state text NOT NULL DEFAULT 'queued', attempts int NOT NULL DEFAULT 0, max_attempts int NOT NULL DEFAULT 4,
  run_at timestamptz NOT NULL DEFAULT now(), locked_at timestamptz, error text,
  created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe) WHERE state IN ('queued','running') AND dedupe IS NOT NULL;
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(run_at) WHERE state='queued';
CREATE TABLE IF NOT EXISTS history(
  id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), actor text NOT NULL,
  campaign_id bigint REFERENCES campaigns ON DELETE CASCADE, action text NOT NULL);
CREATE TABLE IF NOT EXISTS ai_usage(
  id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), purpose text NOT NULL, cost_usd numeric NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key text PRIMARY KEY, value jsonb NOT NULL);
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS model text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lane text NOT NULL DEFAULT 'main';
CREATE TABLE IF NOT EXISTS footage(
  id bigserial PRIMARY KEY, campaign_id bigint NOT NULL REFERENCES campaigns ON DELETE CASCADE,
  name text NOT NULL, location text NOT NULL, size bigint NOT NULL, sha256 text, permission text NOT NULL,
  state text NOT NULL DEFAULT 'checking', error text, duration real, language text, heard_to real NOT NULL DEFAULT 0,
  found_by text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(campaign_id, location));
CREATE TABLE IF NOT EXISTS segments(
  footage_id bigint NOT NULL REFERENCES footage ON DELETE CASCADE, start_s real NOT NULL, end_s real NOT NULL,
  words jsonb NOT NULL, PRIMARY KEY(footage_id, start_s));
CREATE TABLE IF NOT EXISTS moments(
  id bigserial PRIMARY KEY, footage_id bigint NOT NULL REFERENCES footage ON DELETE CASCADE,
  start_s real NOT NULL, end_s real NOT NULL, title text NOT NULL, score int NOT NULL, reasons jsonb NOT NULL,
  body text NOT NULL, found_by text NOT NULL, state text NOT NULL DEFAULT 'suggested', preview boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS linked text NOT NULL DEFAULT '';
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS link_checked timestamptz;
CREATE TABLE IF NOT EXISTS downloads(
  id bigserial PRIMARY KEY, campaign_id bigint NOT NULL REFERENCES campaigns ON DELETE CASCADE, url text NOT NULL,
  name text, state text NOT NULL DEFAULT 'waiting', error text, done bigint NOT NULL DEFAULT 0, total bigint,
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(campaign_id, url));
CREATE TABLE IF NOT EXISTS clips(
  id bigserial PRIMARY KEY, moment_id bigint NOT NULL UNIQUE REFERENCES moments ON DELETE CASCADE,
  state text NOT NULL DEFAULT 'making', version int NOT NULL DEFAULT 1, hook text NOT NULL DEFAULT '', caption text,
  layout text NOT NULL DEFAULT 'fit', show_words boolean NOT NULL DEFAULT true, ad_on_screen boolean NOT NULL DEFAULT true,
  trim_start real NOT NULL DEFAULT 0, trim_end real NOT NULL DEFAULT 0, fixes text NOT NULL DEFAULT '',
  said text NOT NULL DEFAULT '', seconds real, checks jsonb NOT NULL DEFAULT '[]', error text,
  created_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS no_post boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS posts(
  id bigserial PRIMARY KEY, clip_id bigint NOT NULL REFERENCES clips ON DELETE RESTRICT, platform text NOT NULL,
  state text NOT NULL DEFAULT 'queued', due_at timestamptz, posted_at timestamptz, submitted_at timestamptz,
  url text UNIQUE, final_text text, reminded int NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(clip_id, platform));
ALTER TABLE posts ADD COLUMN IF NOT EXISTS terms jsonb;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS views bigint;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS views_at timestamptz;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS review text NOT NULL DEFAULT 'waiting';
ALTER TABLE posts ADD COLUMN IF NOT EXISTS review_note text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS view_log(
  post_id bigint NOT NULL REFERENCES posts ON DELETE CASCADE, at timestamptz NOT NULL DEFAULT now(), views bigint NOT NULL, source text NOT NULL);
CREATE TABLE IF NOT EXISTS money(
  id bigserial PRIMARY KEY, kind text NOT NULL, amount numeric(12,2) NOT NULL CHECK (amount > 0), on_date date NOT NULL,
  campaign_id bigint REFERENCES campaigns ON DELETE RESTRICT, post_id bigint REFERENCES posts ON DELETE RESTRICT, note text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE money ADD COLUMN IF NOT EXISTS ref text UNIQUE;
CREATE TABLE IF NOT EXISTS secrets(key text PRIMARY KEY, value text NOT NULL);
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS cr_id text;
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS cr_live boolean NOT NULL DEFAULT false;
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS join_at timestamptz;
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS join_tries int NOT NULL DEFAULT 0;
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS join_note text;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS request_id text;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS sent_at timestamptz;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS auto_error text;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS submit_tries int NOT NULL DEFAULT 0;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS reviewed_at timestamptz;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS flagged boolean NOT NULL DEFAULT false;
"""

DEFAULTS = {
    "paused": False,
    "platforms": ["TikTok", "Instagram", "YouTube", "Facebook"],
    "expected_views": 5000,
    "allow_gambling": False,
    "ai_daily_limit_usd": 2.0,
    "scan_minutes": 60,
    "max_campaigns_per_scan": 25,
    "moments_per_video": 10,
    "auto_clips": 3,
    "posts_per_day": 3,
    "post_gap_hours": 3,
    "post_from": 10,
    "post_to": 22,
    "timezone": "UTC",
    "max_video_gb": 10,
    "max_videos_per_campaign": 20,
    "autopilot_on": False,  # you press Start once everything is connected
    "joins_per_day": 2,
    "max_joined": 5,
    "join_score": 60,
    "max_waiting": 10,
}

SOURCES = [
    ("contentrewards", "Content Rewards", "https://contentrewards.com/c/discover/clipping", True, True,
     "Public campaign pages only."),
    ("vyro", "Vyro", "https://vyro.com/campaigns", False, False,
     "Vyro's terms ban automated collection, so RAVENHALL never reads it. Paste its briefs instead."),
]

_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=8, kwargs={"row_factory": dict_row}, open=True)
    return _pool


def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def tx():
    """One transaction. Everything inside is saved together or not at all."""
    with pool().connection() as conn:
        yield conn


def init():
    """Brings the tables up to date. Another part may already be working, so a clash is simply tried again."""
    for left in range(5, -1, -1):
        try:
            return _init()
        except (errors.DeadlockDetected, errors.LockNotAvailable):
            if not left:
                raise
            time.sleep(1)


def _init():
    now = hashlib.sha256(SCHEMA.encode()).hexdigest()
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(7201)")  # web and worker may start together
        old = c.execute("SELECT to_regclass('settings') t").fetchone()["t"] and c.execute("SELECT value v FROM settings WHERE key='schema'").fetchone()
        if not old or old["v"] != now:  # changing tables needs them to itself, so it is done only when something changed
            c.execute("SET LOCAL lock_timeout='15s'")
            c.execute(SCHEMA)
            note(c, "schema", now)
        for k, v in DEFAULTS.items():
            c.execute("INSERT INTO settings VALUES(%s,%s) ON CONFLICT DO NOTHING", (k, Jsonb(v)))
        for s in SOURCES:
            c.execute("INSERT INTO sources(key,name,list_url,enabled,can_scan,note) VALUES(%s,%s,%s,%s,%s,%s) "
                      "ON CONFLICT DO NOTHING", s)


def settings(c) -> dict:
    return {**DEFAULTS, **{r["key"]: r["value"] for r in c.execute("SELECT * FROM settings")}}


def note(c, key, value):
    """Remembers something about the machine itself, such as when a part was last seen."""
    c.execute("INSERT INTO settings VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, Jsonb(value)))


def set_setting(c, key, value):
    if key not in DEFAULTS:
        raise KeyError(key)
    c.execute("INSERT INTO settings VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, Jsonb(value)))


def secret(c, key):
    """A key from .env, or one saved on the Autopilot page. Never shown or logged."""
    if v := os.environ.get(key):
        return v
    r = c.execute("SELECT value v FROM secrets WHERE key=%s", (key,)).fetchone()
    try:
        return _box().decrypt(r["v"].encode()).decode() if r else ""
    except InvalidToken:  # .env was replaced, so the old keys can't be read any more
        return ""


def _box():
    """Keys are stored scrambled with SECRET_KEY from .env, so a copy of the database alone doesn't reveal them."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"secrets" + config.SECRET_KEY.encode()).digest()))


def set_secret(c, key, value):
    value = _box().encrypt(value.encode()).decode()
    c.execute("INSERT INTO secrets VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def drop_secret(c, key):
    c.execute("DELETE FROM secrets WHERE key=%s", (key,))


def log(c, actor, action, campaign_id=None):
    c.execute("INSERT INTO history(actor,campaign_id,action) VALUES(%s,%s,%s)", (actor, campaign_id, action))
