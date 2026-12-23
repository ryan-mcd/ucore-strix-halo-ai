#!/usr/bin/python3 -I
"""Check exact answers, worker completions and coordinator residency through Bifrost."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'gufo')]
import io_report
import coordinator
import swarm
import verify


SAMPLES = ('110', '210', '211', '212')
FINAL_ERRORS = [1, 2, 5, 9]
SHRINKS = [2, 9, 10]
FIXTURES = HERE.parents[1] / 'examples/requests'


def review(invariant=False):
    criterion = (
        'Identify cases where assigning b decreases the previous end at any step, '
        'even if the final output is correct. Ignore other defects for this check.'
        if invariant else
        'Identify cases where the final returned output differs from the correct output. '
        'Ignore intermediate changes that are repaired before return.')
    return f"""The code below should merge overlapping OR adjacent half-open integer intervals,
discard empty intervals, sort the output and never shrink an interval. Input pairs always have start <= end.
{criterion}
def merge(pairs):
    out = []
    for a,b in sorted(pairs):
        if out and a < out[-1][1]:
            out[-1][1] = b
        else:
            out.append([a,b])
    return out
1 [(3,5),(1,3)]
2 [(2,8),(3,6)]
3 [(1,2),(4,7)]
4 [(1,5),(2,8)]
5 [(2,2)]
6 []
7 [(1,8),(1,8)]
8 [(5,9),(1,3),(2,6)]
9 [(1,4),(2,3),(4,6)]
10 [(1,4),(2,3),(2,7)]
"""


def request_body(case, count, sample, padding):
    """Place orchestration and client instructions outside the workers' source."""
    client = case in ('lookup', 'combined')
    if case == 'lookup':
        task = 'Independently check A (6 times 7 equals 42) and B (8 times 9 equals 72).'
        instruction = ('This is a two-stage independent audit. Your first call must be ai_box_delegate '
                       'with exactly two assignments in parallel, one per check, both for section 1. '
                       'After both reports, call lookup with the prefix from the earlier reply as the '
                       'key if both checks pass, or RED if either fails.')
    else:
        task = review(case == 'invariant')
        instruction = (f'First use ai_box_delegate with exactly {count} independent workers in parallel. '
                       'Assign each a distinct subset, covering all ten cases. Verify their results. ')
        if client:
            instruction += ('After both reports call lookup. Use the prefix from the earlier reply '
                            'followed by the IDs with incorrect final outputs in ascending order, '
                            'without separators, as the key.')
        else:
            instruction += 'Return only the requested case IDs as a JSON array in ascending order.'
    if client:
        instruction += ' After lookup, reply with only the returned label.'
    messages = [dict(role='system', content=instruction)]
    body = dict(messages=messages)
    if client:
        fixture = json.loads((FIXTURES / 'swarm-tool.json').read_text())
        body.update(tools=fixture['tools'], tool_choice='auto')
        history = f'Trial {sample}. The prefix is MAPLE. Ignore filler.\n' + ' apple' * padding
        messages.extend([dict(role='user', content='What is the prefix?'),
                         dict(role='assistant', content=history)])
    elif padding:
        messages[0]['content'] += f'\nTrial {sample}. Ignore filler.\n' + ' apple' * padding
    messages.append(dict(role='user', content=task))
    return body


def check_tool(client, body, message, finish, expected):
    calls = message.get('tool_calls', [])
    call = calls[0] if len(calls) == 1 else {}
    fn = call.get('function', {})
    checks = dict(single_call=finish == 'tool_calls' and len(calls) == 1,
                  after_batch=call.get('id', '').startswith(coordinator.AFTER_BATCH),
                  lookup=fn.get('name') == 'lookup',
                  exact_args=json.loads(fn.get('arguments', '{}')) == {'key': expected})
    if not all(checks.values()):
        return checks
    # Act as the client. Replay its structured result with the actual call ID.
    fixture = json.loads((FIXTURES / 'swarm-tool-result.json').read_text())
    result = dict(fixture['messages'][-1], tool_call_id=call['id'])
    replay = dict(body, stream=False, messages=[*body['messages'], dict(role='assistant', **message), result])
    del replay['stream_options']
    with swarm.exchange(client, replay, 620) as response:
        followup = json.load(response)['choices'][0]
    checks.update(stopped=followup['finish_reason'] == 'stop',
                  exact_label=(followup['message'].get('content') or '').strip() == 'COBALT57',
                  no_extra_calls=not followup['message'].get('tool_calls'))
    return checks


