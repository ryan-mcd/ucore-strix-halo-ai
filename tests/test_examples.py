"""Check the operator examples with the same loaders used on the host."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'examples'
with patch.object(sys, 'path', [str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    import bifrost
    import llama_swap


class OperatorExamples(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        for replacement in (patch.object(Path, 'home', return_value=home),
                            patch.object(llama_swap, 'MODEL_DIR', home / 'models')):
            replacement.start()
            self.addCleanup(replacement.stop)
        llama_swap.MODEL_DIR.mkdir(mode=0o700)
        llama_swap.initialize()
        self.config = bifrost.directory().parent

    def route(self, source):
        bifrost.private_write(self.config / 'bifrost-backend.json', (EXAMPLES / source).read_text())
        route = bifrost.backend_route()
        return bifrost.configuration(**route)['providers']

    def test_shared_catalog_and_client_requests(self):
        file = 'llama-swap/config.json'
        bifrost.private_write(self.config / file, (EXAMPLES / 'ai-box' / file).read_text())
        combined = self.route('ai-box/bifrost-backend.json')
        port, config, _, launchers = llama_swap.inputs()
        self.assertEqual(set(config['models']), {'qwen4-35b-a3b', 'qwen3.8-27b',
                                                 'qwen3.8-flash-next', 'inkling-2-mini',
                                                 'nemochonk-nano-95b-a7b-preview', 'muse-glimmer-1.5-30b'})
        self.assertEqual(len(launchers), 6)
        self.assertIn('nemochonk-nano-95b-a7b-preview', combined['local-chat']['keys'][0]['models'])
        self.assertNotIn('nemochonk-nano-95b-a7b-preview', combined['local-agent']['keys'][0]['models'])
        self.assertIn('local-stt', combined)
        self.assertNotIn(bifrost.SPEECH_MODEL, config['models'])
        for file, method in [('chat', 'chat_completion'), ('responses', 'responses')]:
            request = json.loads((EXAMPLES / f'requests/{file}.json').read_text())
            provider, model = request['model'].split('/')
            settings = combined[provider]
            self.assertIn(model, settings['keys'][0]['models'])
            self.assertTrue(settings['custom_provider_config']['allowed_requests'][method])
            self.assertEqual(settings['network_config']['base_url'], f'http://127.0.0.1:{port}')
        swap_only = self.route('routes/swap-only.json')
        self.assertEqual(swap_only, {k: v for k, v in combined.items() if k != 'local-stt'})
        self.assertEqual(llama_swap.inputs()[1], config)
        self.route('routes/remote-coding.json')
        self.assertEqual(llama_swap.inputs()[1], config)

    def test_alternative_routes_do_not_require_swap(self):
        self.assertEqual(set(self.route('routes/single-backend.json')), {'local'})
        speech = self.route('routes/speech-only.json')
        self.assertEqual(set(speech), {'local-stt'})
        self.assertEqual(speech['local-stt']['keys'][0]['models'], [bifrost.SPEECH_MODEL])
        self.assertFalse((self.config / 'llama-swap/config.json').exists())

    def test_native_previews_match_the_renderers(self):
        self.route('ai-box/bifrost-backend.json')
        route = bifrost.backend_route()
        generated = EXAMPLES / 'generated'
        self.assertEqual(json.loads((generated / 'bifrost-config.json').read_text()),
                         bifrost.configuration(**route, activity_path='/home/ai/.local/share/ai-box/bifrost/activity.db'))
        catalog = json.loads((EXAMPLES / 'ai-box/llama-swap/config.json').read_text())
        config, _, _ = llama_swap.render(route, catalog, '')
        self.assertEqual(json.loads((generated / 'llama-swap-config.yaml').read_text()), config)

    def test_pi_profiles_use_local_model_grants_and_a_client_key_reference(self):
        providers = self.route('routes/remote-coding.json')
        self.assertEqual(providers['cuda-coding']['network_config']['base_url'],
                         'http://100.101.102.103:8080')
        self.route('shared-workers/bifrost-backend.json')
        route = bifrost.backend_route()
        catalog = json.loads((EXAMPLES / 'shared-workers/llama-swap/config.json').read_text())
        llama_swap.render(route, catalog, 'test')
        general = bifrost.configuration(**route)['governance']['virtual_keys'][0]
        grants = {g['provider']: g['allowed_models'] for g in general['provider_configs']}
        pi = json.loads((EXAMPLES / 'pi/models.json').read_text())['providers']
        self.assertEqual(set(pi), {'ai-box-lan', 'ai-box-tail'})
        for profile in pi.values():
            self.assertTrue(profile['baseUrl'].endswith(':8081/v1'))
            self.assertEqual(profile['apiKey'], '$AI_BOX_BIFROST_KEY')
            expected = {provider + '/' + name for provider, names in grants.items()
                        for name in names if provider != 'local-chat' or name.startswith(('muse-', 'nemochonk-'))}
            self.assertEqual({m['id'] for m in profile['models']}, expected)
            for entry in profile['models']:
                provider, name = entry['id'].split('/')
                self.assertIn(name, grants[provider])
                self.assertEqual(entry['input'], ['text', 'image'])
                if name.startswith(('nemochonk-', 'muse-', 'qwen4-')):
                    omp = (EXAMPLES / 'omp/models.yml').read_text()
                    record = omp.split('      - id: ' + entry['id'] + '\n')[1].split('      - id:')[0]
                    self.assertIn('input: [text, image]', record)
                if provider != 'local-swarm' and name.startswith(('qwen4-', 'muse-')):
                    expected_context = 1048576 if name.endswith('-1m') else 262144
                    self.assertEqual(entry['contextWindow'], expected_context)
                    self.assertIn(f'contextWindow: {expected_context}', record)
                    self.assertEqual(entry['maxTokens'], 16384)
                    continue
                if provider != 'local-agent':
                    self.assertEqual(entry['maxTokens'], 32768 if provider == 'local-swarm'
                                     or name.startswith('nemochonk-') else 16384)
                    self.assertEqual(entry['reasoning'], provider == 'local-chat')
                    if name == 'nemochonk-nano-95b-a7b-preview':
                        self.assertEqual(entry['samplingParams']['reasoning_effort'], 'high')
                    self.assertEqual(entry['contextWindow'], 1048576)
                    continue
                source = ROOT / 'workloads/gufo/profiles' / (name + '.json')
                self.assertEqual(entry['contextWindow'], json.loads(source.read_text())['context'])
