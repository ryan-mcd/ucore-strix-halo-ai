"""Exercise the Gufo workload's routing, isolation and artifact boundaries."""
import hashlib
import importlib.machinery
import importlib.util
import json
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


installer = module('gufo_install', SOURCE / 'install.py')
launcher = module('gufo_launcher', SOURCE / 'serve-gufo')
downloader = module('gufo_download', SOURCE / 'download.py')


class GufoWorkload(unittest.TestCase):
    def test_merge_preserves_speech_and_other_providers_and_reuses_models(self):
        route = {'port': 8090, 'speech': True, 'providers': {
            'local-chat': {'models': ['old'], 'requests': ['chat_completion']}}}
        catalog = {'models': {'old': {'cmd': '/launcher ${PORT}'}}}
        models = json.loads((SOURCE / 'profiles.json').read_text())['models']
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
        profiles = json.loads((SOURCE / 'profiles.json').read_text())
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
            for flag, value in [('--context', '65536'), ('--sessions', '3'),
                                ('--speculative', 'dflash2')]:
                self.assertEqual(command[command.index(flag) + 1], value)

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
