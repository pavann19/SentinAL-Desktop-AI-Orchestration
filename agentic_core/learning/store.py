"""Durable learning state, deliberately separate from executable memory."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SEEDS = [
    ('project', 'Speech recognition', 'https://research.google/blog/'),
    ('project', 'Intent routing', 'https://www.sbert.net/'),
    ('project', 'Windows automation', 'https://learn.microsoft.com/en-us/windows/'),
    ('project', 'AI engineering', 'https://ollama.com/blog'),
    ('project', 'Privacy', 'https://www.nist.gov/privacy-framework'),
    ('general', 'Science', 'https://www.nasa.gov/news-release/'),
    ('general', 'Technology', 'https://www.w3.org/blog/feed/'),
    ('general', 'Computing', 'https://www.python.org/blogs/'),
]


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'learning.sqlite3'
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS topics(id TEXT PRIMARY KEY, category TEXT NOT NULL,
                    title TEXT NOT NULL, url TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0,
                    paused INTEGER NOT NULL DEFAULT 0, last_run REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, lane TEXT NOT NULL,
                    topic_id TEXT, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, started REAL, finished REAL, seconds REAL DEFAULT 0,
                    detail TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS findings(id TEXT PRIMARY KEY, topic_id TEXT,
                    url TEXT NOT NULL, retrieved REAL NOT NULL, hash TEXT NOT NULL UNIQUE,
                    excerpt TEXT NOT NULL, summary TEXT NOT NULL, uncertainty TEXT NOT NULL,
                    claims TEXT NOT NULL, conflicts TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS candidates(id TEXT PRIMARY KEY, state TEXT NOT NULL,
                    created REAL NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at REAL NOT NULL,
                    kind TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
                    started REAL NOT NULL, finished REAL, seconds REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS observations(at REAL NOT NULL, cpu REAL NOT NULL,
                    available_bytes INTEGER NOT NULL, idle_seconds REAL NOT NULL);
            ''')
            if not db.execute("SELECT 1 FROM settings WHERE key='seeded'").fetchone():
                for category, title, url in SEEDS:
                    db.execute('INSERT INTO topics(id,category,title,url) VALUES(?,?,?,?)',
                               (uuid.uuid4().hex, category, title, url))
                db.execute("INSERT INTO settings VALUES('seeded','true')")
                db.execute("INSERT OR IGNORE INTO settings VALUES('mode','\"paused\"')")

    @contextmanager
    def db(self):
        with sqlite3.connect(self.path, timeout=15) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA busy_timeout=15000')
            yield db

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, json.dumps(value)))

    def event(self, kind, detail):
        with self.db() as db:
            db.execute('INSERT INTO events(at,kind,detail) VALUES(?,?,?)',
                       (time.time(), kind, str(detail)[:2000]))

    def rows(self, table):
        if table not in {'topics', 'jobs', 'findings', 'candidates', 'events', 'observations'}:
            raise ValueError('unknown table')
        with self.db() as db:
            return [dict(r) for r in db.execute(f'SELECT * FROM {table} ORDER BY rowid DESC LIMIT 200')]

    def recover(self):
        with self.db() as db:
            db.execute('UPDATE runs SET seconds=MIN(600,MAX(0,?-started)),finished=? WHERE finished IS NULL',
                       (time.time(), time.time()))
            db.execute("UPDATE jobs SET state=CASE WHEN attempts<3 THEN 'queued' ELSE 'failed' END, "
                       "detail='interrupted worker recovered' WHERE state='running'")

    def usage(self):
        # Local calendar day, including failed and interrupted attempts.
        with self.db() as db:
            row = db.execute("SELECT COUNT(*),COALESCE(SUM(seconds),0) FROM runs "
                             "WHERE started >= strftime('%s','now','localtime','start of day','utc')").fetchone()
        return {'jobs': row[0], 'seconds': row[1]}

    def next_job(self):
        """One caller under the worker lock; alternate lanes and research categories."""
        with self.db() as db:
            queued = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if queued:
                return dict(queued)
            lane = 'reliability' if self.get('last_lane') == 'research' else 'research'
            topic = None
            if lane == 'research':
                cats = ['project', 'user', 'general']
                start = (cats.index(self.get('last_category', 'general')) + 1) % 3
                for offset in range(3):
                    cat = cats[(start + offset) % 3]
                    topic = db.execute('SELECT * FROM topics WHERE category=? AND paused=0 '
                                       'ORDER BY priority DESC,last_run,id LIMIT 1', (cat,)).fetchone()
                    if topic:
                        self.set('last_category', cat)
                        break
                if not topic:
                    lane = 'reliability'
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO jobs(id,lane,topic_id,state,created) VALUES(?,?,?,?,?)',
                       (ident, lane, topic['id'] if topic else None, 'queued', time.time()))
        self.set('last_lane', lane)
        return next(r for r in self.rows('jobs') if r['id'] == ident)

    def finding(self, topic_id, url, text, result):
        digest = hashlib.sha256(text.encode()).hexdigest()
        claims = result['claims']
        conflicts = []
        for old in self.rows('findings'):
            for a in json.loads(old['claims']):
                for b in claims:
                    if a['subject'].casefold() == b['subject'].casefold() and a['value'].casefold() != b['value'].casefold():
                        conflicts.append(old['id'])
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO findings VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (uuid.uuid4().hex, topic_id, url, time.time(), digest, result['excerpt'],
                        result['summary'], result['uncertainty'], json.dumps(claims), json.dumps(sorted(set(conflicts)))))

    def retrieve(self, query, limit=5):
        def tokens(value):
            return set(re.findall(r'\w+', value.casefold()))
        words = tokens(query) - {'the', 'is', 'are', 'a', 'an', 'about', 'what', 'have', 'you', 'and', 'of', 'to', 'in'}
        rows = self.rows('findings')
        rows.sort(key=lambda r: len(words & tokens(r['summary'] + ' ' + r['excerpt'])), reverse=True)
        return [{**r, 'interpretation': 'source-derived summary; conflicting claims require review'}
                for r in rows if words & tokens(r['summary'] + ' ' + r['excerpt'])][:limit]
