#!/usr/bin/python3 -I
"""Time complete Home Assistant-style tool loops through Bifrost. Synthetic devices only."""
import argparse
import concurrent.futures
import json
import math
from pathlib import Path
import re
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'swarm'))
import coordinator
import swarm

MODEL = 'local-assistant/nemotron-bolt-e4b'
LIVE = 'homeassistant__GetLiveContext'
DIM = 'HassLightSet'
HEAT = 'HassClimateSetTemperature'
ON = 'HassTurnOn'
OFF = 'HassTurnOff'
# name -> (domain, area, live state). Live values are never in the initial prompt.
HOME = {
    'Island Pendants': ('light', 'Kitchen', 'on'),
    'Counter Lights': ('light', 'Kitchen', 'off'),
    'Reading Lamp': ('light', 'Living Room', 'off'),
    'Floor Lamp': ('light', 'Living Room', 'on'),
    'Desk Lamp': ('light', 'Office', 'off'),
    'Desk Fan': ('fan', 'Office', 'off'),
    'Office Temperature': ('sensor', 'Office', '27 °C'),
    'Hall Thermostat': ('climate', 'Hall', '20 °C'),
    'Bedroom Blinds': ('cover', 'Bedroom', 'open'),
    'Bedroom Lamp': ('light', 'Bedroom', 'on'),
    'Kitchen Speaker': ('media_player', 'Kitchen', 'playing'),
    'Coffee Maker': ('switch', 'Kitchen', 'off'),
}
SYSTEM = """You are Assist, a voice assistant for Home Assistant. Give one short spoken reply in English.
Use tools for device actions and live state. If a condition is false, leave the device untouched, call no more tools and explain why.
Always end with a spoken sentence reporting the device and result, even when no action is needed.
Target devices by their exact exposed name. Wait for the result before confirming success.
When asked to change a setting, repeat its new value. Temperatures are Celsius.
Exposed devices (name, domain, area):
""" + '\n'.join(f'{name}, {domain}, {area}' for name, (domain, area, _) in HOME.items())


def tool(name, description, *, required=(), **properties):
    fields = dict(name={'type': 'string', 'description': 'Name of the exposed device'},
                  area={'type': 'string'}, **properties)
    return dict(type='function', function=dict(name=name, description=description, parameters=dict(
        type='object', properties=fields, required=list(required), additionalProperties=False)))


DOMAIN = {'type': 'string'}
TOOLS = [
    tool(LIVE, 'Get current device and sensor states. Check this before conditional actions.', domain=DOMAIN),
    tool(ON, 'Turn on a device or entity', domain=DOMAIN),
    tool(OFF, 'Turn off a device or entity', domain=DOMAIN),
    tool(DIM, 'Set brightness percentage or color of a light',
         brightness=dict(type='integer', minimum=0, maximum=100), color=dict(type='string')),
    tool(HEAT, 'Set the target temperature of a thermostat', temperature=dict(type='number'),
         required=['temperature']),
    tool('HassSetPosition', 'Set a cover position in percent', position=dict(type='integer'),
         required=['position']),
    tool('HassMediaPause', 'Pause playback on a media player'),
    tool('HassMediaUnpause', 'Resume playback on a media player'),
]

# Exact expected calls, in order. Nothing returned by the model is executable.
CASES = {
    'switch': ('Turn off the Island Pendants.', [(OFF, 'Island Pendants', {})], ('off',)),
    'dim': ('Dim the Reading Lamp to 35 percent.', [(DIM, 'Reading Lamp', {'brightness': 35})], ('35',)),
    'thermostat': ('Set the Hall Thermostat to 21.5 degrees.',
                   [(HEAT, 'Hall Thermostat', {'temperature': 21.5})], ('21.5',)),
    'state': ('What is the temperature in the office?', [(LIVE, 'Office Temperature', {})], ('27',)),
    'conditional': ('If the office is above 25 degrees, turn on the Desk Fan.',
                    [(LIVE, 'Office Temperature', {}), (ON, 'Desk Fan', {})], ('on',)),
    'no_action': ('Turn on the Desk Fan only if the office is above 30 degrees.',
                  [(LIVE, 'Office Temperature', {})], ('27', 'off', 'below', 'not', 'unchanged')),
    'two_devices': ('Turn off the Floor Lamp, then turn on the Coffee Maker.',
                    [(OFF, 'Floor Lamp', {}), (ON, 'Coffee Maker', {})], ('coffee',)),
}


