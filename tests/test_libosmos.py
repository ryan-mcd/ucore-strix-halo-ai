"""Rootless Muse worker selection and container contract, without hardware."""
import hashlib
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
    from workloads.libosmos import install, inventory, sources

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
        self.assertFalse(config['vision']['fetch_urls'])
        self.assertEqual(config['vision']['tokens'], 1024)
        config['mmproj'] = config['vision']['mmproj']
        for asset, prop in zip(assets, ('model', 'drafter', 'mmproj'), strict=True):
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
        self.assertEqual(args.count('--volume'), 2)
        self.assertIn(f"{server.OSMOS_ID.with_name('osmos.json')}:/etc/osmos.json:ro,Z", args)
        self.assertFalse(any(a.startswith(('--publish', '--privileged', '--security-opt=seccomp=')) for a in args))
        self.assertEqual({a for a in args if a.startswith('--device=')},
                         {'--device=/dev/kfd', '--device=/dev/dri/renderD128'})

    def test_native_profile_shares_image_but_has_its_own_container(self):
        args = server.command(10005, None, IMAGE, native_osmos=True)
        self.assertEqual(args[-7:], [IMAGE, '--ctx', '1048576', '--kv-tokens', '1048576', '--port', '10005'])
        self.assertEqual(args[args.index('--name') + 1], server.CONTAINER)
        self.assertIn(f'{server.OSMOS_STORE}:/models:ro,Z', args)
        with self.assertRaises(ValueError):
            server.command(10005, 4, IMAGE, native_osmos=True)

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
                self.assertIn(IMAGE, server.selected_command(10005, None, libosmos=True))
                for slots in (None, 3):
                    self.assertIn(server.IMAGE, server.selected_command(10005, slots))
                selector.chmod(0o644)
                with self.assertRaises(ValueError):
                    server.selected_command(10005, 4)
                selector.unlink()
                for slots in (None, 4):
                    with self.assertRaises(FileNotFoundError):
                        server.selected_command(10005, slots, libosmos=True)
                self.assertIn(server.IMAGE, server.selected_command(10005, 4))
                selector.symlink_to(store / 'missing')
                with self.assertRaises(ValueError):
                    server.selected_command(10005, 4)

    def test_installer_resolves_signed_release_to_local_id(self):
        self.assertRegex(install.IMAGE, r'^ghcr\.io/ryan-mcd/ucore-strix-halo-ai-libosmos@sha256:[a-f0-9]{64}$')
        digest = install.IMAGE.split('@')[1]
        with patch.object(subprocess, 'run') as run, patch.object(subprocess, 'check_output') as inspect:
            inspect.return_value = f'{digest} {IMAGE}\n'
            self.assertEqual(install.pull_image(), IMAGE)
            run.assert_called_once_with([server.PODMAN, 'pull', '--policy=missing', install.IMAGE], check=True)
            self.assertEqual(inspect.call_args.args[0][-1], install.IMAGE)
            for reply in (f'sha256:{"0"*64} {IMAGE}', f'{digest} latest', ''):
                inspect.return_value = reply
                with self.assertRaises(ValueError):
                    install.pull_image()

    def test_no_local_fallback_or_mutable_release(self):
        with patch.object(subprocess, 'run') as run, patch.object(subprocess, 'check_output') as inspect:
            with patch.object(install, 'IMAGE', 'ghcr.io/ryan-mcd/ucore-strix-halo-ai-libosmos:latest'):
                with self.assertRaises(ValueError):
                    install.pull_image()
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(125, 'pull')
            with self.assertRaises(subprocess.CalledProcessError):
                install.pull_image()
            inspect.assert_not_called()

    def test_failed_upgrade_preserves_existing_launcher_and_selector(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            selector = home / 'libosmos/image-id'
            launcher = home / '.local/bin/serve-muse'
            catalog = home / '.config/ai-box/llama-swap/config.json'
            profile = dict(cmd='./.local/bin/serve-muse --worker-slots 4 ${PORT}',
                           network='router', concurrencyLimit=4)
            for file, content in [(selector, 'b' * 64), (launcher, 'original'),
                                  (catalog, json.dumps({'models': {server.WORKER: profile}}))]:
                file.parent.mkdir(parents=True)
                install.bifrost.private_write(file, content)
            with (patch.object(Path, 'home', return_value=home),
                  patch.object(server, 'OSMOS_ID', selector),
                  patch.object(server, 'OSMOS_STORE', home / 'models/muse'),
                  patch.object(install.download, 'verified', return_value=True),
                  patch.object(install, 'idle') as idle,
                  patch.object(install, 'pull_image') as pull,
                  patch.object(install, 'check_image') as check):
                pull.side_effect = ValueError('bad digest')
                with self.assertRaisesRegex(ValueError, 'bad digest'):
                    install.install(False)
                check.assert_not_called()
                pull.side_effect = None
                pull.return_value = IMAGE
                check.side_effect = ValueError('tokenizer failed')
                with self.assertRaisesRegex(ValueError, 'tokenizer failed'):
                    install.install(False)
                check.side_effect = None
                idle.side_effect = [None, None, ValueError('worker started')]
                with self.assertRaisesRegex(ValueError, 'worker started'):
                    install.install(False)
                self.assertEqual(selector.read_text(), 'b' * 64)
                self.assertEqual(launcher.read_text(), 'original')
                idle.side_effect = None
                install.install(False)
                self.assertEqual(selector.read_text().strip(), IMAGE)
                self.assertEqual((selector.parent / 'previous-launcher').read_text(), 'original')
                self.assertEqual(launcher.stat().st_mode & 0o777, 0o700)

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

    def test_locked_sources_match_the_reviewed_runtime(self):
        entries = json.loads((HERE / 'sources.json').read_text())
        for name, item in entries.items():
            self.assertEqual(Path(name).name, name)
            self.assertTrue(item['url'].startswith('https://'))
            self.assertRegex(item['sha256'], '^[0-9a-f]{64}$')
        for prefix in ('gcc-14_', 'glibc_'):
            for pattern in ('.orig.tar.', '.debian.tar.', '.dsc'):
                self.assertTrue(any(k.startswith(prefix) and pattern in k for k in entries))
        for prefix in ('TheRock-', 'llvm-LICENSE', 'clang-LICENSE', 'shared_kpack_LICENSE',
                       'elfutils-', 'numactl-', 'libdrm-', 'xz-', 'zstd-', 'bzip2-', 'zlib-'):
            self.assertTrue(any(k.startswith(prefix) for k in entries))

    def test_corrupt_source_cache_fails_before_build(self):
        with tempfile.TemporaryDirectory() as d, patch.object(sources, 'CACHE', Path(d)):
            archive = Path(d) / 'library.tar.gz'
            archive.write_bytes(b'example')
            lock = {archive.name: {'sha256': hashlib.sha256(b'example').hexdigest()}}
            sources.fetch(lock)
            archive.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Wrong SHA-256'):
                sources.fetch(lock)

    def test_unreviewed_library_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            (directory / 'ROCm').mkdir()
            for name in ('LICENSE', 'libevt', 'stb', 'ROCm/NOTICES.txt', 'NOTICE'):
                (directory / name).write_text('test')
            (directory / 'ubuntu-packages').touch()
            (directory / 'sources.json').write_bytes((HERE / 'sources.json').read_bytes())
            sums = directory / 'SHA256SUMS'
            sums.write_text('0' * 64 + '  lib/unknown.so.1\n')
            with self.assertRaisesRegex(KeyError, 'unknown.so'):
                inventory.inventory(directory)
            sums.write_text('')
            with self.assertRaisesRegex(ValueError, 'Missing runtime libraries'):
                inventory.inventory(directory)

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
