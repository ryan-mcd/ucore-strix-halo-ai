"""Bolt is served separately from the model router and the speech adapter."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'workloads/bolt'
GENERATOR = Path('/usr/lib/systemd/user-generators/podman-user-generator')


def load(name, path):
    with patch.object(sys, 'path', sys.path.copy()):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


bifrost = load('bolt_gateway', ROOT / 'system_files/usr/share/ai-box/bifrost.py')
bolt = load('bolt_install', SOURCE / 'install.py')
bench = load('bolt_bench', SOURCE / 'benchmark.py')


class Assistant(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patcher = patch.object(Path, 'home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.route = bifrost.directory().parent / 'bifrost-backend.json'
        self.route.parent.mkdir(parents=True)
        self.shared = json.loads((ROOT / 'examples/shared-workers/bifrost-backend.json').read_text())
        self.shared['speech'] = True
        self.route.write_text(json.dumps(self.shared))

    def test_independent_provider_and_secrets(self):
        self.assertNotIn('local-assistant', bifrost.configuration(**self.shared)['providers'])
        self.assertEqual(set(bifrost.configuration(assistant=True)['providers']), {'local-assistant'})
        bifrost.install(assistant=True, **self.shared)
        root = bifrost.directory()
        config = json.loads((root / 'config.json').read_text())
        api = config['providers']['local-assistant']
        self.assertEqual(api['network_config']['base_url'], 'http://127.0.0.1:9072')
        self.assertEqual(api['keys'][0]['value'], 'env.AI_BOX_ASSISTANT_KEY')
        self.assertEqual(api['keys'][0]['models'], [bolt.MODEL])
        self.assertEqual(set(api['custom_provider_config']['allowed_requests']),
                         {'list_models', 'chat_completion', 'chat_completion_stream'})
        scopes = {c['name']: {p['provider'] for p in c['provider_configs']}
                  for c in config['governance']['virtual_keys']}
        self.assertEqual(scopes['assistant-clients'], {'local-assistant'})
        self.assertEqual(scopes['speech-clients'], {'local-stt'})
        self.assertNotIn('local-assistant', scopes['swarm-internal'])
        self.assertNotIn('local-assistant', scopes['private-clients'])
        self.assertTrue({'local-swarm', 'local-chat'} <= scopes['private-clients'])
        standalone = bifrost.configuration(assistant=True)['governance']['virtual_keys']
        self.assertEqual([key['name'] for key in standalone], ['assistant-clients'])
        keys = {f: f.read_text() for f in root.glob('*key')}
        self.assertEqual(len(keys), len(set(keys.values())))
        bifrost.install(assistant=True, **self.shared)
        for file in ('assistant-key', 'assistant-client-key'):
            key = root / file
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            self.assertEqual(key.read_text(), keys[key])
            self.assertNotIn(keys[key].strip(), json.dumps(config))

    def test_reject_collision_and_non_boolean(self):
        for raw in ('{"assistant": 1}', '{"assistant": false}', '{"assistant":"true"}'):
            self.route.write_text(raw)
            with self.assertRaises(ValueError):
                bifrost.backend_route()
        with self.assertRaises(ValueError):
            bifrost.configuration(assistant=1)
        with self.assertRaises(ValueError):
            bifrost.configuration(9072, assistant=True)
        with self.assertRaises(ValueError):
            bifrost.configuration(8080, {'local-assistant': {'models': ['x'],
                                  'requests': ['chat_completion']}}, assistant=True)

    def test_install_preserves_routing_and_rolls_back_failure(self):
        storage = self.home / 'models'
        storage.mkdir(mode=0o700)
        unit = self.home / '.config/containers/systemd' / bolt.UNIT
        with patch.object(bolt, 'STORE', storage), patch.object(os, 'access', return_value=True), \
                patch.object(os, 'geteuid', return_value=1001), \
                patch.object(bolt, 'prepare'), patch.object(bolt, 'control') as control, \
                patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            control.side_effect = [None, None, RuntimeError('restart failed'), None, None]
            with self.assertRaises(RuntimeError):
                bolt.install(bifrost)
            self.assertEqual(bifrost.backend_route(), self.shared)
            self.assertFalse(unit.exists())
            control.side_effect = None
            bolt.install(bifrost)
            self.assertEqual(bifrost.backend_route(), dict(self.shared, assistant=True))
            control.reset_mock()
            bolt.install(bifrost)
            self.assertNotIn(('restart', bolt.GATEWAY), [call.args for call in control.call_args_list])
            self.assertNotIn('llama-swap', str(control.call_args_list))

    def test_unit(self):
        unit = (SOURCE / bolt.UNIT).read_text()
        self.assertIn('WantedBy=default.target', unit)
        self.assertIn('Restart=always', unit)
        self.assertRegex(unit, r'Image=ghcr.io/ggml-org/llama.cpp@sha256:[0-9a-f]{64}\n')
        for arg in ('Pull=never', '--alias ' + bolt.MODEL, '--model /models/' + bolt.WEIGHTS['path'],
                    '127.0.0.1:9072:9072', '--api-key-file /etc/ai-box-assistant-key',
                    'assistant-key:/etc/ai-box-assistant-key:ro,Z', 'MemorySwapMax=0', 'ReadOnly=true',
                    '--load-mode mmap', '--override-tensor per_layer_token_embd.weight=CPU', '--temp 0 ',
                    '--parallel 2', '--ctx-size 32768', '--no-kv-unified', '--cache-prompt',
                    '--no-agent', '--no-webui', '--no-slots', '--offline', '--reasoning off',
                    '"conversational_mode":true', '"enable_thinking":false', 'LogDriver=none'):
            self.assertIn(arg, unit)
        for option in ('--slot-save-path', '--cache-dir', 'unconfined', 'client-key', 'llama-swap'):
            self.assertNotIn(option, unit)
        self.assertEqual(unit.count('PublishPort='), 1)

    @unittest.skipUnless(GENERATOR.exists(), 'Podman user generator unavailable')
    def test_quadlet(self):
        result = subprocess.run([GENERATOR, '--user', '--dryrun'], text=True, capture_output=True,
                                env=dict(os.environ, QUADLET_UNIT_DIRS=str(SOURCE)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--publish 127.0.0.1:9072:9072', result.stdout)

    def test_wrong_target_and_unexpected_parameters_never_succeed(self):
        expected = bench.CASES['dim'][1][0]
        for args in [dict(name='Reading Lamp', brightness=36), dict(name='Floor Lamp', brightness=35),
                     dict(area='Living Room', brightness=35), dict(name='Reading Lamp', brightness=35, extra=1)]:
            call = dict(type='function', function=dict(name=bench.DIM, arguments=json.dumps(args)))
            with self.assertRaises(ValueError):
                bench.result_for(call, expected)

    def test_conditional_action_requires_sensor_round_trip_and_unique_ids(self):
        def call(tool, name, ref):
            return dict(id=ref, type='function',
                        function=dict(name=tool, arguments=json.dumps({'name': name})))

        def reply(*calls):
            return (dict(tool_calls=list(calls), content=None if calls else 'The fan is on.'),
                    'tool_calls' if calls else 'stop', dict(prompt_tokens=100, completion_tokens=10))

        sensor = call(bench.LIVE, 'Office Temperature', 'one')
        fan = call(bench.ON, 'Desk Fan', 'two')
        for case, replies, ok in [
            ('conditional', [reply(sensor), reply(fan), reply()], True),
            ('conditional', [reply(sensor, fan)], False),
            ('conditional', [reply(sensor), reply(dict(fan, id='one'))], False),
            ('no_action', [reply(sensor), reply(fan)], False),
        ]:
            with self.subTest(case=case, replies=replies), patch.object(bench.swarm, 'exchange'), \
                    patch.object(bench.coordinator, 'read_reply', side_effect=replies):
                row = bench.trial('test', case)
                self.assertEqual(row['ok'], ok)
                self.assertEqual(row['actions_ok'], ok)
