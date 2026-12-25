"""Bounded, numeric swarm telemetry. Never retain message bodies or tool arguments."""
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from html import escape
from threading import Lock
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
        workers = [c for c in row['calls'] if c['section'] is not None]
        row.update(usage=aggregate(row['calls']), assigned=len(workers),
                   completed=sum(c['status'] in ('done', 'length') for c in workers))
        return row


class History:
    def __init__(self):
        self.lock = Lock()
        self.requests = deque(maxlen=100)

    def add(self, trace):
        with self.lock:
            self.requests.appendleft(trace)

    def snapshot(self):
        with self.lock:
            return [r.snapshot() for r in self.requests]


def dashboard(rows):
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
<h1>Swarm activity</h1><p>Last 100 requests in memory · Refreshes every 5 seconds ·
<a href="/activity.json">JSON</a></p>''']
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