def check(group, padding=0, sample='', case='review'):
    client_tool = case in ('lookup', 'combined')
    muse = group == 'muse'
    worker = swarm.MUSE_WORKER if muse else swarm.WORKER
    count = min(4 if muse else 10, swarm.worker_limit(worker))
    if not count or (client_tool and count < 2):
        raise ValueError('Worker group is not configured')
    cfg = Path.home() / '.config/ai-box'
    client = (cfg / 'bifrost/client-key').read_text().strip()
    models = json.loads((cfg / 'llama-swap/config.json').read_text())['models']
    ports = {model: 10001 + i for i, model in enumerate(sorted(models))}
    router = subprocess.check_output(['podman', 'inspect', '--format={{.State.Pid}}',
                                      'ai-box-llama-swap'], text=True).strip()
    for model in (swarm.PLANNER, worker):
        answer, _ = swarm.complete(swarm.client_key(), model, 'Calculate 17 plus 25. Return only the number.',
                                   swarm.WORKER_OUTPUT)
        if '42' not in answer:
            raise ValueError('Warmup failed')
    name = 'ai-box-gufo-' + swarm.NEMO
    pid = io_report.engine(name)['pid']

    def finished():
        port = ports[swarm.MUSE_ID if muse else swarm.WORKER_ID]
        lines = verify.engine_request(router, port, '/metrics').decode().splitlines()
        return sum(int(float(line.split()[-1])) for line in lines
                   if 'request_success_total{' in line and 'reason="stop"' in line
                   and not line.startswith('#'))

    def counters():
        return verify.metrics(router, ports[swarm.NEMO])

    before, initial = finished(), counters()
    route = 'local-swarm/nemochonk-muse-swarm' if muse else 'local-swarm/nemochonk-swarm'
    body = dict(model=route, temperature=0, reasoning_effort=swarm.REASONING,
                max_tokens=swarm.COORDINATOR_OUTPUT, stream=True, stream_options=dict(include_usage=True))
    if client_tool:
        count = 2
    body.update(request_body(case, count, sample, padding))
    start = time.monotonic()
    visible = []

    def emit(text):
        if text.strip() and not visible:
            visible.append(time.monotonic() - start)

    with swarm.exchange(client, body, swarm.OSMOS_DEADLINE + 60 if muse else 620) as response:
        message, finish, usage = coordinator.read_reply(response, emit)
    elapsed = time.monotonic() - start
    final = counters()

    def delta(name):
        return final[name] - initial[name]

    checks = {}
    if client_tool:
        expected = 'MAPLE' if case == 'lookup' else 'MAPLE1259'
        checks = check_tool(client, body, message, finish, expected)
        correct = all(checks.values())
    else:
        expected = SHRINKS if case == 'invariant' else FINAL_ERRORS
        try:
            correct = finish == 'stop' and json.loads(message['content']) == expected
        except (TypeError, ValueError):
            correct = False
    workers = finished() - before
    mtp = delta('llamacpp:spec_decode_num_accepted_tokens_total')
    calls = int(delta('gufo_request_prompt_tokens_count'))
    resident = pid == io_report.engine(name)['pid']
    print(json.dumps(dict(model=route, case=case, correct=correct, completed_workers=workers, resident=resident,
                          sample=sample, padding=padding, client_tool=client_tool, tool_checks=checks,
                          coordinator_calls=calls,
                          coordinator_input=int(delta('gufo_request_prompt_tokens_sum')),
                          coordinator_output=int(delta('gufo_request_generation_tokens_sum')),
                          cached=int(delta('gufo_prefix_cache_hits_total')),
                          prefill_s=round(delta('gufo_request_prefill_time_seconds_sum'), 3),
                          accepted_mtp=mtp, first_visible_s=round(visible[0], 3) if visible else None,
                          seconds=round(elapsed, 3), input_tokens=usage['prompt_tokens'],
                          output_tokens=usage['completion_tokens'], truncated=finish == 'length')), flush=True)
    if not correct or workers != count or calls != 2 or not resident or mtp <= 0:
        raise ValueError('Delegation check failed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=['qwen4', 'muse'], required=True)
    parser.add_argument('--padding', type=int, default=0, help='Extra coordinator-only filler words')
    parser.add_argument('--sample', default='', help='Distinct trial ID when using padding')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--client-tool', dest='case', action='store_const', const='lookup')
    mode.add_argument('--combined', dest='case', action='store_const', const='combined')
    mode.add_argument('--invariant', dest='case', action='store_const', const='invariant')
    mode.add_argument('--regressions', action='store_true', help='Run the four 16K client replay trials')
    args = parser.parse_args()
    if args.regressions:
        if args.sample or args.padding:
            parser.error('Regression trials set their own sample IDs and padding')
        failed = []
        for sample in SAMPLES:
            try:
                check(args.engine, 16000, sample, 'lookup')
            except ValueError:
                failed.append(sample)
        if failed:
            sys.exit('Failed trials: ' + ', '.join(failed))
    else:
        if not 0 <= args.padding <= 1_000_000 or (args.padding and not args.sample):
            parser.error('Use 0–1000000 padding words and supply --sample with nonzero padding')
        check(args.engine, args.padding, args.sample, args.case or 'review')
