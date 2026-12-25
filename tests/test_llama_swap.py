"""Exercise local routing without a network, workload, or installed binaries."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    import bifrost
    import llama_swap as swap
    import swap_engines


class SharedRouter(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        home = patch.object(Path, 'home', return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.assertEqual(swap.MODEL_DIR, Path('/var/models'))
        storage = patch.object(swap, 'MODEL_DIR', self.home / 'models')
        storage.start()
        self.addCleanup(storage.stop)
        swap.MODEL_DIR.mkdir(mode=0o700)
        self.root = bifrost.directory().parent
        self.source = self.root / 'llama-swap/config.json'
        runtime = patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.home / 'runtime'))
        runtime.start()
        self.addCleanup(runtime.stop)
        self.route = {'port': 9000, 'providers': {
            'local-agent': {'models': ['alpha', 'beta'], 'requests': ['responses', 'responses_stream']},
            'local-chat': {'models': ['alpha'], 'requests': ['chat_completion']},
        }}
        self.catalog = {'models': {
            'alpha': {'cmd': 'launcher alpha ${PORT}', 'checkEndpoint': '/ready', 'ttl': 60},
            'beta': {'cmd': 'launcher beta ${PORT}', 'useModelName': 'upstream/model'},
        }}

    def configure(self):
        swap.initialize()
        for file, obj in [('bifrost-backend.json', self.route), ('llama-swap/config.json', self.catalog)]:
            bifrost.private_write(self.root / file, json.dumps(obj))

    def test_init_preserves_models_and_key_without_enabling_services(self):
        swap.initialize()
        models = swap.MODEL_DIR
        self.assertEqual(models.stat().st_mode & 0o777, 0o700)
        (models / 'existing').touch()
        key = self.root / 'api-key'
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        original = key.read_bytes()
        swap.initialize()
        self.assertEqual(original, key.read_bytes())
        self.assertTrue((models / 'existing').exists())
        self.assertEqual(set(self.root.iterdir()), {key, self.source.parent})
        self.assertFalse(self.source.exists())
        self.assertEqual(self.source.parent.stat().st_mode & 0o777, 0o700)

    def test_only_explicit_new_config_allows_startup(self):
        self.configure()
        self.source.rename(self.root / 'llama-swap.json')
        (self.source.parent / 'config.yaml').write_text('{}')
        with patch.object(swap.subprocess, 'run') as run:
            with self.assertRaises(FileNotFoundError):
                swap.prepare()
            with self.assertRaises(FileNotFoundError):
                swap.check()
            run.assert_not_called()
        self.assertFalse(swap.runtime().exists())
        self.source.symlink_to(self.root / 'llama-swap.json')
        with self.assertRaises(OSError):
            swap.prepare()
        self.source.unlink()
        for content in ('', '{}', '{"models": {}, "models": {}}'):
            bifrost.private_write(self.source, content)
            with self.assertRaises(ValueError):
                swap.prepare()
        self.assertFalse(swap.runtime().exists())

    def test_private_inputs_and_directories_reject_unsafe_paths(self):
        self.configure()
        for path in (self.root / 'api-key', self.source):
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                swap.check()
            path.chmod(0o600)
        key = self.root / 'api-key'
        key.write_text('weak')
        with self.assertRaises(ValueError):
            swap.initialize()
        key.unlink()
        key.symlink_to(self.home / 'unrelated')
        with self.assertRaises(OSError):
            swap.initialize()
        self.assertFalse(key.exists())
        swap.MODEL_DIR.rmdir()
        with self.assertRaisesRegex(ValueError, '--model-storage'):
            swap.initialize()
        swap.MODEL_DIR.symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            swap.initialize()

    def test_same_loopback_separate_grants_and_model_lists(self):
        config = bifrost.configuration(**self.route)
        client, = config['governance']['virtual_keys']
        self.assertEqual(len(client['provider_configs']), 2)
        self.assertEqual(set(config['providers']), set(self.route['providers']))
        key_ids = set()
        for grant in client['provider_configs']:
            name = grant['provider']
            expected = self.route['providers'][name]
            provider = config['providers'][name]
            self.assertEqual(provider['network_config']['base_url'], 'http://127.0.0.1:9000')
            key, = provider['keys']
            self.assertEqual(key['value'], 'env.AI_BOX_BACKEND_KEY')
            self.assertEqual(key['models'], expected['models'])
            self.assertEqual(grant['allowed_models'], expected['models'])
            self.assertEqual(grant['key_ids'], [key['id']])
            self.assertEqual(provider['custom_provider_config']['allowed_requests'],
                             dict.fromkeys(['list_models', *expected['requests']], True))
            key_ids.add(key['id'])
        self.assertEqual(len(key_ids), 2)

    def test_malformed_route_never_falls_back_to_legacy_wildcard(self):
        self.configure()
        (self.root / 'config.json').write_text('{"port": 8070}')
        for data in ('{"port":9000,"port":8070}', '{"port":9000,"providers":null}',
                     '{"port":9000,"host":"0.0.0.0"}', '{}', '[]', 'bad'):
            (self.root / 'bifrost-backend.json').write_text(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                bifrost.backend_route()
        for policy in ({}, {'cloud': self.route['providers']['local-chat']},
                       {'local': {'models': ['*'], 'requests': ['responses']}}):
            with self.assertRaises(ValueError):
                bifrost.configuration(9000, policy)
        for field, invalid in [('models', ['regex:.*']), ('models', ['local/model']),
                               ('models', ['a', 'a']), ('models', []), ('requests', 'responses'),
                               ('requests', ['video_generation']), ('requests', []),
                               ('requests', ['chat_completion', 'chat_completion'])]:
            policy = dict(self.route['providers']['local-chat'], **{field: invalid})
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                bifrost.configuration(9000, {'local': policy})

    def test_catalog_requires_declared_models_and_loopback_ports(self):
        for route, catalog in [
                ({'port': 9000}, self.catalog),
                (dict(self.route, port=swap.FIRST_PORT + 1), self.catalog),
                (self.route, {'models': {}}),
                (self.route, {'models': dict(self.catalog['models'], extra={})}),
                (self.route, dict(self.catalog, auth=[]))]:
            with self.assertRaises(ValueError):
                swap.render(route, catalog, 'key')
        for bad in [{'cmd': 'no-port'}, {'network': 'external'}, {'checkEndpoint': 'http://example.org'},
                    {'proxy': 'http://example.org'}, {'ttl': True}, {'cmdStop': None}]:
            spec = dict(self.catalog['models']['alpha'], **bad)
            catalog = {'models': dict(self.catalog['models'], alpha=spec)}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                swap.render(self.route, catalog, 'key')

    def test_pair_is_opt_in_and_excludes_all_other_models(self):
        self.route['providers']['local-agent']['models'].append('gamma')
        self.catalog['models']['gamma'] = {'cmd': 'solo ${PORT}'}
        for name in ('alpha', 'beta'):
            self.catalog['models'][name]['network'] = 'router'
        self.catalog['models']['beta']['concurrencyLimit'] = 21
        self.catalog['coResident'] = ['beta', 'alpha']
        config, _, launchers = swap.render(self.route, self.catalog, 'key')
        groups = config['routing']['router']['settings']['groups']
        self.assertEqual(groups['pair'], dict(members=['beta', 'alpha'], swap=False, exclusive=True))
        self.assertEqual(groups['solo'], dict(members=['gamma'], swap=True, exclusive=True))
        self.assertEqual(config['models']['beta']['concurrencyLimit'], 21)
        first, second, solo = sorted(launchers)
        self.assertTrue(swap_engines.compatible(first, {second}, launchers))
        self.assertTrue(swap_engines.compatible(second, {first}, launchers))
        for slot, active in [(solo, {first}), (first, {solo}), (solo, {first, second}),
                             (first, {first}), (second, {first, second})]:
            self.assertFalse(swap_engines.compatible(slot, active, launchers))
        del launchers[first]['partner']
        self.assertFalse(swap_engines.compatible(first, {second}, launchers))
        self.assertFalse(swap_engines.compatible(second, {first}, launchers))

    def test_matrix_allows_only_one_worker_and_requires_reciprocal_host_grants(self):
        self.route['providers']['local-agent']['models'].append('gamma')
        self.catalog['models']['gamma'] = {'cmd': 'alt ${PORT}'}
        self.catalog['alternateWorker'] = 'gamma'
        for name in ('alpha', 'beta'):
            self.catalog['models'][name]['network'] = 'router'
        with self.assertRaises(ValueError):
            swap.render(self.route, self.catalog, 'key')
        self.catalog['coResident'] = ['beta', 'alpha']
        for worker in ('beta', 'alpha', None, 'unknown', 'gamma'):
            with self.assertRaises(ValueError):
                swap.render(self.route, dict(self.catalog, alternateWorker=worker), 'key')
        self.catalog['models']['gamma']['network'] = 'router'
        config, _, launchers = swap.render(self.route, self.catalog, 'key')
        router = config['routing']['router']
        self.assertEqual(router['use'], 'matrix')
        self.assertEqual(router['settings']['matrix']['vars'],
                         dict(lead='beta', primary='alpha', alternate='gamma'))
        primary, lead, alternate = sorted(launchers)
        for worker in (primary, alternate):
            self.assertTrue(swap_engines.compatible(lead, {worker}, launchers))
            self.assertTrue(swap_engines.compatible(worker, {lead}, launchers))
        self.assertFalse(swap_engines.compatible(primary, {alternate}, launchers))
        self.assertFalse(swap_engines.compatible(alternate, {primary, lead}, launchers))
        del launchers[lead]['alternate']
        self.assertFalse(swap_engines.compatible(alternate, {lead}, launchers))

    def test_pair_rejects_invalid_members_and_limits(self):
        for value in (None, True, 'alpha', [], ['alpha'], ['alpha', 'beta'], ['alpha', 'alpha'],
                      ['alpha', 1], ['alpha', 'unknown'], ['alpha', 'beta', 'gamma']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                swap.render(self.route, dict(self.catalog, coResident=value), 'key')
        for value in (True, 0, -1, 1.5, '21'):
            self.catalog['models']['alpha']['concurrencyLimit'] = value
            with self.assertRaises(ValueError):
                swap.render(self.route, self.catalog, 'key')

    def test_pair_can_start_together_but_solo_waits_for_both_to_stop(self):
        launchers = {'1': {'partner': '2'}, '2': {'partner': '1'}, '3': {}}
        started = {p: threading.Event() for p in launchers}
        release = {p: threading.Event() for p in launchers}
        handlers = {}
        readers = {}
        def cleanup_readers():
            for fd in readers.values():
                os.close(fd)

        self.addCleanup(cleanup_readers)
        for port, spec in launchers.items():
            spec['port'] = port
            os.mkfifo(self.home / port)
            readers[port] = os.open(self.home / port, os.O_RDONLY | os.O_NONBLOCK)

        def run(spec, fd, stopped, env):
            port = spec['port']
            os.close(readers.pop(port))
            started[port].set()
            release[port].wait(5)

        def on_signal(sig, handler):
            handlers[sig] = handler

        with patch.object(swap_engines.signal, 'signal', on_signal), \
                patch.object(swap_engines, 'run_engine', run):
            thread = threading.Thread(target=swap_engines.supervise,
                                      args=(self.home, launchers, self.home))
            thread.start()
            try:
                self.assertTrue(started['1'].wait(2))
                self.assertTrue(started['2'].wait(2))
                release['1'].set()
                self.assertFalse(started['3'].wait(0.6))
                release['2'].set()
                self.assertTrue(started['3'].wait(2))
            finally:
                handlers[swap_engines.signal.SIGTERM]()
                for event in release.values():
                    event.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())

    def test_resident_speech_is_never_a_swap_catalog_requirement(self):
        route = dict(self.route, speech=True)
        rendered, auth, _ = swap.render(route, self.catalog, 'key')
        self.assertEqual(set(rendered['models']), {'alpha', 'beta'})
        self.assertNotIn('cohere-transcribe-2-nano', json.dumps(auth))
        self.assertIn('local-stt', bifrost.configuration(**route)['providers'])

    def test_router_only_gets_hashed_grants_and_read_ends_of_pipes(self):
        self.configure()
        swap.prepare()
        root = swap.runtime()
        self.assertEqual((root / 'listen.env').read_text(),
                         'AI_BOX_SWAP_PORT=9000\nAI_BOX_SWAP_ENGINES=10001-10002\n')
        router = root / 'router'
        self.assertEqual({f.name for f in router.iterdir()}, {'config.yaml', 'auth.yaml', '10001', '10002'})
        for slot in ('10001', '10002'):
            self.assertTrue(stat.S_ISFIFO((router / slot).stat().st_mode))
        launchers = json.loads((root / 'launchers.json').read_text())
        self.assertEqual(launchers['10001']['cmd'], ['launcher', 'alpha', '10001'])
        self.assertEqual(launchers['10002']['cmd'], ['launcher', 'beta', '10002'])
        config = json.loads((router / 'config.yaml').read_text())
        self.assertEqual(config['captureBuffer'], 0)
        self.assertEqual(config['logToStdout'], 'none')
        self.assertEqual(config['models']['alpha']['proxy'], 'http://127.0.0.1:${PORT}')
        self.assertEqual(config['models']['alpha']['cmd'], '/usr/bin/cat /etc/ai-box-swap/${PORT}')
        self.assertNotIn('launcher', json.dumps(config))
        self.assertEqual(config['auth'][0]['settings']['path'], '/etc/ai-box-swap/auth.yaml')
        auth = router / 'auth.yaml'
        before = auth.read_text()
        key = (self.root / 'api-key').read_text().strip()
        self.assertNotIn(key, before + json.dumps(config))
        record, operator = json.loads(before)['keys']
        secret = self.root / 'llama-swap/operator-key'
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        raw = secret.read_text().strip()
        self.assertNotEqual(raw, key)
        self.assertNotIn(raw, before)
        self.assertEqual(operator['key'], 'sha256:' + hashlib.sha256(raw.encode()).hexdigest())
        self.assertEqual(operator['grants'], ['operator'])
        self.assertEqual(config['metricsMaxInMemory'], 1000)
        self.assertNotIn('store', config)
        self.assertFalse(config['performance']['disabled'])
        self.assertEqual(record['key'], 'sha256:' + hashlib.sha256(key.encode()).hexdigest())
        self.assertEqual(record['grants'], ['inference', {'model': 'alpha'}, {'model': 'beta'}])
        (self.root / 'api-key').write_text('b' * 48)
        with self.assertRaises(FileExistsError):
            swap.prepare()
        with patch.object(swap.subprocess, 'run') as validate:
            validate.return_value.returncode = 1
            self.assertEqual(swap.check(), 1)
        args, = validate.call_args.args
        self.assertEqual(args[:2], ['/usr/bin/podman', 'run'])
        self.assertIn('--network=none', args)
        self.assertIn(swap.image(), args)
        self.assertEqual(args[-1], '-validate')
        mount = args[args.index('-v') + 1]
        self.assertTrue(mount.endswith(':/etc/ai-box-swap:ro,Z'))
        self.assertFalse(Path(mount.split(':')[0]).exists())
        self.assertEqual(auth.read_text(), before)

    def test_existing_router_gets_stable_separate_operator_key(self):
        self.configure()
        key = self.root / 'llama-swap/operator-key'
        key.unlink()
        swap.inputs()
        original = key.read_bytes()
        swap.inputs()
        self.assertEqual(key.read_bytes(), original)
        key.write_bytes((self.root / 'api-key').read_bytes())
        with self.assertRaisesRegex(ValueError, 'must differ'):
            swap.inputs()
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            swap.inputs()

    def test_engine_commands_are_local_argv_and_sorted_by_id(self):
        self.catalog['models']['alpha'] = {
            'cmd': '/bin/start "${MODEL_ID} test" ${PORT}',
            'cmdStop': '/bin/stop ${PID} ${PORT}'}
        self.catalog['models'] = dict(reversed(list(self.catalog['models'].items())))
        config, _, launchers = swap.render(self.route, self.catalog, 'key')
        self.assertNotIn('cmdStop', config['models']['alpha'])
        self.assertEqual(launchers['10001'], {
            'cmd': ['/bin/start', 'alpha test', '10001'],
            'cmdStop': ['/bin/stop', '${PID}', '10001']})
        self.assertNotIn('/bin/start', json.dumps(config))
        with self.assertRaises(ValueError):
            swap_engines.commands({'cmd': 'bad "'}, 'alpha', 10001)

    def test_engine_reader_disconnect_runs_stop_before_termination(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        stopped = threading.Event()
        spec = {'cmd': ['/bin/start', '10001'], 'cmdStop': ['/bin/stop', '${PID}']}
        with patch.object(swap_engines.subprocess, 'Popen') as start, \
             patch.object(swap_engines.subprocess, 'run') as stop:
            child = start.return_value.__enter__.return_value
            child.pid = 2345
            child.poll.return_value = None
            def disconnect():
                os.close(read_fd)
                return child

            start.return_value.__enter__.side_effect = disconnect
            swap_engines.run_engine(spec, write_fd, stopped, {})
            self.assertEqual(stop.call_args.args[0], ['/bin/stop', '2345'])
            child.terminate.assert_called_once()
            child.wait.assert_called_once()
            swap_engines.run_engine(spec, write_fd, stopped, {})
            start.assert_called_once()

    def test_shared_network_leaves_engine_ports_free_and_excludes_remotes(self):
        self.route['remotes'] = {'cuda-coding': {
            'address': '100.101.102.103', 'port': 8080, 'models': ['coder'],
            'requests': ['chat_completion']}}
        for spec in self.catalog['models'].values():
            spec['network'] = 'router'
        self.configure()
        swap.prepare()
        root = swap.runtime()
        self.assertIn('AI_BOX_SWAP_ENGINES=none', (root / 'listen.env').read_text())
        rendered = json.loads((root / 'router/config.yaml').read_text())
        self.assertEqual(set(rendered['models']), {'alpha', 'beta'})
        self.assertNotIn('network', rendered['models']['alpha'])
        self.assertNotIn('coder', (root / 'router/auth.yaml').read_text())

    def test_mixed_catalog_forwards_only_authenticated_host_ports(self):
        self.catalog['models']['alpha']['network'] = 'router'
        self.configure()
        swap.prepare()
        self.assertIn('AI_BOX_SWAP_ENGINES=10002\n', (swap.runtime() / 'listen.env').read_text())

    def test_one_model_uses_a_single_engine_port(self):
        self.route['providers']['local-agent']['models'] = ['alpha']
        del self.catalog['models']['beta']
        self.configure()
        swap.prepare()
        self.assertIn('AI_BOX_SWAP_ENGINES=10001\n', (swap.runtime() / 'listen.env').read_text())

    def test_service_lifetimes_and_opt_in(self):
        units = ROOT / 'system_files/usr/lib/systemd/user'
        router = swap.QUADLET.read_text()
        engines = (units / 'ai-box-swap-engines.service').read_text()
        self.assertFalse((units / 'ai-box-llama-swap.service').exists())
        for unit in [router, engines]:
            self.assertIn('ConditionFileNotEmpty=%h/.config/ai-box/llama-swap/config.json', unit)
            self.assertIn('ConditionFileNotEmpty=%h/.config/ai-box/bifrost-backend.json', unit)
            self.assertIn('ConditionUser=!root', unit)
            self.assertNotIn('ai-box-bifrost.service', unit)
            self.assertIn('UMask=0077', unit)
        self.assertIn('BindsTo=ai-box-llama-swap.service', engines)
        self.assertIn('ExecStartPre=/usr/bin/ai-box-llama-swap prepare', router)
        self.assertIn('WantedBy=default.target', router)
        self.assertIn('PublishPort=127.0.0.1:${AI_BOX_SWAP_PORT}:8080', router)
        self.assertIn('-listen 127.0.0.1:8080', router)
        self.assertNotIn('ai-box-llama-swap', (units / 'ai-box-bifrost.service').read_text())
        build = (ROOT / 'build_files/build.sh').read_text()
        self.assertNotIn('enable ai-box-llama-swap', build)
        self.assertNotIn('llama-swap/install.py', build)
        self.assertFalse((ROOT / 'build_files/llama-swap/install.py').exists())

    def test_quadlet_limits_mounts_privileges_and_image(self):
        router = swap.QUADLET.read_text()
        self.assertRegex(swap.image(), r'^ghcr\.io/mostlygeek/llama-swap@sha256:[a-f0-9]{64}$')
        for setting in ('UserNS=keep-id', 'DropCapability=all', 'NoNewPrivileges=true',
                        'ReadOnly=true', 'Entrypoint=/app/llama-swap'):
            self.assertIn(setting, router)
        self.assertEqual([s for s in router.splitlines() if s.startswith('Volume=')],
                         ['Volume=%t/ai-box-llama-swap/router:/etc/ai-box-swap:ro,Z'])
        for setting in ('podman.sock', 'AddDevice=', 'Network=host', 'label=disable',
                        '--privileged', 'seccomp=unconfined'):
            self.assertNotIn(setting, router)

    @unittest.skipUnless(Path('/usr/lib/systemd/user-generators/podman-user-generator').exists(),
                         'Podman user generator unavailable')
    def test_podman_generates_rootless_service(self):
        self.assertEqual(swap.QUADLET,
                         ROOT / 'system_files/usr/share/containers/systemd/users/ai-box-llama-swap.container')
        config = self.home / 'config'
        units = config / 'containers/systemd'
        units.mkdir(parents=True)
        (units / swap.QUADLET.name).symlink_to(swap.QUADLET)
        env = dict(os.environ, XDG_CONFIG_HOME=str(config))
        env.pop('QUADLET_UNIT_DIRS', None)
        result = subprocess.run(['/usr/lib/systemd/user-generators/podman-user-generator',
                                 '--user', '--dryrun'], capture_output=True, text=True,
                                env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ai-box-llama-swap.service', result.stdout)
        unit = result.stdout.split('---ai-box-llama-swap.service---', 1)[1].split('\n---', 1)[0]
        command, = [s for s in unit.splitlines() if s.startswith('ExecStart=')]
        self.assertIn('podman run ', command)
        self.assertRegex(command, r'--entrypoint[= ]/app/llama-swap(?: |$)')
        self.assertIn(swap.image(), command)
        self.assertIn('--publish 127.0.0.1:${AI_BOX_SWAP_PORT}:8080', command)
        self.assertIn('--network pasta:--no-map-gw,--map-guest-addr,none,-T,${AI_BOX_SWAP_ENGINES},'
                      '--host-lo-to-ns-lo,--splice-only', command)
        self.assertIn('-listen 127.0.0.1:8080', command)
