"""Private swarm telemetry. Never retain message bodies or tool arguments."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from html import escape
from threading import Lock
import json
import os
import sqlite3
import stat
import time


def tokens(usage):
    """Copy only the selected counters from an upstream response."""
    result = dict(prompt_tokens=usage['prompt_tokens'], completion_tokens=usage['completion_tokens'],
                  cached_tokens=(usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0),
                  reasoning_tokens=(usage.get('completion_tokens_details') or {}).get('reasoning_tokens', 0))
    if any(type(n) is not int or n < 0 for n in result.values()):
        raise ValueError('Invalid token count')
    return result


def aggregate(calls):
    totals = {key: sum(c.get(key, 0) for c in calls)
              for key in ('prompt_tokens', 'completion_tokens', 'cached_tokens', 'reasoning_tokens')}
    return dict(prompt_tokens=totals['prompt_tokens'], completion_tokens=totals['completion_tokens'],
                total_tokens=totals['prompt_tokens'] + totals['completion_tokens'],
                prompt_tokens_details=dict(cached_tokens=totals['cached_tokens']),
                completion_tokens_details=dict(reasoning_tokens=totals['reasoning_tokens']))


class Trace:
    """One API request including every internal completion, in assignment order."""

    def __init__(self, request_id, route, worker, slots):
        self.lock = Lock()
        self.start = self.phase_start = time.monotonic()
        self.data = dict(id=request_id, route=route, worker=worker, slots=slots, calls=[],
                         started=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                         phase='planning', seconds={}, status='active')

    def _elapsed(self, now):
        self.data['seconds'][self.data['phase']] = round(now - self.phase_start, 3)
        self.data['elapsed'] = round(now - self.start, 3)

    def phase(self, name):
        with self.lock:
            now = time.monotonic()
            self._elapsed(now)
            self.phase_start = now
            self.data['phase'] = name

    def begin(self, model, section=None, images=0):
        with self.lock:
            calls = self.data['calls']
            calls.append(dict(model=model, phase=self.data['phase'], section=section,
                              images=images, status='pending'))
            return len(calls) - 1

    def complete(self, index, counts, seconds, truncated):
        with self.lock:
            self.data['calls'][index].update(counts, seconds=round(seconds, 3),
                                             status='length' if truncated else 'done')

    def finish(self, status):
        with self.lock:
            self._elapsed(time.monotonic())
            self.data['status'] = status
            for call in self.data['calls']:
                if call['status'] == 'pending':
                    call['status'] = 'incomplete'

    def usage(self):
        with self.lock:
            return aggregate(self.data['calls'])

    def snapshot(self):
        with self.lock:
            if self.data['status'] == 'active':
                self._elapsed(time.monotonic())
            row = deepcopy(self.data)
        return metadata(row)


PAGE_SIZE = 100
RETENTION = timedelta(days=30)


def cutoff():
    return (datetime.now(timezone.utc) - RETENTION).isoformat(timespec='seconds')


def metadata(row):
    """Allowlist fields for storage, including when importing older viewer rows."""
    record = {key: row[key] for key in
              ('id', 'route', 'worker', 'slots', 'started', 'phase', 'status', 'elapsed')}
    record['seconds'] = {key: row['seconds'][key] for key in
                         ('planning', 'workers', 'synthesis', 'retry') if key in row['seconds']}
    fields = ('model', 'phase', 'section', 'images', 'status', 'seconds',
              'prompt_tokens', 'completion_tokens', 'cached_tokens', 'reasoning_tokens')
    calls = [{k: call[k] for k in fields if k in call} for call in row['calls']]
    workers = [c for c in calls if c['section'] is not None]
    record.update(calls=calls, usage=aggregate(calls), assigned=len(workers),
                  completed=sum(c['status'] in ('done', 'length') for c in workers))
    return record


class History:
    """One live request in RAM. Only finished metadata goes to SQLite."""

    def __init__(self, path=None):
        self.lock = Lock()
        self.active = None
        if path is not None:
            info = path.parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or path.parent.parent.is_symlink()):
                raise ValueError('Unsafe swarm activity directory')
            for suffix in ('', '-journal', '-shm', '-wal'):
                try:
                    info = path.with_name(path.name + suffix).lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or info.st_mode & 0o077):
                    raise ValueError('Unsafe swarm activity file')
            if not path.exists():
                path.touch(mode=0o600, exist_ok=False)
        self.db = sqlite3.connect(path or ':memory:', check_same_thread=False, timeout=2)
        self.db.execute('PRAGMA temp_store=MEMORY')
        self.db.execute('''CREATE TABLE IF NOT EXISTS requests (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            started TEXT NOT NULL, record TEXT NOT NULL)''')
        self.db.execute('CREATE INDEX IF NOT EXISTS by_start ON requests(started)')
        self.prune()

    def close(self):
        with self.lock:
            self.db.close()

    def prune(self):
        with self.lock, self.db:
            self.db.execute('DELETE FROM requests WHERE started < ?', (cutoff(),))

    def add(self, trace):
        with self.lock:
            self.active = trace

    def save(self, row):
        if row['status'] == 'active' or row['started'] < cutoff():
            return
        record = metadata(row)
        with self.lock, self.db:
            self.db.execute('''INSERT INTO requests(id, started, record) VALUES (?, ?, ?)
                               ON CONFLICT(id) DO NOTHING''',
                            (record['id'], record['started'], json.dumps(record, allow_nan=False)))
            if self.active and self.active.data['id'] == record['id']:
                self.active = None

    def page(self, before=None):
        with self.lock:
            rows = [self.active.snapshot()] if self.active and before is None else []
            records = self.db.execute(
                'SELECT seq, record FROM requests WHERE seq < ? AND started >= ? ORDER BY seq DESC LIMIT ?',
                (before or 2**63 - 1, cutoff(), PAGE_SIZE + 1 - len(rows))).fetchall()
            older = None
            if len(rows) + len(records) > PAGE_SIZE:
                records.pop()
                older = records[-1][0]
            rows.extend(json.loads(record) for _, record in records)
            return rows, older

    def snapshot(self):
        return self.page()[0]


def dashboard(rows, before=None, older=None):
    """Render the same bounded metadata as the JSON endpoint without client scripts."""
    html = ['''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="5">
<title>Swarm activity</title><style>
body{font:16px system-ui;background:#101824;color:#e6eef5;max-width:68rem;margin:auto;padding:2vw}
article{background:#182638;padding:1rem;margin:1rem 0;border-radius:12px;overflow:auto}
h2{font-size:1.1rem;margin:0 0 .4rem}strong,a{color:#73dfc9}small{color:#b5c5da}
table{width:100%;font-size:.88rem;font-variant-numeric:tabular-nums;border-collapse:collapse}
th,td{text-align:right;padding:.4rem;border-bottom:1px solid #32445a;white-space:nowrap}
th:first-child,td:first-child{text-align:left}</style>
<h1>Swarm activity</h1><p>30-day history · 100 requests per page · Refreshes every 5 seconds
''']
    query = f'?before={before}' if before else ''
    html.append(f'<a href="/activity.json{query}">JSON</a> · <a href="/activity">Newest</a>')
    if older:
        html.append(f' · <a href="/activity?before={older}">Older requests</a>')
    html.append('</p>')
    if not rows:
        html.append('<p>Waiting for the first swarm request.</p>')
    for r in rows:
        usage = r['usage']
        status = r['phase'] if r['status'] == 'active' else r['status']
        html.append(f"""<article><h2>{escape(r['route'])} · <strong>{escape(status)}</strong></h2>
<small>{escape(r['started'])} · {escape(r['id'])}</small>
<p>{r['completed']}/{r['assigned']} workers finished · {r['slots']} slots · {r['elapsed']:.2f} s ·
{usage['prompt_tokens']:,} input · {usage['completion_tokens']:,} output · {usage['total_tokens']:,} total</p>""")
        html.append('<p>' + ' · '.join(f'{escape(k)} {v:.2f} s' for k, v in r['seconds'].items()) + '</p>')
        html.append('<table><tr><th>Model</th><th>Phase</th><th>Section</th><th>Images</th>'
                    '<th>Input</th><th>Cached</th><th>Output</th><th>Seconds</th><th>Status</th></tr>')
        for call in r['calls']:
            html.append('<tr>' + ''.join(f'<td>{escape(str(call.get(k) if call.get(k) is not None else "–"))}</td>'
                        for k in ('model', 'phase', 'section', 'images', 'prompt_tokens', 'cached_tokens',
                                  'completion_tokens', 'seconds', 'status')) + '</tr>')
        html.append('</table></article>')
    return ''.join(html).encode()
