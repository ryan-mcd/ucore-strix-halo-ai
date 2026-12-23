"""Test the rootless speech installer without downloading weights or images."""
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
SOURCE = ROOT / 'workloads/cohere-npu'
with patch.object(sys, 'path', [str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    import bifrost
    spec = importlib.util.spec_from_file_location('speech_install', SOURCE / 'install.py')
    speech = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(speech)


class SpeechInstallation(unittest.TestCase):
    image = 'ghcr.io/ryan-mcd/ucore-strix-halo-ai-cohere-npu'
    digest = 'sha256:' + 'a' * 64

    def test_single_container_private_network_and_mounts(self):
        unit = (SOURCE / speech.ENGINE).read_text()
        self.assertEqual(list(SOURCE.glob('*.container')), [SOURCE / speech.ENGINE])
        self.assertIn(f'Image={self.image}:latest', unit)
        for setting in ('UserNS=keep-id', 'NoNewPrivileges=true', 'DropCapability=all',
                        'ReadOnly=true', 'Pull=never', 'MemorySwapMax=0', 'LimitCORE=0',
                        'SecurityLabelType=strix_npu.process', 'ExecStartPost=', 'grep -qx 401',
                        'AddDevice=/dev/accel/accel0', '/speech-key:/etc/ai-box-speech-key:ro,Z',
                        '/var/models/stt/cohere-transcribe-2-nano:/models:ro,Z'):
            self.assertIn(setting, unit)
        for setting in ('ai-box-bifrost.service', 'podman.sock', 'Network=host',
                        'ai-box-speech-api', '.local/share/ai-box/speech'):
            self.assertNotIn(setting, unit)
        self.assertEqual([line for line in unit.splitlines() if line.startswith('PublishPort=')],
                         ['PublishPort=127.0.0.1:9070:9070'])

    def test_ci_separates_image_build_and_trusted_publication(self):
        workflows = ROOT / '.github/workflows'
        ci = (workflows / 'build-cohere-npu.yml').read_text()
        build, publish = ci.split('\n  publish:\n')
        self.assertIn('workloads/cohere-npu/Containerfile workloads/cohere-npu', build)
        self.assertIn('workloads/cohere-npu/check_image.py', build)
        self.assertIn('ghcr.io/${GITHUB_REPOSITORY,,}-cohere-npu', build)
        self.assertNotIn('SIGNING_SECRET', build)
        self.assertNotIn('packages: write', build)
        self.assertIn("github.event_name != 'pull_request'", publish)
        self.assertIn('target: cohere-npu', publish)
        self.assertIn('target: coreos', (workflows / 'build.yml').read_text())
        signer = (workflows / 'publish.yml').read_text()
        self.assertNotIn('actions/checkout', signer)
        self.assertIn('artifact-ids: ${{ inputs.artifact-id }}', signer)
        self.assertIn('cohere-npu) image="ghcr.io/${GITHUB_REPOSITORY,,}-cohere-npu"', signer)
        self.assertLess(signer.index('cosign verify'), signer.index('docker://${reference}'))
        self.assertNotIn('cohere-npu', (ROOT / 'Containerfile').read_text())
        self.assertEqual((SOURCE / '.containerignore').read_text().splitlines(),
                         ['*', '!Containerfile', '!server.py'])
        recipe = (SOURCE / 'Containerfile').read_text()
        self.assertIn('sha256sum -c -', recipe)
        self.assertIn('COPY server.py ', recipe)
        self.assertNotIn('flm pull', recipe)

    def test_explicit_digest_and_fail_closed_resolution(self):
        unit = (SOURCE / speech.ENGINE).read_text()
        with patch.object(subprocess, 'run') as pull, \
                patch.object(subprocess, 'check_output', return_value=self.digest) as inspect:
            for invalid in ('', 'latest', 'sha256:short', 'sha256:' + 'Z' * 64):
                with self.assertRaises(ValueError):
                    speech.pull_image(unit, invalid)
            pull.assert_not_called()
            pinned, rendered = speech.pull_image(unit, self.digest)
            self.assertEqual(pinned, self.image + '@' + self.digest)
            pull.assert_called_once_with(['podman', 'pull', '--quiet', pinned], check=True)
            self.assertIn('Image=' + pinned, rendered)
            self.assertNotIn(':latest', rendered)
            for result in ('', 'sha256:' + 'b' * 64):
                inspect.return_value = result
                with self.assertRaisesRegex(ValueError, 'digest'):
                    speech.pull_image(unit, self.digest)

    @unittest.skipUnless(Path('/usr/lib/systemd/user-generators/podman-user-generator').exists(),
                         'Podman user generator unavailable')
    def test_generated_unit_exposes_only_the_authenticated_api(self):
        result = subprocess.run(['/usr/lib/systemd/user-generators/podman-user-generator',
                                 '--user', '--dryrun'], capture_output=True, text=True,
                                env=dict(os.environ, QUADLET_UNIT_DIRS=str(SOURCE)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'--group-add[= ]keep-groups(?: |$)')
        self.assertEqual(result.stdout.count('--publish '), 1)
        self.assertIn('--publish 127.0.0.1:9070:9070', result.stdout)
        self.assertNotIn('52625', result.stdout)

    def test_install_keeps_existing_route_and_pulls_before_activation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            storage = home / 'models'
            storage.mkdir(mode=0o700)
            root = home / '.config/ai-box'
            root.mkdir(parents=True)
            route = root / 'bifrost-backend.json'
            original = json.loads((ROOT / 'examples/routes/swap-only.json').read_text())
            route.write_text(json.dumps(original))
            commands = []

            def run(args, **options):
                commands.append(args)
                return subprocess.CompletedProcess(args, 1 if 'is-active' in args else 0)

            mask = os.umask(0o077)
            self.addCleanup(os.umask, mask)
            with patch.object(Path, 'home', return_value=home), patch.object(speech, 'STORAGE', storage), \
                    patch.object(os, 'access', return_value=True), patch.object(subprocess, 'run', run), \
                    patch.object(subprocess, 'check_output', return_value=self.digest + '\n'):
                speech.install()
                with self.assertRaisesRegex(ValueError, 'Existing unit'):
                    speech.install()
            self.assertEqual(json.loads(route.read_text()), dict(original, speech=True))
            self.assertEqual(route.stat().st_mode & 0o777, 0o600)
            unit = home / '.config/containers/systemd' / speech.ENGINE
            pinned = self.image + '@' + self.digest
            self.assertIn('Image=' + pinned, unit.read_text())
            self.assertNotIn(':latest', unit.read_text())
            self.assertFalse((home / '.local/share/ai-box/speech').exists())
            setup = [cmd for cmd in commands if cmd[0] == 'podman']
            self.assertEqual(len(setup), 2)
            self.assertEqual(setup[0], ['podman', 'pull', '--quiet', self.image + ':latest'])
            self.assertEqual(setup[1][:2], ['podman', 'run'])
            self.assertIn(pinned, setup[1])
            self.assertIn('--pull=never', setup[1])
            self.assertIn('flm pull cohere-transcribe2:nano', setup[1][-1])
            self.assertNotIn('speech-key', ' '.join(setup[1]))
            self.assertNotIn('--device', ' '.join(setup[1]))
            self.assertEqual(commands[-2:], [['systemctl', '--user', 'start', 'ai-box-speech.service'],
                                             ['systemctl', '--user', 'restart', 'ai-box-bifrost.service']])
