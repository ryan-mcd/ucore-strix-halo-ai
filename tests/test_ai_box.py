"""Host preflight diagnostics."""
import importlib.machinery
import importlib.util
from pathlib import Path
import tomllib
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
loader=importlib.machinery.SourceFileLoader('ai_box',str(ROOT/'system_files/usr/bin/ai-box'))
spec=importlib.util.spec_from_loader(loader.name,loader)
box=importlib.util.module_from_spec(spec)
loader.exec_module(box)


class GttProfile(unittest.TestCase):
    def test_bootc_requests_116_gib_through_ttm(self):
        path = ROOT / 'system_files/usr/lib/bootc/kargs.d/90-ai-box-gtt.toml'
        profile = tomllib.loads(path.read_text())
        self.assertEqual(profile['match-architectures'], ['x86_64'])
        size = 116 * 1024**3
        self.assertEqual(profile['kargs'], [f'ttm.pages_limit={size // 4096}'])


class DoctorPreflight(unittest.TestCase):
    def setUp(self):
        self.files = {
            '/proc/meminfo': 'MemTotal: 134217728 kB\nMemAvailable: 125829120 kB\n',
            '/proc/cmdline': 'quiet',
            '/sys/fs/selinux/enforce': '1\n',
            '/sys/class/drm/renderD128/device/vendor': '0x1002\n',
            '/sys/class/drm/renderD128/device/mem_info_gtt_total': '67147399168\n',
            '/sys/module/ttm/parameters/pages_limit': '33554432\n',
            '/sys/module/amdgpu/parameters/gttsize': '-1\n',
        }

    def report(self, missing_tools=()):
        def read(path, *args, **kwargs):
            value = self.files[str(path)]
            if isinstance(value, Exception):
                raise value
            return value

        with patch.object(box.platform, 'system', return_value='Linux'), \
             patch.object(box.platform, 'machine', return_value='x86_64'), \
             patch.object(Path, 'read_text', autospec=True, side_effect=read), \
             patch.object(Path, 'exists', return_value=True), \
             patch.object(Path, 'glob', return_value=[Path('/dev/dri/renderD128')]), \
             patch.object(box.os, 'access', return_value=True), \
             patch.object(box.os, 'geteuid', return_value=1000), \
             patch.object(box.shutil, 'which', side_effect=lambda name: None if name in missing_tools else '/usr/bin/tool'):
            return box.doctor()

    def test_readable_optional_parameters_are_reported(self):
        report = self.report()
        self.assertEqual(report['ttm.pages_limit'], '33554432')
        self.assertEqual(report['amdgpu.gttsize'], '-1')
        self.assertEqual(report['render_devices'][0]['gtt_total_bytes'], 67147399168)
        self.assertEqual(report['model_storage']['path'], '/var/models')
        self.assertTrue(report['ready'])

    def test_unavailable_gtt_size_is_informational(self):
        for value in (PermissionError(), FileNotFoundError(), 'unknown'):
            self.files['/sys/class/drm/renderD128/device/mem_info_gtt_total'] = value
            report = self.report()
            self.assertIsNone(report['render_devices'][0]['gtt_total_bytes'])
            self.assertTrue(report['ready'])

    def test_pasta_is_required_and_removed_slirp_is_not_a_prerequisite(self):
        report = self.report(missing_tools={'slirp4netns'})
        self.assertTrue(report['ready'])
        self.assertNotIn('slirp4netns', report['tools'])
        report = self.report(missing_tools={'pasta'})
        self.assertFalse(report['ready'])
        self.assertFalse(report['tools']['pasta'])

    def test_permission_denied_on_either_optional_parameter_preserves_report(self):
        for module, name in [('ttm', 'pages_limit'), ('amdgpu', 'gttsize')]:
            path = f'/sys/module/{module}/parameters/{name}'
            with self.subTest(path=path):
                original = self.files[path]
                self.files[path] = PermissionError(13, 'Permission denied', path)
                report = self.report()
                self.assertEqual(report[f'{module}.{name}'], 'permission denied (optional diagnostic)')
                self.assertTrue(report['ready'])
                self.assertEqual(report['mem_total_gib'], 128)
                self.assertTrue(report['render_devices'][0]['accessible'])
                self.files[path] = original

    def test_missing_optional_parameters_are_not_exposed(self):
        for module, name in [('ttm', 'pages_limit'), ('amdgpu', 'gttsize')]:
            self.files[f'/sys/module/{module}/parameters/{name}'] = FileNotFoundError()
        report = self.report()
        self.assertEqual(report['ttm.pages_limit'], 'not exposed')
        self.assertEqual(report['amdgpu.gttsize'], 'not exposed')
        self.assertTrue(report['ready'])

    def test_optional_parameter_io_error_is_reported(self):
        self.files['/sys/module/amdgpu/parameters/gttsize'] = OSError(5, 'Input/output error')
        report = self.report()
        self.assertIn('Input/output error', report['amdgpu.gttsize'])
        self.assertTrue(report['ready'])

    def test_unreadable_optional_parameter_does_not_bypass_required_checks(self):
        self.files['/sys/module/amdgpu/parameters/gttsize'] = PermissionError()
        for path, value in [('/sys/fs/selinux/enforce', '0'),
                            ('/sys/class/drm/renderD128/device/vendor', '0x8086'),
                            ('/proc/cmdline', 'amd_iommu=off')]:
            with self.subTest(path=path):
                original = self.files[path]
                self.files[path] = value
                self.assertFalse(self.report()['ready'])
                self.files[path] = original
