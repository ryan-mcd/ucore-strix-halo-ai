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


def review(count):
    return f"""Use ai_box_delegate to split the review among exactly {count} workers in parallel.
Have each independently review a different subset of these cases, covering all ten.
Verify the results. The code below should merge overlapping OR adjacent half-open integer intervals,
discard empty intervals, sort the output and never shrink an interval. Input pairs always have start <= end.
Report only the IDs for which the implementation returns an incorrect result,
as a JSON array of integers in ascending order.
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


def tool_request(sample, padding):
    # Put the long history after the tools in Gufo's template. Only the
    # coordinator sees the old assistant reply and must remember its label.
    history = f'Trial {sample}. The prefix is MAPLE. Ignore filler.\n' + ' apple' * padding
    task = ('This is a two-stage independent audit. Your first call must be ai_box_delegate '
            'with exactly two assignments in parallel, both for section 1. '
            'Worker A checks whether 6 times 7 equals 42. Worker B independently checks '
            'whether 8 times 9 equals 72. Do not call lookup until you have both reviews. '
            'Then call lookup with the prefix from the earlier message as the key if both '
            'checks pass, or RED if either fails. Return only the label from the lookup result.')
    fixture = json.loads((HERE.parents[1] / 'examples/requests/swarm-tool.json').read_text())
    return dict(messages=[dict(role='user', content='What is the prefix?'),
                          dict(role='assistant', content=history), dict(role='user', content=task)],
                tools=fixture['tools'], tool_choice='auto')


def check(group, padding=0, sample='', client_tool=False):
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
        body.update(tool_request(sample, padding))
    else:
        body['messages'] = [dict(role='user', content=review(count))]
    if padding and not client_tool:
        # Keep the extra context on the coordinator. Change the sample ID
        # between runs to prevent cross-trial reuse of the long prefix.
        prefix = f'Trial {sample}. Ignore this filler.\n' + ' apple' * padding
        body['messages'].insert(0, dict(role='system', content=prefix))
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
        calls = message.get('tool_calls', [])
        call = calls[0] if len(calls) == 1 else {}
        fn = call.get('function', {})
        checks = dict(single_call=finish == 'tool_calls' and len(calls) == 1,
                      after_batch=call.get('id', '').startswith(coordinator.AFTER_BATCH),
                      lookup=fn.get('name') == 'lookup',
                      exact_args=json.loads(fn.get('arguments', '{}')) == {'key': 'MAPLE'})
    if client_tool and all(checks.values()):
        # Simulate the client result. No function is executed on the appliance.
        body['messages'].extend([dict(role='assistant', **message),
                                 dict(role='tool', tool_call_id=call['id'], content='COBALT57')])
        body.update(stream=False)
        del body['stream_options']
        with swarm.exchange(client, body, 620) as response:
            followup = json.load(response)['choices'][0]
        checks['replay'] = (followup['finish_reason'] == 'stop'
                            and (followup['message'].get('content') or '').strip() == 'COBALT57'
                            and not followup['message'].get('tool_calls'))
    if client_tool:
        correct = all(checks.values())
    else:
        correct = finish == 'stop' and json.loads(message['content']) == [1, 2, 5, 9]
    workers = finished() - before
    mtp = delta('llamacpp:spec_decode_num_accepted_tokens_total')
    calls = int(delta('gufo_request_prompt_tokens_count'))
    resident = pid == io_report.engine(name)['pid']
    print(json.dumps(dict(model=route, correct=correct, completed_workers=workers, resident=resident,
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
    parser.add_argument('--client-tool', action='store_true', help='Check client tool call and replay')
    args = parser.parse_args()
    if not 0 <= args.padding <= 1_000_000 or (args.padding and not args.sample):
        parser.error('Use 0–1000000 padding words and supply --sample with nonzero padding')
    check(args.engine, args.padding, args.sample, args.client_tool)
