"""Check the offline vLLM probe without downloading weights or using a GPU."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', sys.path.copy()):
    from workloads.vllm import nemochonk


class NemoChonkProbe(unittest.TestCase):
    def test_release_and_native_context(self):
        spec = nemochonk.profile()
        self.assertEqual((spec['context'], spec['sessions']), (1048576, 1))
        self.assertEqual(sum(f['size'] for f in spec['files']), 53382844864)
        for f in spec['files']:
            self.assertEqual(f['repo'], 'unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF')
            self.assertTrue(f['path'].startswith('UD-Q4_K_XL/'))
        self.assertRegex(nemochonk.IMAGE, r'^docker\.io/kyuz0/vllm-therock-gfx1151@sha256:[0-9a-f]{64}$')

    def test_incomplete_or_mixed_release_is_rejected(self):
        for change in ('missing', 'mixed'):
            spec = nemochonk.profile()
            if change == 'missing':
                spec['files'].pop()
            else:
                spec['files'][1]['revision'] = '0' * 40
            with patch.object(nemochonk.gufo_profiles, 'read', return_value=spec):
                with self.assertRaises(ValueError):
                    nemochonk.profile()

    def test_both_shards_verified_before_isolated_run(self):
        spec = nemochonk.profile()
        with patch.object(nemochonk.download, 'verified', side_effect=[True, False]):
            with self.assertRaisesRegex(ValueError, 'corrupt shard'):
                nemochonk.probe_command(spec)
        with patch.object(nemochonk.download, 'verified', return_value=True):
            cmd = nemochonk.probe_command(spec)
        self.assertIn('--network=none', cmd)
        self.assertIn('--pull=never', cmd)
        self.assertIn('--read-only', cmd)
        self.assertIn('--cap-drop=all', cmd)
        self.assertIn('--security-opt=label=type:strix_rocm.process', cmd)
        self.assertIn(f'{Path("/var/models/llm") / nemochonk.MODEL}:/models:ro,Z', cmd)
        self.assertEqual(cmd[-3:], ['/models/' + spec['model'], '1048576', '1'])
        compile(cmd[-4], 'generate.py', 'exec')
