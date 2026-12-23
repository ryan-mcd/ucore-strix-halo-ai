"""Exercise the Gufo workload's routing, isolation and artifact boundaries."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'workloads/gufo'


def module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    result = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', [str(SOURCE), str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
        loader.exec_module(result)
    return result


profiles_module = module('profile_loader', SOURCE / 'gufo_profiles.py')
installer = module('gufo_install', SOURCE / 'install.py')
launcher = module('gufo_launcher', SOURCE / 'serve-gufo')
downloader = module('gufo_download', SOURCE / 'download.py')
benchmark = module('gufo_benchmark', SOURCE / 'benchmark_sessions.py')


class GenerationBenchmark(unittest.TestCase):
    def test_counts_tokens_instead_of_events_and_excludes_role_only_chunk(self):
        stream = [
            b'data: {"choices":[{"delta":{"role":"assistant"}}]}',
            b'data: {"choices":[{"delta":{"content":"one two"}}]}',
            b'data: {"choices":[{"delta":{"content":" three four five"}}]}',
            b'data: {"usage":{"completion_tokens":5,"prompt_tokens":12}}',
            b'data: [DONE]',
        ]
        with patch.object(benchmark.time, 'monotonic', side_effect=[2, 4, 5]):
            row = benchmark.measure(stream, 1)
        self.assertEqual((row['tokens'], row['ttft_s'], row['decode_tps']), (5, 1, 2))
        with self.assertRaises(ValueError):
            benchmark.measure(stream[:3], 1)

    def test_overlap_and_wall_clock_throughput_include_staggered_requests(self):
        rows = [dict(start=0, first=i, last=i+2, end=i+2, tokens=5,
                     prompt_tokens=12, ttft_s=i, decode_tps=2) for i in (1, 2, 4)]
        stats = benchmark.summarize(rows)
        self.assertEqual(stats['peak_overlapping_streams'], 2)
        self.assertEqual(stats['decode_tps'], 2.4)
        self.assertEqual(stats['end_to_end_tps'], 2.5)


class GufoWorkload(unittest.TestCase):
    def test_nemochonk_default_uses_native_context_and_mtp_head(self):
        engine = profiles_module.load(SOURCE)
        name = installer.NEMO
        profile = engine['models'][name]
        self.assertEqual(profile['sessions'], 10)
        self.assertTrue(profile['model'].startswith('UD-Q4_K_XL/'))
        self.assertTrue(profile['drafter'].endswith('Q8_0.gguf'))
        self.assertEqual(profile['context'], 1_048_576)
        self.assertEqual(profile['speculative'], 'mtp')
        self.assertEqual(len(profile['files']), 4)
        self.assertEqual(profile['projector'], 'mmproj-BF16.gguf')
        args = launcher.engine_command(name, 10001, profile, engine['runtime'], Path('/var/models/llm'))
        self.assertIn(f'/var/models/llm/{name}:/models:ro,Z', args)
        self.assertEqual(args[args.index('--mmproj') + 1], '/models/' + profile['projector'])
        self.assertEqual(args[args.index('--mtp-model') + 1], '/models/' + profile['drafter'])
        self.assertNotIn('--dflash-model', args)
        self.assertNotIn('--cache-disk', args)

    def test_nemo_chat_only_and_upgrade_preserves_swarm(self):
        name = installer.NEMO
        profiles = profiles_module.load(SOURCE, [name])['models']
        route, catalog = installer.merge({}, {}, profiles)
        self.assertEqual(set(route['providers']), {'local-chat'})
        self.assertEqual(route['providers']['local-chat']['requests'], installer.CHAT)
        self.assertEqual(catalog['models'][name]['checkEndpoint'], '/ready')
        self.assertEqual(installer.merge(route, catalog, profiles), (route, catalog))
        prior = dict(cmd='./.local/bin/serve-strata ${PORT}',
                     cmdStop='./.local/bin/serve-strata --stop', ttl=0)
        pair = [name, launcher.WORKER]
        catalog.update(coResident=pair)
        catalog['models'][name] = prior
        new, updated = installer.merge(route, catalog, profiles)
        self.assertEqual(new, route)
        self.assertEqual(updated['coResident'], pair)
        self.assertEqual(updated['models'][name]['ttl'], 0)
        self.assertEqual(updated['models'][name]['cmd'], installer.LAUNCH)
        self.assertEqual(installer.merge(new, updated, profiles), (new, updated))
        prior['cmdStop'] = '/other'
        with self.assertRaisesRegex(ValueError, 'another launcher'):
            installer.merge(route, catalog, profiles)

    def test_native_profiles_and_independent_worker_share_weights(self):
        profiles = profiles_module.load(SOURCE)
        models = profiles['models']
        for name in ('qwen4-35b-a3b', 'inkling-2-mini'):
            self.assertEqual((models[name]['context'], models[name]['sessions']), (1048576, 2))
        native = launcher.select_profile(models, launcher.QWEN, None)
        worker = launcher.select_profile(models, launcher.WORKER, 4)
        self.assertEqual((worker['context'], worker['sessions']), (262144, 4))
        self.assertEqual((native['context'], native['sessions']), (1048576, 2))
        self.assertEqual(worker['files'], native['files'])
        args = launcher.engine_command(launcher.WORKER, 10001, worker, profiles['runtime'], Path('/var/models/llm'))
        self.assertIn('/var/models/llm/qwen4-35b-a3b:/models:ro,Z', args)
        self.assertEqual(args[args.index('--served-model-name') + 1], launcher.WORKER)
        for name, count in [(launcher.WORKER, None), (launcher.WORKER, 5), (launcher.QWEN, 10)]:
            with self.assertRaises(ValueError):
                launcher.select_profile(models, name, count)

    def test_shared_qwen_install_retains_native_profile_and_assets(self):
        base = ROOT / 'examples/shared-workers'
        route = json.loads((base / 'bifrost-backend.json').read_text())
        catalog = json.loads((base / 'llama-swap/config.json').read_text())
        name = launcher.QWEN
        profiles = profiles_module.load(SOURCE, [name])
        native = launcher.select_profile(profiles['models'], name + '-1m', None)
        self.assertEqual(native['context'], 1048576)
        self.assertEqual(launcher.asset_model(name + '-1m'), name)
        route, updated = installer.merge(route, catalog, profiles['models'])
        self.assertNotIn(name, updated['models'])
        self.assertIn(name + '-1m', updated['models'])
        self.assertEqual(updated['models'][launcher.WORKER], catalog['models'][launcher.WORKER])
        installer.llama_swap.render(route, updated, 'test')

    def test_large_worker_pool_has_room_for_diagnostics(self):
        profiles = profiles_module.load(SOURCE)
        model = 'qwen4-35b-a3b'
        profile = dict(profiles['models'][model], sessions=21)
        args = launcher.engine_command(model, 10001, profile, profiles['runtime'], Path('/var/models/llm'))
        self.assertEqual(args[args.index('--max-connections') + 1], '25')
        self.assertEqual(args[args.index('--sessions') + 1], '21')

    def test_default_memory_limit_is_116_gib_without_extra_swap(self):
        profiles = profiles_module.load(SOURCE)
        model, spec = next(iter(profiles['models'].items()))
        spec.pop('memory_gib', None)
        command = launcher.engine_command(model, 10001, spec, profiles['runtime'],
                                          Path('/var/models/llm'))
        self.assertIn('--memory=116g', command)
        self.assertIn('--memory-swap=116g', command)

    def test_merge_preserves_speech_and_other_providers_and_reuses_models(self):
        route = {'port': 8090, 'speech': True, 'providers': {
            'local-chat': {'models': ['old'], 'requests': ['chat_completion']}}}
        catalog = {'models': {'old': {'cmd': '/launcher ${PORT}'}}}
        models = profiles_module.load(SOURCE)['models']
        models.pop(installer.NEMO)
        new, updated = installer.merge(route, catalog, models)
        self.assertTrue(new['speech'])
        self.assertEqual(new['port'], 8090)
        self.assertEqual(new['providers']['local-chat'], route['providers']['local-chat'])
        self.assertEqual(updated['models']['old'], catalog['models']['old'])
        self.assertNotIn('local-agent', route['providers'])
        self.assertEqual(installer.merge(new, updated, models), (new, updated))
        installer.llama_swap.render(new, updated, 'x' * 48)

        for name in models:
            self.assertEqual(updated['models'][name]['network'], 'router')

    def test_engine_joins_router_and_binds_only_private_loopback(self):
        profiles = profiles_module.load(SOURCE)
        for model, spec in profiles['models'].items():
            command = launcher.engine_command(model, 10001, spec, profiles['runtime'],
                                               Path('/var/models/llm'))
            self.assertIn('--network=container:ai-box-llama-swap', command)
            self.assertIn('--port=10001', command)
            self.assertIn('--host=127.0.0.1', command)
            self.assertFalse(any(s.startswith('--publish') or s == '-p' for s in command))
            self.assertIn('--device=/dev/kfd', command)
            self.assertIn('--device=/dev/dri/renderD128', command)
            self.assertNotIn('--network=host', command)
            self.assertFalse(any('/api-key' in s for s in command))
            self.assertIn('--security-opt=label=type:strix_rocm.process', command)
            for flag, value in [('--context', str(spec['context'])), ('--sessions', str(spec['sessions'])),
                                ('--speculative', spec.get('speculative', 'off'))]:
                self.assertEqual(command[command.index(flag) + 1], value)

    def test_incremental_install_of_new_profile_requires_no_code_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            storage = home / 'models'
            storage.mkdir(mode=0o700)
            source = home / 'workload'
            shutil.copytree(SOURCE, source)
            profiles = source / 'profiles'
            sample = b'mock model'
            spec = {'model': 'weights.gguf', 'sessions': 1, 'context': 4096, 'ttl': 321,
                    'memory_gib': 24, 'cache_ram_bytes': 1048576,
                    'files': [{'path': 'weights.gguf', 'repo': 'test/weights',
                               'revision': '1' * 40, 'size': len(sample),
                               'sha256': hashlib.sha256(sample).hexdigest()}]}
            previous_mask = os.umask(0o077)
            self.addCleanup(os.umask, previous_mask)
            with patch.object(installer, 'SOURCE', source), patch.object(Path, 'home', return_value=home), \
                    patch.object(installer.llama_swap, 'MODEL_DIR', storage):
                # Use real file ownership for the image's directory checks, even in root CI.
                if os.getuid() == 0:
                    self.skipTest('Requires an unprivileged account')
                for model in ['first-llm', 'another.27b']:
                    file = profiles / (model + '.json')
                    file.write_text(json.dumps(spec))
                    data = storage / 'llm' / model
                    data.mkdir(parents=True)
                    (data / 'weights.gguf').write_bytes(sample)
                    installer.install(storage / 'llm', False, [model])
                    file.unlink()  # Earlier profiles can be absent from the next source.
                root = home / '.local/share/ai-box/gufo'
                snapshot = json.loads((root / 'profiles.json').read_text())
                self.assertEqual(set(snapshot['models']), {'first-llm', 'another.27b'})
                self.assertTrue((root / 'gufo_profiles.py').is_file())
                self.assertTrue(os.access(home / '.local/bin/serve-gufo', os.X_OK))
                _, rendered, _, launchers = installer.llama_swap.inputs()
                self.assertEqual(set(rendered['models']), set(snapshot['models']))
                self.assertEqual(rendered['models']['another.27b']['ttl'], 321)
                self.assertEqual(launchers['10001']['cmd'][-2:], ['another.27b', '10001'])
                self.assertEqual(launchers['10001']['network'], 'router')
                command = launcher.engine_command('another.27b', 10001, spec, snapshot['runtime'], storage)
                self.assertNotIn('--mmproj', command)
                self.assertNotIn('--dflash-model', command)
                self.assertIn('--memory=24g', command)
                self.assertIn('--memory-swap=24g', command)
                self.assertIn('--cache-ram-bytes=1048576', command)
                self.assertEqual(command[command.index('--speculative') + 1], 'off')

    def test_flash_next_uses_gufo_q4_shards_and_native_context(self):
        name = 'qwen3.8-flash-next'
        profiles = profiles_module.load(SOURCE, [name])
        spec = profiles['models'][name]
        files = {item['path']: item for item in spec['files']}
        shards = [f'UD-Q4_K_XL/Qwen3.8-Flash-Next-UD-Q4_K_XL-{i:05d}-of-00004.gguf'
                  for i in range(1, 5)]
        self.assertEqual(spec['model'], shards[0])
        self.assertEqual((spec['sessions'], spec['cache_ram_bytes']), (2, 0))
        self.assertEqual(spec['drafter'], 'Qwen3.8-Flash-Next-DFlash2-Q4_K_M.gguf')
        self.assertEqual(spec['projector'], 'mmproj-BF16.gguf')
        self.assertEqual(set(files), {*shards, spec['projector'], spec['drafter']})
        for path in [*shards, spec['projector']]:
            self.assertEqual(files[path]['repo'], 'unsloth/Qwen3.8-Flash-Next-GGUF')
        self.assertEqual(files[spec['drafter']]['repo'], 'incoai/Qwen3.8-Flash-Next-DFlash2-GGUF')
        self.assertEqual(sum(item['size'] for item in files.values()), 112604322426)
        command = launcher.engine_command(name, 10001, spec, profiles['runtime'], Path('/var/models/llm'))
        for flag, value in [('--model', '/models/' + shards[0]), ('--context', '262144'),
                            ('--speculative', 'dflash2'), ('--mmproj', '/models/' + spec['projector']),
                            ('--dflash-model', '/models/' + spec['drafter'])]:
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertNotIn('--enable-yarn', command)

    def test_requested_q8_assets_and_profile_selection(self):
        name = 'qwen3.8-27b'
        selected = profiles_module.load(SOURCE, [name])['models']
        self.assertEqual(list(selected), [name])
        profile = selected[name]
        self.assertEqual(profile['model'], 'Qwen3.8-27B-UD-Q8_K_XL.gguf')
        target = next(item for item in profile['files'] if item['path'] == profile['model'])
        self.assertEqual(target['repo'], 'unsloth/Qwen3.8-27B-GGUF')
        self.assertEqual(target['sha256'], 'af36ecb6b5db1407953345b746c14ac93f0657dda413910b4348683a2d990377')
        self.assertEqual((profile['context'], profile['sessions'], profile['speculative']),
                         (262144, 4, 'dflash2'))
        with self.assertRaisesRegex(ValueError, 'Unknown Gufo model'):
            profiles_module.load(SOURCE, [name, 'missing'])

    def test_profiles_reject_unsafe_and_inconsistent_assets(self):
        spec = profiles_module.load(SOURCE)['models']['inkling-2-mini']
        for name in ['../bad', '-flag', 'two words', 'bad/name', 'evil;cmd', 'qwen4-35b-a3b-worker']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                profiles_module.validate(name, spec)
        for field, value in [('path', '../bad.gguf'), ('path', '/absolute.gguf'),
                             ('repo', 'x/../y'), ('size', -1), ('revision', 'main'), ('sha256', 'bad')]:
            changed = dict(spec['files'][0], **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                profiles_module.validate('test', dict(spec, files=[changed, *spec['files'][1:]]))
        for values in [dict(sessions=True), dict(context=-1), dict(ttl=-1), dict(cmd='other'),
                       dict(speculative='off'), dict(projector='unverified.gguf'),
                       dict(files=spec['files'] * 2)]:
            with self.assertRaises(ValueError):
                profiles_module.validate('test', dict(spec, **values))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'test').symlink_to(root)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                profiles_module.asset_path(root, 'test', spec['files'][0])

    def test_do_not_replace_unrelated_engine(self):
        with self.assertRaisesRegex(ValueError, 'another launcher'):
            installer.merge({}, {'models': {'existing': {'cmd': '/other'}}}, {'existing': {}})

    def test_stop_refuses_to_remove_an_unrelated_container(self):
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, stdout='other\n')) as run:
            with self.assertRaisesRegex(ValueError, 'unrelated'):
                launcher.stop('qwen4-35b-a3b')
            self.assertEqual(run.call_count, 1)

    def test_shutdown_only_removes_the_selected_engine(self):
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, stdout='gufo\n')) as run:
            launcher.stop('qwen4-35b-a3b')
            removals = [call.args[0][-1] for call in run.call_args_list if 'rm' in call.args[0]]
            self.assertEqual(removals, ['ai-box-gufo-qwen4-35b-a3b'])

    def test_asset_validation_detects_corruption_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'asset'
            path.write_bytes(b'fixture')
            spec = dict(size=7, sha256=hashlib.sha256(b'fixture').hexdigest())
            self.assertTrue(downloader.verified(path, spec))
            path.write_bytes(b'changed')
            self.assertFalse(downloader.verified(path, spec))
            link = path.with_name('symlink')
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                downloader.verified(link, spec)

    def test_oversized_download_is_recovered_only_when_its_payload_hash_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'asset.partial'
            spec = dict(size=7, sha256=hashlib.sha256(b'fixture').hexdigest())
            path.write_bytes(b'fixtureEXTRA')
            self.assertFalse(downloader.verified(path, spec))
            downloader.trim_verified_prefix(path, spec)
            self.assertTrue(downloader.verified(path, spec))
            path.write_bytes(b'changedEXTRA')
            with self.assertRaises(ValueError):
                downloader.trim_verified_prefix(path, spec)
            self.assertEqual(path.read_bytes(), b'changedEXTRA')
