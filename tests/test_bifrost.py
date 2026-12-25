"""Credential separation, generated Bifrost access policy and launch boundaries."""
import importlib.util
import configparser
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('bifrost_fixture', ROOT / 'system_files/usr/share/ai-box/bifrost.py')
bifrost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bifrost)


class BifrostConfiguration(unittest.TestCase):
    def test_usage_requires_private_persistent_storage_and_never_opts_into_content(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            root = bifrost.directory()
            for path in (None, Path(tmp) / 'activity.db'):
                with patch.object(bifrost, 'activity_database', return_value=path):
                    bifrost.install(8080, assistant=True)
                config = json.loads((root / 'config.json').read_text())
                client = config['client']
                self.assertEqual(client['enable_logging'], path is not None)
                self.assertEqual(config['logs_store']['enabled'], path is not None)
                if path:
                    self.assertEqual(config['logs_store']['config'], {'path': str(path)})
                self.assertEqual(client['log_retention_days'], 30)
                self.assertTrue(client['disable_content_logging'])
                for key in ('allow_per_request_content_storage_override', 'retain_content_in_object_storage',
                            'allow_per_request_raw_override', 'dump_errors_in_console_logs'):
                    self.assertFalse(client[key])
                self.assertTrue(all(v['disable_content_logging'] for v in config['governance']['virtual_keys']))

    def test_persistent_history_survives_install_and_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            path = Path(tmp) / '.local/share/ai-box/bifrost/activity.db'
            bifrost.install(8080)
            config = json.loads((bifrost.directory() / 'config.json').read_text())
            self.assertEqual(config['logs_store']['config']['path'], str(path))
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            path.touch(mode=0o600)
            path.write_bytes(b'preserve')
            bifrost.install(8080)
            self.assertEqual(path.read_bytes(), b'preserve')
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                bifrost.install(8080)
            path.unlink()
            for suffix in ('', '-wal', '-shm', '-journal'):
                link = path.with_name(path.name + suffix)
                link.symlink_to(Path(tmp) / 'missing')
                with self.assertRaises(ValueError):
                    bifrost.install(8080)
                link.unlink()
            path.parent.chmod(0o755)
            with self.assertRaises(ValueError):
                bifrost.install(8080)

    def test_speech_can_be_the_only_provider_without_any_swap_configuration(self):
        config = bifrost.configuration(speech=True)
        self.assertEqual(set(config['providers']), {'local-stt'})
        stt = config['providers']['local-stt']
        self.assertEqual(stt['network_config']['base_url'], 'http://127.0.0.1:9070')
        self.assertEqual(stt['keys'][0]['value'], 'env.AI_BOX_SPEECH_KEY')
        self.assertEqual(stt['keys'][0]['models'], ['cohere-transcribe-2-nano'])
        self.assertEqual(stt['custom_provider_config']['allowed_requests'], {
            'list_models': True, 'transcription': True, 'transcription_stream': True})
        client, voice = config['governance']['virtual_keys']
        self.assertEqual(voice['provider_configs'], client['provider_configs'])
        self.assertEqual(voice['value'], 'env.AI_BOX_SPEECH_CLIENT_KEY')
        scope, = client['provider_configs']
        self.assertEqual(scope['allowed_models'], ['cohere-transcribe-2-nano'])
        self.assertEqual(scope['key_ids'], [stt['keys'][0]['id']])

    def test_speech_is_opt_in_and_does_not_replace_or_share_chat_credentials(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(Path, 'home', return_value=Path(temporary)):
            root = bifrost.directory()
            bifrost.install(8080)
            old = json.loads((root / 'config.json').read_text())
            self.assertFalse((root / 'speech-key').exists())
            bifrost.install(8080, speech=True)
            new = json.loads((root / 'config.json').read_text())
            self.assertEqual(new['providers']['local'], old['providers']['local'])
            self.assertEqual(set(new['providers']), {'local', 'local-stt'})
            general, voice = new['governance']['virtual_keys']
            self.assertEqual({g['provider'] for g in general['provider_configs']}, {'local', 'local-stt'})
            self.assertTrue(voice['disable_content_logging'])
            grant, = voice['provider_configs']
            self.assertEqual(grant['provider'], 'local-stt')
            self.assertEqual(grant['allowed_models'], [bifrost.SPEECH_MODEL])
            speech_client = (root / 'speech-client-key').read_text().strip()
            self.assertTrue(speech_client.startswith('sk-bf-'))
            self.assertNotIn(speech_client, json.dumps(new))
            self.assertNotEqual(speech_client, (root / 'client-key').read_text().strip())
            key = (root / 'speech-key').read_text().strip()
            self.assertNotEqual(key, speech_client)
            self.assertNotIn(key, json.dumps(new))
            self.assertNotEqual(key, (root / 'client-key').read_text().strip())
            self.assertEqual((root / 'speech-key').stat().st_mode & 0o777, 0o600)
            bifrost.install(speech=True)
            self.assertEqual((root / 'speech-key').read_text().strip(), key)
            self.assertEqual((root / 'speech-client-key').read_text().strip(), speech_client)
        with self.assertRaises(ValueError):
            bifrost.configuration(9070, speech=True)
        with self.assertRaises(ValueError):
            bifrost.configuration(8080, {'local-stt': {
                'models': ['other'], 'requests': ['chat_completion']}}, speech=True)

    def test_model_failure_or_restart_cannot_propagate_into_gateway_lifetime(self):
        path = ROOT / 'system_files/usr/lib/systemd/user/ai-box-bifrost.service'
        unit = configparser.ConfigParser(interpolation=None, strict=False)
        unit.read(path)
        for dependency in ('Requires', 'Requisite', 'BindsTo', 'PartOf', 'After'):
            self.assertNotIn('ai-box-llama.service', unit['Unit'].get(dependency, '').split())
        self.assertEqual([line for line in path.read_text().splitlines()
                          if line.startswith('ConditionPathExists=')], [
            'ConditionPathExists=|%h/.config/ai-box/bifrost-backend.json',
            'ConditionPathExists=|%h/.config/ai-box/config.json',
        ])

    def test_provider_and_virtual_key_are_confined_to_the_local_backend(self):
        config = bifrost.configuration(8080)
        self.assertTrue(config['client']['enforce_auth_on_inference'])
        self.assertFalse(config['client']['enable_logging'])
        self.assertTrue(config['client']['disable_content_logging'])
        self.assertFalse(config['client']['allow_per_request_content_storage_override'])
        self.assertFalse(config['logs_store']['enabled'])
        self.assertTrue(config['config_store']['enabled'])
        self.assertEqual(set(config['providers']), {'local'})
        provider = config['providers']['local']
        self.assertEqual(provider['network_config']['base_url'], 'http://127.0.0.1:8080')
        self.assertEqual(provider['keys'][0]['value'], 'env.AI_BOX_BACKEND_KEY')
        auth = config['governance']['auth_config']
        self.assertTrue(auth['is_enabled'])
        self.assertFalse(auth['disable_auth_on_inference'])
        key = config['governance']['virtual_keys'][0]
        self.assertEqual(key['value'], 'env.AI_BOX_BIFROST_KEY')
        self.assertEqual(key['provider_configs'][0]['provider'], 'local')
        self.assertEqual(key['provider_configs'][0]['key_ids'], ['ai-box-backend'])

    def test_credentials_are_private_separate_stable_and_absent_from_config(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(Path, 'home', return_value=Path(temporary)):
            bifrost.install(8080)
            root = bifrost.directory()
            secrets = {name: (root / name).read_bytes() for name in
                       ('client-key', 'admin-password', 'encryption-key')}
            self.assertEqual(len(set(secrets.values())), 3)
            self.assertTrue(secrets['client-key'].startswith(b'sk-bf-'))
            self.assertEqual(len(secrets['encryption-key'].strip()), 32)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            for name, value in secrets.items():
                self.assertEqual((root / name).stat().st_mode & 0o777, 0o600)
                self.assertNotIn(value.strip().decode(), (root / 'config.json').read_text())
            bifrost.install(9000)
            self.assertEqual(secrets, {name: (root / name).read_bytes() for name in secrets})
            config = json.loads((root / 'config.json').read_text())
            self.assertEqual(config['providers']['local']['network_config']['base_url'], 'http://127.0.0.1:9000')

    def test_invalid_backend_or_symlink_cannot_replace_other_files(self):
        for port in (True, 80, 8081, 65536, '8080'):
            with self.subTest(port=port), self.assertRaises(ValueError):
                bifrost.configuration(port)
        with tempfile.TemporaryDirectory() as temporary, patch.object(Path, 'home', return_value=Path(temporary)):
            root = bifrost.directory()
            root.parent.mkdir(parents=True)
            other = Path(temporary) / 'other'
            other.mkdir()
            root.symlink_to(other, target_is_directory=True)
            with self.assertRaises(ValueError):
                bifrost.install(8080)
            self.assertEqual(list(other.iterdir()), [])

    def test_root_cannot_start_the_gateway(self):
        with patch.object(bifrost.sys, 'platform', 'linux'), patch.object(bifrost.os, 'geteuid', return_value=0):
            with self.assertRaisesRegex(ValueError, 'unprivileged'):
                bifrost.serve()

    def test_firewall_failure_prevents_opening_the_listener(self):
        with patch.object(bifrost.sys, 'platform', 'linux'), patch.object(bifrost.os, 'geteuid', return_value=1000), \
             patch.object(bifrost.subprocess, 'run') as run, \
             patch.object(bifrost.time, 'monotonic', side_effect=[0, 121]), \
             patch.object(bifrost.os, 'execve') as execute:
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'firewall'):
                bifrost.serve()
            execute.assert_not_called()

    def test_launch_scrubs_inherited_cloud_keys_and_uses_separate_private_secrets(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(Path, 'home', return_value=Path(temporary)):
            root = bifrost.directory()
            root.parent.mkdir(parents=True)
            (root.parent / 'bifrost-backend.json').write_text(json.dumps({'port': 9000}))
            (root.parent / 'api-key').write_text('dummy-backend-token-' + 'a' * 32)
            with patch.object(bifrost.sys, 'platform', 'linux'), patch.object(bifrost.os, 'geteuid', return_value=1000), \
                 patch.object(bifrost.subprocess, 'run') as run, patch.object(bifrost.os, 'execve') as execute, \
                 patch.object(bifrost.os, 'chdir'), patch.object(bifrost.os, 'umask'):
                run.return_value.returncode = 0
                bifrost.serve()
            binary, arguments, env = execute.call_args.args
            self.assertEqual(binary, bifrost.BINARY)
            self.assertEqual(arguments[-6:], ['-host', '0.0.0.0', '-port', '8081', '-log-level', 'warn'])
            self.assertEqual(set(env), set(bifrost.ENV_FILES) | {'PATH', 'HOME', 'GOMEMLIMIT', 'GOTOOLCHAIN'})
            self.assertNotEqual(env['AI_BOX_BACKEND_KEY'], env['AI_BOX_BIFROST_KEY'])
            config = json.loads((root / 'config.json').read_text())
            self.assertEqual(config['providers']['local']['network_config']['base_url'], 'http://127.0.0.1:9000')

    def test_explicit_backend_port_overrides_legacy_route(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(Path, 'home', return_value=Path(temporary)):
            root = bifrost.directory().parent
            root.mkdir(parents=True)
            (root / 'config.json').write_text(json.dumps({'port': 8080, 'model_file': 'legacy.gguf'}))
            self.assertEqual(bifrost.backend_port(), 8080)
            (root / 'bifrost-backend.json').write_text(json.dumps({'port': 9000}))
            self.assertEqual(bifrost.backend_port(), 9000)

    def test_remote_credentials_are_private_and_scoped_to_one_provider(self):
        policy = {'address': '100.101.102.103', 'port': 8080,
                  'models': ['coder'], 'requests': ['chat_completion']}
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            root = bifrost.directory()
            root.mkdir(parents=True)
            route = {'remotes': {'cuda-coding': policy}, 'speech': True}
            (root.parent / 'bifrost-backend.json').write_text(json.dumps(route))
            key = root / 'remote-cuda-coding-key'
            with patch.object(bifrost.sys, 'platform', 'linux'), \
                    patch.object(bifrost.os, 'geteuid', return_value=1000), \
                    patch.object(bifrost.subprocess, 'run') as run, patch.object(bifrost.os, 'execve') as execute, \
                    patch.object(bifrost.os, 'chdir'), patch.object(bifrost.os, 'umask'):
                run.return_value.returncode = 0
                with self.assertRaisesRegex(ValueError, 'private remote'):
                    bifrost.serve()
                key.symlink_to(root / 'client-key')
                with self.assertRaisesRegex(ValueError, 'private remote'):
                    bifrost.serve()
                key.unlink()
                key.write_text('r' * 48)
                key.chmod(0o644)
                with self.assertRaisesRegex(ValueError, 'private remote'):
                    bifrost.serve()
                execute.assert_not_called()
                key.chmod(0o600)
                bifrost.serve()
                env = execute.call_args.args[2]
                self.assertNotIn('AI_BOX_BACKEND_KEY', env)
                self.assertEqual(env['AI_BOX_REMOTE_CUDA_CODING_KEY'], 'r' * 48)
                config = (root / 'config.json').read_text()
                self.assertNotIn('r' * 48, config)
                general, voice = json.loads(config)['governance']['virtual_keys']
                self.assertEqual(len(general['provider_configs']), 2)
                self.assertEqual([g['provider'] for g in voice['provider_configs']], ['local-stt'])
                key.write_text(env['AI_BOX_BIFROST_KEY'])
                with self.assertRaisesRegex(ValueError, 'distinct'):
                    bifrost.serve()

    def test_remote_targets_are_explicit_and_cannot_override_local_routes(self):
        policy = {'address': '192.168.1.20', 'port': 8080,
                  'models': ['coder'], 'requests': ['chat_completion']}
        for field, value in [('address', '127.0.0.1'), ('address', '169.254.169.254'),
                             ('address', '1.1.1.1'), ('address', '10.0.0.1/path'),
                             ('address', 1), ('port', True), ('port', 65536),
                             ('models', ['*']), ('requests', ['admin']), ('key', 'plaintext')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                bifrost.configuration(8080, remotes={'cuda-coding': dict(policy, **{field: value})})
        for name in ['local', 'local-agent', '../other', 'cuda_coding']:
            with self.assertRaises(ValueError):
                bifrost.configuration(8080, remotes={name: policy})

    def test_firewall_policy_and_pinned_binary_match_image_integration(self):
        source = json.loads((ROOT / 'build_files/bifrost/source.json').read_text())
        self.assertEqual(source['image_source'], 'Containerfile')
        containerfile = (ROOT / source['image_source']).read_text()
        self.assertRegex(containerfile,
                         r'(?m)^FROM docker\.io/maximhq/bifrost(?::[\w.-]+)?'
                         r'@sha256:[0-9a-f]{64} AS bifrost$')
        self.assertIn('COPY --from=bifrost --chown=0:0 --chmod=0755 '
                      + source['binary_path'] + ' /usr/libexec/ai-box-bifrost', containerfile)
        policy = ET.parse(ROOT / 'system_files/usr/lib/firewalld/policies/ai-box-api.xml').getroot()
        self.assertEqual(policy.attrib['target'], 'CONTINUE')
        self.assertEqual(policy.find('ingress-zone').attrib['name'], 'ANY')
        self.assertEqual(policy.find('egress-zone').attrib['name'], 'HOST')
        self.assertIsNone(policy.find('port'))
        self.assertEqual({r.find('source').attrib['address'] for r in policy.findall('rule')},
                         {'10.0.0.0/8', '192.168.0.0/16', '100.64.0.0/10'})
        for rule in policy.findall('rule'):
            self.assertEqual(rule.find('port').attrib, {'port': '8080-8450', 'protocol': 'tcp'})
        guard = (ROOT / 'system_files/usr/share/ai-box/api-ingress.nft').read_text()
        self.assertIn('tcp dport 8080-8450 ip saddr { 127.0.0.1, 10.0.0.0/8, '
                      '192.168.0.0/16, 100.64.0.0/10 } accept', guard)
        self.assertIn('tcp dport 8080-8450 drop', guard)
        self.assertNotIn('flush ruleset', guard)
