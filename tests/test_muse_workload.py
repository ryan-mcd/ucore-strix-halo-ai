"""Exercise the Muse launcher and its interaction with existing private routes."""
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
    from workloads.muse import install

server = install.server


class MuseWorkload(unittest.TestCase):
    def test_worker_reuses_files_with_split_64k_slots_and_separate_name(self):
        for slots in (3, 4):
            args = server.command(10003, slots)
            for flag, expected in [('--name', server.CONTAINER + '-worker'),
                                   ('--alias', server.WORKER), ('--parallel', str(slots)),
                                   ('--ctx-size', str(65536 * slots)),
                                   ('--spec-type', 'draft-dflash2')]:
                self.assertEqual(args[args.index(flag) + 1], expected)
            self.assertIn('--no-kv-unified', args)
            self.assertIn(f'{server.STORE}:/models:ro,Z', args)
        with self.assertRaises(ValueError):
            server.command(10003, 5)

    def test_private_native_slots(self):
        args = server.command(10002)
        self.assertRegex(server.IMAGE, r'^ghcr\.io/ggml-org/llama\.cpp@sha256:[a-f0-9]{64}$')
        self.assertIn(server.IMAGE, args)
        for flag, value in [('--port', '10002'), ('--host', '127.0.0.1'),
                            ('--alias', server.MODEL), ('--model', '/models/' + server.FILE),
                            ('--spec-type', 'draft-dflash2'),
                            ('--spec-draft-model', '/models/' + server.DRAFT),
                            ('--spec-draft-ngl', 'all'), ('--spec-draft-n-max', '3'),
                            ('--parallel', str(server.SLOTS)),
                            ('--ctx-size', str(server.SLOTS * 1_048_576))]:
            self.assertEqual(args[args.index(flag) + 1], value)
        for arg in ['--no-kv-unified', '--no-webui', '--no-slots', '--pull=never',
                    '--read-only', '--log-driver=none', '--memory=116g', '--memory-swap=116g',
                    '--cap-drop=all', '--security-opt=no-new-privileges',
                    '--network=container:ai-box-llama-swap', f'{server.STORE}:/models:ro,Z']:
            self.assertIn(arg, args)
        self.assertEqual([a for a in args if a.startswith('--device=')], ['--device=/dev/dri/renderD128'])
        self.assertEqual(args.count('--volume'), 1)
        for port in [8081, 65536]:
            with self.assertRaises(ValueError):
                server.command(port)

    def test_adds_solo_chat_model_without_changing_pair(self):
        providers = {'local-chat': {'models': ['nemo'], 'requests': install.chat_install.REQUESTS},
                     'local-agent': {'models': ['qwen'], 'requests': ['chat_completion']}}
        catalog = {'models': {m: {'cmd': m + ' ${PORT}', 'network': 'router'}
                              for m in ('qwen', 'nemo')}, 'coResident': ['nemo', 'qwen']}
        args = (server.MODEL, 'muse')
        route, updated = install.chat_install.merge({'providers': providers}, catalog, *args)
        self.assertEqual(install.chat_install.merge(route, updated, *args), (route, updated))
        self.assertEqual(route['providers']['local-chat']['models'], ['nemo', server.MODEL])
        self.assertEqual(route['providers']['local-agent'], providers['local-agent'])
        cfg, _, launchers = llama_swap.render(route, updated, 'test')
        groups = cfg['routing']['router']['settings']['groups']
        self.assertEqual(groups['pair']['members'], catalog['coResident'])
        self.assertEqual(groups['solo']['members'], [server.MODEL])
        self.assertEqual(launchers['10001']['cmd'], ['./.local/bin/serve-muse', '10001'])
        self.assertEqual(launchers['10001']['network'], 'router')
        self.assertNotIn('partner', launchers['10001'])

    def test_install_verifies_before_changing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.object(Path, 'home', return_value=home), \
                    patch.object(llama_swap, 'MODEL_DIR', home), \
                    patch.object(server, 'STORE', home / 'llm' / server.MODEL), \
                    patch.object(install.download, 'verified', return_value=False) as verify, \
                    patch.object(install.subprocess, 'run') as run, patch.object(llama_swap, 'check', return_value=0):
                catalog = bifrost.directory().parent / 'llama-swap/config.json'
                with self.assertRaisesRegex(ValueError, 'Unverified'):
                    install.install(False, True)
                verify.assert_called_once_with(server.STORE / server.FILE, install.ASSET)
                self.assertFalse(catalog.exists())
                run.assert_not_called()
                verify.side_effect = [True, False]
                with self.assertRaisesRegex(ValueError, 'dflash-Muse'):
                    install.install(False, True)
                verify.assert_called_with(server.STORE / server.DRAFT, install.DRAFTER)
                self.assertFalse(catalog.exists())
                run.assert_not_called()
                verify.side_effect = None
                verify.return_value = True
                install.install(False, False)
                self.assertIn(server.MODEL, json.loads(catalog.read_text())['models'])
                self.assertEqual((home / '.local/bin/serve-muse').stat().st_mode & 0o777, 0o700)

    def test_stop_checks_ownership_label(self):
        with patch.object(server.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = 'other'
            with self.assertRaises(ValueError):
                server.stop()
            self.assertEqual(run.call_count, 1)