def result_for(call, expected):
    fn = call['function']
    args = json.loads(fn['arguments'])
    intent, target, settings = expected
    if not isinstance(args, dict) or fn['name'] != intent or call['type'] != 'function':
        raise ValueError('unexpected tool')
    name = args.pop('name', '').casefold()
    area = args.pop('area', '').casefold()
    domain = args.pop('domain', '').casefold()
    matches = {n: state for n, (kind, room, state) in HOME.items()
               if (not name or name == n.casefold()) and (not area or area == room.casefold())
               and (not domain or domain == kind)}
    if target not in matches or args != settings:
        raise ValueError('incorrect tool arguments')
    if intent == LIVE:
        return {'states': matches}
    if len(matches) != 1:
        raise ValueError('ambiguous action')
    return {'success': [{'name': target}], 'failed': []}


def trial(key, case, stream=False, greedy=False):
    prompt, expected, words = CASES[case]
    messages = [dict(role='system', content=SYSTEM), dict(role='user', content=prompt)]
    started = time.monotonic()
    first_call = visible = None
    prompt_tokens = output_tokens = executed = 0
    seen = set()

    def elapsed():
        return round(time.monotonic() - started, 3)

    def emit(text):
        nonlocal visible
        if text.strip() and visible is None:
            visible = elapsed()

    problem = None
    actions_ok = False
    try:
        for _ in range(len(expected) + 1):
            body = dict(model=MODEL, messages=messages, tools=TOOLS, max_tokens=512)
            if greedy:
                body["temperature"] = 0
            if stream:
                body.update(stream=True, stream_options={'include_usage': True})
            with swarm.exchange(key, body, 90) as response:
                message, finish, usage = coordinator.read_reply(response, emit if stream else None)
            prompt_tokens += usage['prompt_tokens']
            output_tokens += usage['completion_tokens']
            calls = message.get('tool_calls') or []
            if not calls:
                if executed != len(expected) or finish != 'stop':
                    raise ValueError('missing call or unfinished answer')
                actions_ok = True
                text = (message.get('content') or '').casefold()
                if not any(re.search(r'\b' + re.escape(word) + r'\b', text) for word in words):
                    raise ValueError('answer did not mention expected result')
                break
            if first_call is None:
                first_call = elapsed()
            if finish != 'tool_calls' or executed + len(calls) > len(expected):
                raise ValueError('extra call or invalid finish')
            if case == 'conditional' and len(calls) != 1:
                raise ValueError('action before live reading')
            messages.append(dict(role='assistant', content=message.get('content'), tool_calls=calls))
            for call in calls:
                if not call['id'] or call['id'] in seen:
                    raise ValueError('invalid tool ID')
                data = result_for(call, expected[executed])
                seen.add(call['id'])
                messages.append(dict(role='tool', tool_call_id=call['id'],
                                     content=json.dumps(dict(data=data, error=None))))
                executed += 1
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
        problem = str(exc) if type(exc) is ValueError else type(exc).__name__
    return dict(case=case, ok=problem is None, actions_ok=actions_ok, error=problem, calls=executed, first_tool_s=first_call,
                first_text_s=visible, total_s=elapsed(), prompt_tokens=prompt_tokens,
                completion_tokens=output_tokens)


def summary(rows):
    ok = [r for r in rows if r['ok']]
    def median(field):
        values = [r[field] for r in ok if r[field] is not None]
        return round(statistics.median(values), 3) if values else None
    return dict(trials=len(rows), passed=len(ok), actions_ok=sum(r['actions_ok'] for r in rows),
                validated_calls=sum(r['calls'] for r in rows),
                median_first_tool_s=median('first_tool_s'), median_first_text_s=median('first_text_s'),
                median_total_s=median('total_s'),
                p95_total_s=sorted(r['total_s'] for r in ok)[math.ceil(.95 * len(ok)) - 1] if ok else None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--stream', action='store_true')
    parser.add_argument("--greedy", action="store_true", help="Override server sampling with temperature zero")
    parser.add_argument('--sessions', type=int, choices=[1, 2], default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('Expected at least one round')
    key = (Path.home() / '.config/ai-box/bifrost/assistant-client-key').read_text().strip()
    rows = []
    with concurrent.futures.ThreadPoolExecutor(args.sessions) as pool:
        for row in pool.map(lambda case: trial(key, case, args.stream, args.greedy), list(CASES) * args.rounds):
            rows.append(row)
            print(json.dumps(row), flush=True)
    print(json.dumps(summary(rows)), flush=True)
    sys.exit(int(any(not row['ok'] for row in rows)))
