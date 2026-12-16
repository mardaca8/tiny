"""SQLite storage: posts seen in the group, reports extracted from them, geocoding cache."""

import json
import os
import sqlite3
import threading
import time

DB_FILE = os.environ.get("REIDAI_DB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "reidai.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,          -- Facebook post id, or a hash of the text if no link was found
    url TEXT,
    text TEXT NOT NULL,
    seen_at REAL NOT NULL,        -- when it was posted (unix time), or when the scraper first saw it
    processed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY,
    post_id TEXT NOT NULL REFERENCES posts(id),
    kind TEXT NOT NULL,           -- trikojis | reidas | nezymetas | gone
    place TEXT NOT NULL,          -- human-readable place, e.g. "Ukmergės g. / Žalgirio g."
    lat REAL, lon REAL,           -- NULL if it could not be geocoded
    exact INTEGER NOT NULL DEFAULT 0,  -- 1 = intersection or landmark, 0 = somewhere on a street
    seen_at REAL NOT NULL,
    cleared_at REAL,              -- set when a later post says it is gone
    line TEXT                     -- nezymetas: JSON polylines of the street it was seen on
);
CREATE TABLE IF NOT EXISTS geocache (query TEXT PRIMARY KEY, lat REAL, lon REAL, exact INTEGER, at REAL);
"""

_local = threading.local()


def db():
    """One connection per thread (scraper, worker and bot each run in their own)."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_FILE, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        migrate(conn)
        _local.conn = conn
    return conn


def migrate(conn):
    """Bring a database from an older version up to date."""
    if "line" not in {r["name"] for r in conn.execute("PRAGMA table_info(reports)")}:
        conn.execute("ALTER TABLE reports ADD COLUMN line TEXT")
    with conn:
        conn.execute("UPDATE reports SET kind = 'trikojis' WHERE kind = 'radar'")
        conn.execute("UPDATE reports SET kind = 'reidas' WHERE kind = 'police'")


def add_post(post_id, url, text, posted_at=None):
    """Store a post; True if it is new. posted_at: when it was posted, if known; else now."""
    now = time.time()
    with db() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO posts (id, url, text, seen_at) VALUES (?, ?, ?, ?)",
            (post_id, url, text, min(posted_at or now, now)),
        )
        return cur.rowcount == 1


def skip_post(post_id):
    """Mark a post read without reading it (too old to matter)."""
    with db() as c:
        c.execute("UPDATE posts SET processed = 1 WHERE id = ?", (post_id,))


def unprocessed_posts():
    return db().execute("SELECT * FROM posts WHERE processed = 0 ORDER BY seen_at").fetchall()


def save_reports(post, reports):
    """reports: [{kind, place, lat, lon, exact, line}]. Marks the post processed."""
    with db() as c:
        for r in reports:
            c.execute(
                "INSERT INTO reports (post_id, kind, place, lat, lon, exact, seen_at, line) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (post["id"], r["kind"], r["place"], r.get("lat"), r.get("lon"), int(r.get("exact", 0)), post["seen_at"],
                 json.dumps(r["line"]) if r.get("line") else None),
            )
        c.execute("UPDATE posts SET processed = 1 WHERE id = ?", (post["id"],))


def clear_near(lat, lon, radius_m, before):
    """Mark active reports within radius_m of the point, seen before `before`, as gone."""
    from geo import distance_m

    rows = db().execute(
        "SELECT id, lat, lon FROM reports WHERE cleared_at IS NULL AND kind != 'gone' AND lat IS NOT NULL AND seen_at <= ?",
        (before,),
    ).fetchall()
    ids = [r["id"] for r in rows if distance_m(lat, lon, r["lat"], r["lon"]) <= radius_m]
    with db() as c:
        c.executemany("UPDATE reports SET cleared_at = ? WHERE id = ?", [(time.time(), i) for i in ids])
    return len(ids)


def active_reports(hours):
    """Reports from the last `hours`, not cleared, with coordinates, newest first, with their post's url."""
    return db().execute(
        """SELECT r.*, p.url, p.text FROM reports r JOIN posts p ON p.id = r.post_id
           WHERE r.seen_at >= ? AND r.cleared_at IS NULL AND r.kind IN ('trikojis', 'reidas', 'nezymetas') AND r.lat IS NOT NULL
           ORDER BY r.seen_at DESC""",
        (time.time() - hours * 3600,),
    ).fetchall()


def unplaced_reports(hours):
    """Recent reports that could not be put on the map."""
    return db().execute(
        """SELECT r.*, p.url FROM reports r JOIN posts p ON p.id = r.post_id
           WHERE r.seen_at >= ? AND r.cleared_at IS NULL AND r.kind IN ('trikojis', 'reidas', 'nezymetas') AND r.lat IS NULL
           ORDER BY r.seen_at DESC""",
        (time.time() - hours * 3600,),
    ).fetchall()


def prune(keep_hours):
    cutoff = time.time() - keep_hours * 3600
    with db() as c:
        c.execute("DELETE FROM reports WHERE seen_at < ?", (cutoff,))
        # Posts are kept far longer than reports, so an old post near the top of the feed is not
        # mistaken for a new one.
        c.execute("DELETE FROM posts WHERE seen_at < ? AND processed = 1", (time.time() - 30 * 86400,))


def cache_get(query):
    row = db().execute("SELECT lat, lon, exact FROM geocache WHERE query = ?", (query,)).fetchone()
    return (row["lat"], row["lon"], row["exact"]) if row else None


def cache_put(query, lat, lon, exact):
    with db() as c:
        c.execute(
            "INSERT OR REPLACE INTO geocache (query, lat, lon, exact, at) VALUES (?, ?, ?, ?, ?)",
            (query, lat, lon, exact, time.time()),
        )
