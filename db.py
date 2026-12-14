"""Database SQLite sederhana untuk AffiliatePro."""
import os
import sqlite3
import threading
from contextlib import contextmanager

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
DB_PATH = os.path.join(DATA_DIR, "affiliatepro.db")
VIDEO_DIR = os.path.join(DATA_DIR, "videos")
os.makedirs(VIDEO_DIR, exist_ok=True)

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id TEXT UNIQUE,
    username TEXT,
    display_name TEXT,
    avatar TEXT,
    access_token TEXT,
    refresh_token TEXT,
    expires_at TEXT,
    refresh_expires_at TEXT,
    daily_limit INTEGER DEFAULT 15,
    active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT UNIQUE,
    name TEXT,
    url TEXT,
    image TEXT,
    price REAL,
    sold INTEGER,
    rating REAL,
    reviews INTEGER,
    commission REAL,
    shop_name TEXT,
    shop_url TEXT,
    creators INTEGER,
    ad_status TEXT DEFAULT 'belum',      -- ya / tidak / belum
    ad_source TEXT,                      -- otomatis / manual
    keyword TEXT,
    favorite INTEGER DEFAULT 0,
    note TEXT,
    raw TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_ref INTEGER REFERENCES products(id) ON DELETE CASCADE,
    sold INTEGER,
    price REAL,
    taken_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT,
    original_name TEXT,
    size INTEGER,
    caption TEXT,
    product_ref INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_name TEXT,
    product_link TEXT,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    scheduled_at TEXT,                   -- UTC ISO
    status TEXT DEFAULT 'baru',          -- baru / terjadwal / mengunggah / diproses / di_inbox / terposting / gagal
    publish_id TEXT,
    error TEXT,
    attempts INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    done_at TEXT
);

CREATE TABLE IF NOT EXISTS ads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT UNIQUE,
    title TEXT,
    brand TEXT,
    landing TEXT,
    video TEXT,
    cover TEXT,
    likes INTEGER,
    ctr REAL,                            -- persentil CTR (Top N%), makin kecil makin bagus
    budget TEXT,
    industry TEXT,
    objective TEXT,
    keyword TEXT,
    product_ref INTEGER REFERENCES products(id) ON DELETE SET NULL,
    match_reason TEXT,
    raw TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
    last_seen TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS creators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE,
    nickname TEXT,
    avatar TEXT,
    followers INTEGER,
    total_likes INTEGER,
    video_count INTEGER,
    source TEXT,                          -- manual / dari produk
    source_product INTEGER REFERENCES products(id) ON DELETE SET NULL,
    note TEXT,
    last_scraped TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS creator_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT UNIQUE,
    creator_id INTEGER REFERENCES creators(id) ON DELETE CASCADE,
    caption TEXT,
    posted_at TEXT,
    views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER,
    duration REAL,
    cover TEXT,
    url TEXT,
    hashtags TEXT,
    has_product INTEGER,
    product_ref INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_hint TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS creator_snaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    creator_id INTEGER REFERENCES creators(id) ON DELETE CASCADE,
    followers INTEGER,
    taken_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT,
    message TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def db():
    with _lock:
        conn = connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


MIGRATIONS = [
    "ALTER TABLE products ADD COLUMN ad_last_seen TEXT",
    "ALTER TABLE products ADD COLUMN ad_count INTEGER DEFAULT 0",
    "ALTER TABLE products ADD COLUMN gmv_hint TEXT",
    "ALTER TABLE creator_videos ADD COLUMN is_ad INTEGER DEFAULT 0",
]


def init():
    with db() as c:
        c.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                c.execute(m)
            except sqlite3.OperationalError:
                pass  # kolom sudah ada


DEFAULT_SETTINGS = {
    "apify_token": "",
    "apify_actor": "unseenuser~tiktok-shop-scraper",
    "apify_input": '{"mode": "shop_search", "query": "{keyword}", "region": "ID", "maxItems": 30}',
    "tiktok_client_key": "",
    "tiktok_client_secret": "",
    "base_url": "",
    "post_mode": "inbox",            # inbox = draf (aman), direct = langsung posting
    "default_daily_limit": "15",
    "window_start": "08:00",
    "window_end": "22:00",
    "min_gap_minutes": "20",
    "delete_after_upload": "1",
    "apify_ads_actor": "lergassy~tiktok-top-ads-scraper",
    "apify_ads_input": '{"country": "ID", "period": 7, "keyword": "{keyword}", "maxItems": 100}',
    "apify_creator_actor": "clockworks~tiktok-scraper",
    "apify_creator_input": '{"profiles": ["{username}"], "resultsPerPage": 30, "shouldDownloadVideos": false, "shouldDownloadCovers": false}',
    "apify_affiliate_actor": "george.the.developer~tiktok-shop-affiliate-sales-scraper",
    "apify_affiliate_input": '{"productUrl": "{url}"}',
    "auto_keywords": "serum wajah, sunscreen, parfum, hijab, baju muslim wanita, kaos pria, sepatu, tas wanita, kipas portable, alat dapur, mainan anak, aksesoris hp, makanan ringan, suplemen",
    "auto_discover_daily": "0",
    "auto_refresh": "1",
    "auto_refresh_time": "06:00",
    "last_auto_refresh": "",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "hot_threshold": "100",          # terjual/hari = "Sangat laku"
    "good_threshold": "20",          # terjual/hari = "Laku"
}


def get_setting(key):
    env = os.environ.get(key.upper())
    if env:
        return env
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is not None and row["value"] not in (None, ""):
        return row["value"]
    return DEFAULT_SETTINGS.get(key, "")


def set_setting(key, value):
    with db() as c:
        c.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def log(level, message):
    with db() as c:
        c.execute("INSERT INTO logs(level, message) VALUES(?, ?)", (level, message[:2000]))
        c.execute("DELETE FROM logs WHERE id NOT IN (SELECT id FROM logs ORDER BY id DESC LIMIT 500)")
