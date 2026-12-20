"""Test Strata packaging and route activation without a live GPU."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    import bifrost
    import llama_swap
    from workloads.strata import benchmark_context, install

server = install.server


class StrataWorkload(unittest.TestCase):
    def test_launch_contract(self):
        args = server.command('b' * 64, 10801)
        for flag, value in [('--port', '10801'), ('--host', '127.0.0.1'),
                            ('--ctx', '1048576'), ('--mtp-depth', '3'), ('--mtp-adaptive', '1'),
                            ('--model', '/models/' + server.FIRST),
                            ('--mtp-gguf', '/models/' + server.DRAFT)]:
            self.assertEqual(args[args.index(flag) + 1], value)
        for arg in ['--read-only', '--cap-drop=all', '--pull=never', '--log-driver=none',
                    '--security-opt=label=type:strix_rocm.process', '--security-opt=no-new-privileges',
                    '--network=container:ai-box-llama-swap', '--memory=116g', '--memory-swap=116g',
                    f'{server.STORE}:/models:ro,Z']:
            self.assertIn(arg, args)
        self.assertEqual(args.count('--volume'), 1)
        self.assertNotIn('--privileged', args)
        for image, port in [('latest', 10001), ('1' * 64, 8081), ('1' * 64, 65536)]:
            with self.assertRaises(ValueError):
                server.command(image, port)

    def test_repeated_merge_preserves_other_providers(self):
        route = {'port': 8080, 'providers': {'local-agent': {
            'models': ['other'], 'requests': ['responses']}}, 'speech': True}
        catalog = {'models': {'other': {'cmd': 'other ${PORT}'}}}
        updated, models = install.merge(route, catalog)
        self.assertEqual(install.merge(updated, models), (updated, models))
        self.assertTrue(updated['speech'])
        self.assertEqual(updated['providers']['local-agent'], route['providers']['local-agent'])
        self.assertNotIn('local-chat', route['providers'])
        self.assertEqual(updated['providers']['local-chat']['requests'],
                         ['chat_completion', 'chat_completion_stream'])
        config, _, launchers = llama_swap.render(updated, models, 'test')
        self.assertEqual(config['models'][server.MODEL]['checkEndpoint'], '/health')
        self.assertEqual(launchers['10001']['network'], 'router')
        self.assertEqual(launchers['10001']['cmd'], ['./.local/bin/serve-strata', '10001'])

    def test_context_probe_preserves_history_and_counts_template_tokens(self):
        probe = benchmark_context
        turns = []

        def count(payload):
            # A synthetic tokenizer with per-message overhead and a different
            # number of tokens for the final two instructions.
            return sum(4 + m['content'].count(' apple') + len(m['content'].splitlines()[-1])
                       for m in payload['messages'])

        def complete(base, path, key, payload):
            self.assertEqual(payload['model'], 'local-chat/' + server.MODEL)
            previous = count(turns[-1]) if turns else 0
            turns.append(payload)
            return {'usage': {'prompt_tokens': count(payload),
                              'prompt_tokens_details': {'cached_tokens': previous}},
                    'choices': [{'message': {'content': probe.CODE}}]}

        with patch.object(probe.verify, 'api', side_effect=complete), \
                patch.object(probe.verify, 'request') as stream, \
                patch.object(probe.benchmark_sessions, 'measure') as measure, \
                patch.object(probe.benchmark_sessions, 'summarize', return_value={}), \
                patch('builtins.print'):
            measure.return_value = dict(prompt_tokens=32768 - 512, tokens=512)
            probe.run(32768, 'test')
        final = stream.call_args.args[-1]
        self.assertEqual(count(turns[-1]), 32768 - 64)
        self.assertEqual(count(final), 32768 - 512)
        self.assertEqual(final['messages'][:-1], turns[-1]['messages'][:-1])
        self.assertGreater(len(final['messages']), 3)

    def test_collisions_are_rejected(self):
        with self.assertRaises(ValueError):
            install.merge({}, {'models': {server.MODEL: {'cmd': 'other ${PORT}'}}})
        with self.assertRaises(ValueError):
            install.merge({'providers': {'local-chat': {'requests': ['responses']}}}, {'models': {}})

    def test_bad_drafter_stops_before_activation(self):
        with patch.object(install.download, 'verified', side_effect=[True, True, False]), \
                tempfile.TemporaryDirectory() as tmp, \
                patch.object(server, 'STORE', Path(tmp) / server.MODEL):
            with self.assertRaisesRegex(ValueError, 'mtp-'):
                install.verify_assets(False)

    def test_failed_validation_restores_prior_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            storage = home / 'models'
            storage.mkdir(mode=0o700)
            with patch.object(Path, 'home', return_value=home), \
                    patch.object(llama_swap, 'MODEL_DIR', storage), \
                    patch.object(server, 'STORE', storage / 'llm' / server.MODEL), \
                    patch.object(server, 'IMAGE_FILE', home / 'strata/image-id'), \
                    patch.object(install, 'local_image', return_value='1' * 64), \
                    patch.object(install, 'verify_assets'), patch.object(llama_swap, 'check', return_value=1):
                llama_swap.initialize()
                directory = bifrost.directory().parent
                catalog = directory / 'llama-swap/config.json'
                route = directory / 'bifrost-backend.json'
                bifrost.private_write(catalog, json.dumps({'models': {}}))
                with self.assertRaisesRegex(ValueError, 'llama-swap rejected'):
                    install.install(False, False)
                self.assertEqual(json.loads(catalog.read_text()), {'models': {}})
                self.assertFalse(route.exists())
                self.assertFalse(server.IMAGE_FILE.exists())
                self.assertFalse((home / '.local/bin/serve-strata').exists())
