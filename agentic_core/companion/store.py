"""Single-worker durable task, memory and preparation store."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def time_limited(plan):
    """Approvals and requests to open something go stale: nothing opens long after it was asked for."""
    return plan['requires_approval'] or any(action['tool'] == 'open' for action in plan['actions'])


class LeaseLost(RuntimeError):
    """A worker may no longer publish evidence or start another effect."""


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'companion.sqlite3'
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY, config TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, session TEXT NOT NULL,
                    idempotency TEXT NOT NULL, request_hash TEXT NOT NULL, prompt TEXT NOT NULL,
                    plan TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
                    updated REAL NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
                    owner TEXT, lease REAL, cancel INTEGER NOT NULL DEFAULT 0,
                    result TEXT NOT NULL DEFAULT '{}', UNIQUE(workspace,session,idempotency));
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY, job TEXT NOT NULL, at REAL NOT NULL,
                    kind TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS execution_steps(
                    job TEXT NOT NULL, sequence INTEGER NOT NULL, tool TEXT NOT NULL,
                    input_hash TEXT NOT NULL, state TEXT NOT NULL, started REAL NOT NULL,
                    finished REAL, result TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(job,sequence));
                CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state,created);
                CREATE INDEX IF NOT EXISTS events_job ON events(job,id);
                CREATE TABLE IF NOT EXISTS memory(
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, category TEXT NOT NULL,
                    content TEXT NOT NULL, source TEXT NOT NULL, verified INTEGER NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS inbox(
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, source TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, content TEXT NOT NULL,
                    state TEXT NOT NULL, until REAL NOT NULL DEFAULT 0, created REAL NOT NULL,
                    UNIQUE(workspace,source,fingerprint));
                CREATE TABLE IF NOT EXISTS usage(
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, day TEXT NOT NULL,
                    reserved REAL NOT NULL, actual REAL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS pilots(workspace TEXT PRIMARY KEY, started REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS feedback(job TEXT PRIMARY KEY, workspace TEXT NOT NULL,
                    useful INTEGER NOT NULL, at REAL NOT NULL);
            ''')

    @contextmanager
    def db(self):
        # sqlite3's transaction context manager does not close the connection.
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('BEGIN IMMEDIATE')
            yield db

    def workspace(self, ident):
        with self.db() as db:
            row = db.execute('SELECT config FROM workspaces WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise KeyError('Workspace not found')
        return json.loads(row['config'])

    def workspaces(self):
        with self.db() as db:
            return [json.loads(r['config']) for r in db.execute('SELECT config FROM workspaces ORDER BY id')]

    def save_workspace(self, config):
        with self.db() as db:
            db.execute('INSERT INTO workspaces VALUES(?,?) ON CONFLICT(id) DO UPDATE SET config=excluded.config',
                       (config['id'], encode(config)))

    def submit(self, workspace, session, key, prompt, plan, request_hash):
        now = time.time()
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE workspace=? AND session=? AND idempotency=?',
                             (workspace, session, key)).fetchone()
            if row:
                if row['request_hash'] != request_hash:
                    raise ValueError('Idempotency key already used for a different request')
                return self.decode_job(row)
            self.expire_pending(db, now)
            count = db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running','needs_approval')").fetchone()[0]
            if count >= 20:
                raise ValueError('Task queue full')
            if db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] >= 10000:
                raise ValueError('Local task history limit reached; export and review history before adding tasks')
            ident = uuid.uuid4().hex
            state = 'needs_approval' if plan['requires_approval'] else 'queued'
            db.execute('''INSERT INTO jobs(id,workspace,session,idempotency,request_hash,prompt,plan,state,created,updated)
                          VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (ident, workspace, session, key, request_hash, prompt, encode(plan), state, now, now))
            self.event(db, ident, state, 'Task persisted')
        return self.job(ident, workspace, session)

    def existing_request(self, workspace, session, key, request_hash):
        """Retries return the original record even if sources/models are now unavailable."""
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE workspace=? AND session=? AND idempotency=?',
                             (workspace, session, key)).fetchone()
            if row and row['request_hash'] != request_hash:
                raise ValueError('Idempotency key already used for a different request')
            return self.decode_job(row) if row else None

    @staticmethod
    def decode_job(row):
        result = dict(row)
        result['plan'] = json.loads(result['plan'])
        result['result'] = json.loads(result['result'])
        return result

    def job(self, ident, workspace, session):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=? AND workspace=? AND session=?',
                             (ident, workspace, session)).fetchone()
        if row is None:
            raise KeyError('Task not found')
        return self.decode_job(row)

    def jobs(self, workspace, session):
        with self.db() as db:
            return [self.decode_job(row) for row in db.execute(
                'SELECT * FROM jobs WHERE workspace=? AND session=? ORDER BY created DESC LIMIT 50', (workspace, session))]

    @staticmethod
    def event(db, ident, kind, detail):
        db.execute('INSERT INTO events(job,at,kind,detail) VALUES(?,?,?,?)',
                   (ident, time.time(), kind, str(detail)[:4000]))

    def approve(self, ident, workspace, session, plan_hash):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=? AND workspace=? AND session=?',
                             (ident, workspace, session)).fetchone()
            if row is None:
                raise KeyError('Task not found')
            plan = json.loads(row['plan'])
            if row['state'] != 'needs_approval' or plan['hash'] != plan_hash or time.time() >= plan['expires']:
                raise ValueError('Approval invalid, expired, or already used')
            db.execute("UPDATE jobs SET state='queued',updated=? WHERE id=?", (time.time(), ident))
            self.event(db, ident, 'approved', plan_hash)

    @staticmethod
    def expire_pending(db, now):
        for row in db.execute("SELECT id,plan FROM jobs WHERE state IN ('needs_approval','queued')").fetchall():
            plan = json.loads(row['plan'])
            if time_limited(plan) and now >= plan['expires']:
                db.execute("UPDATE jobs SET state='blocked',updated=?,result=? WHERE id=?",
                           (now, encode({'summary': 'This request expired before it ran; ask again.', 'results': [],
                                         'verified': False}), row['id']))
                Store.event(db, row['id'], 'blocked', 'Request expired before dispatch')

    @staticmethod
    def recover_expired(db, now):
        stale = db.execute("SELECT id,result FROM jobs WHERE state='running' AND lease<=?", (now,)).fetchall()
        for row in stale:
            db.execute("UPDATE jobs SET state='needs_review',updated=?,lease=NULL WHERE id=?", (now, row['id']))
            db.execute("UPDATE execution_steps SET state='uncertain',finished=? WHERE job=? AND state='started'",
                       (now, row['id']))
            result = json.loads(row['result'])
            result.update(verified=False, summary='Worker lease expired. Recorded steps are retained; in-flight effects require review. No automatic replay.')
            result['steps'] = [dict(step) for step in db.execute(
                'SELECT sequence,tool,input_hash,state,started,finished FROM execution_steps WHERE job=? ORDER BY sequence',
                (row['id'],))]
            db.execute('UPDATE jobs SET result=? WHERE id=?', (encode(result), row['id']))
            Store.event(db, row['id'], 'needs_review', 'Worker lease expired; effects require reconciliation; no replay')

    def reconcile(self):
        with self.db() as db:
            self.recover_expired(db, time.time())
            self.expire_pending(db, time.time())

    @staticmethod
    def require_owner(db, ident, owner):
        row = db.execute("SELECT * FROM jobs WHERE id=? AND owner=? AND state='running' AND lease>?",
                         (ident, owner, time.time())).fetchone()
        if row is None:
            raise LeaseLost('Worker no longer owns a live task lease')
        return row

    def claim(self, owner, lease_seconds=30):
        now = time.time()
        with self.db() as db:
            # Lease expiry is uncertainty, not permission to repeat effects.
            self.recover_expired(db, now)
            self.expire_pending(db, now)
            if db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
                return None
            row = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET state='running',owner=?,lease=?,attempt=attempt+1,updated=? WHERE id=?",
                       (owner, now + lease_seconds, now, row['id']))
            self.event(db, row['id'], 'running', 'Worker claimed task')
            ident, workspace, session = row['id'], row['workspace'], row['session']
        return self.job(ident, workspace, session)

    def heartbeat(self, ident, owner):
        with self.db() as db:
            now = time.time()
            return db.execute("UPDATE jobs SET lease=? WHERE id=? AND owner=? AND state='running' AND lease>?",
                              (now + 30, ident, owner, now)).rowcount == 1

    def begin_step(self, ident, owner, tool, input_hash):
        with self.db() as db:
            row = self.require_owner(db, ident, owner)
            if row['cancel']:
                raise InterruptedError('Task cancelled before effect dispatch')
            sequence = db.execute('SELECT COALESCE(MAX(sequence),0)+1 FROM execution_steps WHERE job=?',
                                  (ident,)).fetchone()[0]
            db.execute("INSERT INTO execution_steps(job,sequence,tool,input_hash,state,started) VALUES(?,?,?,?,'started',?)",
                       (ident, sequence, tool, input_hash, time.time()))
            self.event(db, ident, 'tool_started', encode({'sequence': sequence, 'tool': tool, 'input_hash': input_hash}))
            return sequence

    def complete_step(self, ident, owner, sequence, result):
        with self.db() as db:
            self.require_owner(db, ident, owner)
            if db.execute("UPDATE execution_steps SET state='recorded',finished=?,result=? WHERE job=? AND sequence=? AND state='started'",
                          (time.time(), encode(result), ident, sequence)).rowcount != 1:
                raise LeaseLost('Step already reconciled or recorded')
            self.event(db, ident, 'tool_finished', encode({'sequence': sequence, 'verified': result.get('verified', False)}))

    def checkpoint(self, ident, owner, results):
        with self.db() as db:
            self.require_owner(db, ident, owner)
            db.execute('UPDATE jobs SET result=?,updated=? WHERE id=?',
                       (encode({'results': results, 'verified': False}), time.time(), ident))

    def steps(self, ident):
        with self.db() as db:
            return [{**dict(row), 'result': json.loads(row['result'])} for row in db.execute(
                'SELECT * FROM execution_steps WHERE job=? ORDER BY sequence', (ident,))]

    def receipt(self, ident, workspace, session):
        from .evidence import make_receipt
        # One transaction supplies the job, receipts and events from the same snapshot.
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=? AND workspace=? AND session=?',
                             (ident, workspace, session)).fetchone()
            if row is None:
                raise KeyError('Task not found')
            steps = [{**dict(step), 'result': json.loads(step['result'])} for step in db.execute(
                'SELECT * FROM execution_steps WHERE job=? ORDER BY sequence', (ident,))]
            events = [dict(event) for event in db.execute(
                'SELECT id,at,kind,detail FROM events WHERE job=? ORDER BY id', (ident,))]
            return make_receipt(self.decode_job(row), steps, events)

    def metrics(self):
        with self.db() as db:
            counts = {row['state']: row['n'] for row in db.execute('SELECT state,COUNT(*) AS n FROM jobs GROUP BY state')}
            oldest = db.execute("SELECT MIN(created) FROM jobs WHERE state='queued'").fetchone()[0]
            uncertain = db.execute("SELECT COUNT(*) FROM execution_steps WHERE state='uncertain'").fetchone()[0]
        return {'tasks_by_state': counts, 'oldest_queued_seconds': max(0, time.time() - oldest) if oldest else 0,
                'uncertain_steps': uncertain, 'queue_capacity': 20, 'history_capacity': 10000}

    def finish(self, ident, owner, state, result):
        if state not in {'completed', 'failed', 'cancelled', 'blocked', 'needs_review'}:
            raise ValueError('Invalid terminal state')
        with self.db() as db:
            row = self.require_owner(db, ident, owner)
            if row['cancel'] and state == 'completed':
                state = 'cancelled'
            result['verified'] = bool(result.get('verified')) and state == 'completed'
            db.execute('UPDATE jobs SET state=?,result=?,updated=?,lease=NULL WHERE id=?',
                       (state, encode(result), time.time(), ident))
            self.event(db, ident, state, result.get('summary', ''))
            # An interrupted in-flight effect is unknown, even if cancellation was requested.
            db.execute("UPDATE execution_steps SET state='uncertain',finished=? WHERE job=? AND state='started'",
                       (time.time(), ident))
            result['steps'] = [dict(step) for step in db.execute(
                'SELECT sequence,tool,input_hash,state,started,finished FROM execution_steps WHERE job=? ORDER BY sequence',
                (ident,))]
            db.execute('UPDATE jobs SET result=? WHERE id=?', (encode(result), ident))
            db.execute('INSERT INTO memory VALUES(?,?,?,?,?,?,?,?)',
                       (uuid.uuid4().hex, row['workspace'], 'task',
                        f"{state}: {result.get('summary', '')}"[:12000], 'job:' + ident,
                        int(bool(result.get('verified')) and state == 'completed'), time.time(), time.time()))

    def cancel(self, ident, workspace, session):
        with self.db() as db:
            row = db.execute('SELECT state,cancel FROM jobs WHERE id=? AND workspace=? AND session=?',
                             (ident, workspace, session)).fetchone()
            if row is None:
                raise KeyError('Task not found')
            if row['cancel'] or row['state'] not in {'queued', 'needs_approval', 'running'}:
                return
            db.execute("UPDATE jobs SET cancel=1,state=CASE WHEN state IN ('queued','needs_approval') THEN 'cancelled' ELSE state END,updated=? WHERE id=?",
                       (time.time(), ident))
            self.event(db, ident, 'cancel_requested', 'User requested stop')

    def cancelled(self, ident):
        with self.db() as db:
            row = db.execute('SELECT cancel FROM jobs WHERE id=?', (ident,)).fetchone()
            return row is None or bool(row[0])

    def remember(self, workspace, category, content, source, verified=False, ident=None):
        if category not in {'preference', 'project', 'document', 'task'} or len(content) > 12000:
            raise ValueError('Invalid memory')
        ident = ident or uuid.uuid4().hex
        now = time.time()
        with self.db() as db:
            row = db.execute('SELECT workspace FROM memory WHERE id=?', (ident,)).fetchone()
            if row and row['workspace'] != workspace:
                raise KeyError('Memory not found')
            db.execute('''INSERT INTO memory VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          content=excluded.content,source=excluded.source,verified=excluded.verified,updated=excluded.updated''',
                       (ident, workspace, category, content, source, int(verified), now, now))
        return ident

    def memories(self, workspace):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM memory WHERE workspace=? ORDER BY updated DESC LIMIT 100', (workspace,))]

    def forget(self, workspace, ident):
        with self.db() as db:
            return db.execute('DELETE FROM memory WHERE workspace=? AND id=?', (workspace, ident)).rowcount

    def forget_source(self, workspace, source):
        with self.db() as db:
            db.execute('DELETE FROM memory WHERE workspace=? AND source=?', (workspace, source))
            db.execute('DELETE FROM inbox WHERE workspace=? AND source=?', (workspace, source))
            for row in db.execute('SELECT * FROM jobs WHERE workspace=?', (workspace,)).fetchall():
                plan = json.loads(row['plan'])
                if any(action['tool'] == 'documents' or any(p['source'] == source for p in action.get('passages', []))
                       for action in plan['actions']):
                    plan['actions'] = []
                    db.execute("UPDATE jobs SET plan=?,result=?,state=CASE WHEN state IN ('queued','running','needs_approval') THEN 'blocked' ELSE state END WHERE id=?",
                               (encode(plan), encode({'summary': 'Selected source removed; derived content cleared.', 'results': []}), row['id']))
                    db.execute('DELETE FROM memory WHERE workspace=? AND source=?', (workspace, 'job:' + row['id']))
                    db.execute("UPDATE events SET detail='Source-derived detail cleared' WHERE job=?", (row['id'],))
                    db.execute("UPDATE execution_steps SET result='{}',state='redacted' WHERE job=?", (row['id'],))

    def start_pilot(self, workspace):
        self.workspace(workspace)
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO pilots VALUES(?,?)', (workspace, time.time()))
        return self.pilot_report(workspace)

    def feedback(self, workspace, session, job, useful):
        self.job(job, workspace, session)
        with self.db() as db:
            if not db.execute('SELECT 1 FROM pilots WHERE workspace=?', (workspace,)).fetchone():
                raise ValueError('Start the opt-in pilot before recording feedback')
            db.execute('INSERT INTO feedback VALUES(?,?,?,?) ON CONFLICT(job) DO UPDATE SET useful=excluded.useful,at=excluded.at',
                       (job, workspace, int(useful), time.time()))

    def pilot_report(self, workspace):
        with self.db() as db:
            pilot = db.execute('SELECT started FROM pilots WHERE workspace=?', (workspace,)).fetchone()
            if not pilot:
                return {'status': 'not_started', 'required_seconds': 604800}
            started = pilot['started']
            jobs = db.execute('SELECT state,created,updated FROM jobs WHERE workspace=? AND created>=?', (workspace, started)).fetchall()
            ratings = db.execute('SELECT useful FROM feedback WHERE workspace=? AND at>=?', (workspace, started)).fetchall()
        elapsed = time.time() - started
        states = {s: sum(j['state'] == s for j in jobs) for s in {j['state'] for j in jobs}}
        durations = sorted(j['updated'] - j['created'] for j in jobs if j['state'] in {'completed', 'failed', 'blocked', 'cancelled', 'needs_review'})
        return {'status': 'elapsed_complete_review_required' if elapsed >= 604800 else 'observing',
                'started': started, 'elapsed_seconds': elapsed, 'required_seconds': 604800,
                'tasks': len(jobs), 'states': states, 'rated': len(ratings), 'useful': sum(r[0] for r in ratings),
                'completion_seconds_p50': durations[len(durations) // 2] if durations else None,
                'completion_seconds_p95': durations[min(len(durations) - 1, int(len(durations) * .95))] if durations else None,
                'limitation': 'Elapsed time alone does not establish daily usage, usefulness or reliability.'}

    def notice(self, workspace, source, fingerprint, content):
        with self.db() as db:
            exists = db.execute('SELECT 1 FROM inbox WHERE workspace=? AND source=? AND fingerprint=?',
                                (workspace, source, fingerprint)).fetchone()
            if not exists and db.execute('SELECT COUNT(*) FROM inbox WHERE workspace=?', (workspace,)).fetchone()[0] >= 1000:
                raise RuntimeError('Preparation inbox storage limit reached')
            db.execute("INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?,'new',0,?)",
                       (uuid.uuid4().hex, workspace, source, fingerprint, content[:4000], time.time()))

    def inbox(self, workspace):
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM inbox WHERE workspace=? AND state!='dismissed' AND until<=? ORDER BY created DESC LIMIT 50",
                (workspace, time.time()))]

    def inbox_action(self, workspace, ident, action):
        if action not in {'dismiss', 'snooze'}:
            raise ValueError('Invalid inbox action')
        with self.db() as db:
            db.execute('UPDATE inbox SET state=?,until=? WHERE workspace=? AND id=?',
                       ('dismissed' if action == 'dismiss' else 'snoozed',
                        0 if action == 'dismiss' else time.time() + 3600, workspace, ident))

    def reserve(self, workspace, amount, budget):
        day = time.strftime('%Y-%m-%d', time.gmtime())
        with self.db() as db:
            used = db.execute('SELECT COALESCE(SUM(COALESCE(actual,reserved)),0) FROM usage WHERE workspace=? AND day=?',
                              (workspace, day)).fetchone()[0]
            if amount <= 0 or used + amount > budget:
                raise PermissionError('Daily cloud spending limit reached or not configured')
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO usage VALUES(?,?,?,?,NULL,?)', (ident, workspace, day, amount, 'Reserved before request'))
            return ident
