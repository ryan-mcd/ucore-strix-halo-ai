"""Rootless Muse worker selection and container contract, without hardware."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / 'workloads/libosmos'
with patch.object(sys, 'path', [str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    from workloads.libosmos import install

server = install.server
IMAGE = 'a' * 64


class Libosmos(unittest.TestCase):
    def test_profile_matches_model_and_drafter(self):
        config = json.loads((HERE / 'osmos.json').read_text())
        self.assertEqual(config['served_name'], server.WORKER)
        self.assertEqual((config['parallel'], config['max_context']), (4, 262144))
        self.assertEqual(config['kv_tokens'], 4 * 262144)
        self.assertEqual(config['slots'], {'keep': False})
        self.assertEqual(config['max_body_mb'], 8)
        assets = json.loads((HERE / 'assets.json').read_text())
        self.assertEqual([(a['path'], a['size']) for a in assets], server.OSMOS_FILES)
        for asset, prop in zip(assets, ('model', 'drafter'), strict=True):
            self.assertEqual(config[prop], '/models/' + asset['path'])
            self.assertRegex(asset['sha256'], '^[a-f0-9]{64}$')
            self.assertRegex(asset['revision'], '^[a-f0-9]{40}$')

    def test_rootless_worker_is_confined(self):
        args = server.command(10005, 4, IMAGE)
        self.assertEqual(args[-7:], [IMAGE, '--ctx', '262144', '--kv-tokens', '1048576', '--port', '10005'])
        for flag in ('--pull=never', '--cap-drop=all', '--read-only', '--log-driver=none',
                     '--userns=keep-id:uid=1000,gid=1000', '--security-opt=no-new-privileges',
                     '--security-opt=label=type:strix_rocm.process', '--ulimit=core=0:0',
                     '--memory=116g', '--memory-swap=116g', '--network=container:ai-box-llama-swap',
                     '--http-proxy=false', '--pids-limit=512', f'{server.OSMOS_STORE}:/models:ro,Z'):
            self.assertIn(flag, args)
        self.assertEqual(args.count('--volume'), 1)
        self.assertFalse(any(a.startswith(('--publish', '--privileged', '--security-opt=seccomp=')) for a in args))
        self.assertEqual({a for a in args if a.startswith('--device=')},
                         {'--device=/dev/kfd', '--device=/dev/dri/renderD128'})

    def test_requires_exact_profile_and_immutable_image(self):
        for slots, image in [(None, IMAGE), (3, IMAGE), (4, ''), (4, 'repo:latest'), (4, 'a' * 63)]:
            with self.assertRaises(ValueError):
                server.command(10005, slots, image)
        for slots in (None, 3, 4):
            self.assertIn(server.IMAGE, server.command(10005, slots))
        with self.assertRaises(ValueError):
            server.command(8081, 4, IMAGE)

    def test_selector_affects_only_the_four_worker_route(self):
        with tempfile.TemporaryDirectory() as d:
            store = Path(d)
            (store / 'file').touch()
            selector = store / 'image-id'
            selector.write_text(IMAGE + '\n')
            selector.chmod(0o600)
            with patch.multiple(server, STORE=store, FILE='file', SIZE=0, DRAFT='file',
                                DRAFT_SIZE=0, OSMOS_ID=selector, OSMOS_STORE=store,
                                OSMOS_FILES=[('file', 0)]):
                self.assertIn(IMAGE, server.selected_command(10005, 4))
                for slots in (None, 3):
                    self.assertIn(server.IMAGE, server.selected_command(10005, slots))
                selector.chmod(0o644)
                with self.assertRaises(ValueError):
                    server.selected_command(10005, 4)
                selector.unlink()
                self.assertIn(server.IMAGE, server.selected_command(10005, 4))
                selector.symlink_to(store / 'missing')
                with self.assertRaises(ValueError):
                    server.selected_command(10005, 4)

    def test_offline_check_has_no_devices_or_router(self):
        with patch.object(subprocess, 'run') as run:
            install.check_image(IMAGE)
        args, = run.call_args.args
        self.assertEqual(args[-6:], [IMAGE, '--ctx', '262144', '--kv-tokens', '1048576', '--check'])
        self.assertIn('--network=none', args)
        self.assertFalse(any(a.startswith(('--device=', '--network=container:')) for a in args))
        self.assertTrue(run.call_args.kwargs['check'])

    def test_restore_refuses_active_workers_and_podman_errors(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, 'OSMOS_ID', Path(d) / 'image-id'):
            server.OSMOS_ID.write_text(IMAGE)
            with patch.object(subprocess, 'run') as run:
                for status in (0, 125):
                    run.return_value.returncode = status
                    with self.assertRaises(ValueError):
                        install.install(True)
                    self.assertEqual(server.OSMOS_ID.read_text(), IMAGE)
                run.return_value.returncode = 1
                install.install(True)
                self.assertFalse(server.OSMOS_ID.exists())

    def test_only_reusable_publisher_can_sign_and_push(self):
        workflow = (ROOT / '.github/workflows/build-libosmos.yml').read_text()
        build, rest = workflow.split('\n  publish:\n')
        publish, verify = rest.split('\n  verify:\n')
        self.assertIn('contents: read', build)
        self.assertIn('target: libosmos', publish)
        self.assertIn('uses: ./.github/workflows/publish.yml', publish)
        self.assertIn("github.event_name != 'pull_request'", publish)
        self.assertIn('github.event.repository.default_branch', publish)
        self.assertIn('needs.publish.outputs.digest', verify)
        self.assertIn('packages: read', verify)
        self.assertIn('podman pull', verify)
        self.assertIn('libosmos) image="ghcr.io/${GITHUB_REPOSITORY,,}-libosmos"',
                      (ROOT / '.github/workflows/publish.yml').read_text())
        for forbidden in ('packages: write', 'podman push', 'SIGNING_SECRET', 'download_models.py'):
            self.assertNotIn(forbidden, build + verify)
        container = (HERE / 'Containerfile').read_text()
        self.assertIn('FROM scratch', container)
        self.assertIn('USER 1000:1000', container)
        self.assertIn('"--host", "127.0.0.1"', container)
        self.assertRegex(container, r'@sha256:[a-f0-9]{64}')
        self.assertIn('sha256sum -c -', container)
