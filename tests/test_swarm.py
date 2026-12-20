"""Test paired routing and fan-out without a live serving account."""
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'workloads/swarm'), *sys.path]):
    import configure
    import swarm


class Swarm(unittest.TestCase):
    def test_cli_reads_past_former_character_limit(self):
        task = 'hello ' * 4000 + 'final question'
        with patch.object(sys, 'stdin', io.StringIO(task)), patch.object(sys, 'argv', ['swarm']), \
                patch.object(Path, 'read_text', return_value='dummy'), patch.object(swarm, 'worker_limit', return_value=4), \
                patch.object(swarm, 'run', return_value=('ok', {})) as run, patch('builtins.print'):
            swarm.main()
        self.assertEqual(run.call_args.args[0], task)

    def test_sections_preserve_unicode_and_worker_budget(self):
        task = '🙂🍏漢字' * 11000 + '\n' + 'y' * 70000
        for tokens in (32, 512, 2048):
            chunks = swarm.sections(task, tokens)
            self.assertEqual(''.join(chunks), task)
            self.assertGreater(len(chunks), 1)
            for chunk in chunks:
                self.assertLessEqual(len(chunk.encode()) + 4 * swarm.MAX_ASSIGNMENT + 1024 + tokens,
                                     swarm.WORKER_CONTEXT)

    def test_invalid_section_stops_before_any_worker_call(self):
        for bad in ('0: first', '20: second', 'wrong', '1: '):
            with patch.object(swarm, 'complete', return_value=(json.dumps(['1: read', bad]), {})) as ask:
                with self.assertRaises(ValueError):
                    swarm.run('x' * 80000, 2, 512, ask)
                ask.assert_called_once()

    def test_gateway_budget_counts_encoded_body(self):
        with patch.object(swarm, 'MAX_BODY', 2048), patch.object(swarm.urllib.request, 'build_opener') as build:
            with self.assertRaises(swarm.TooLarge):
                swarm.complete('key', swarm.PLANNER, '🙂' * 500, 128)
            build.assert_not_called()

    def test_worker_limit_tracks_the_installed_router(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            self.assertEqual(swarm.worker_limit(), 10)
            catalog = Path(tmp) / '.config/ai-box/llama-swap/config.json'
            catalog.parent.mkdir(parents=True)
            for slots in (3, 10, 21):
                catalog.write_text(json.dumps({'models': {swarm.QWEN: {'concurrencyLimit': slots}}}))
                self.assertEqual(swarm.worker_limit(), slots)

    def test_profile_changes_are_scoped_and_repeatable(self):
        catalog = json.loads((ROOT / 'examples/ai-box/llama-swap/config.json').read_text())
        worker = json.loads((ROOT / 'workloads/gufo/profiles/qwen4-35b-a3b.json').read_text())
        profiles = {'models': {swarm.QWEN: worker, 'other': {'sessions': 1}}}
        configure.pair(catalog, profiles)
        self.assertEqual(catalog['coResident'], [swarm.NEMO, swarm.QWEN])
        self.assertEqual(catalog['models'][swarm.NEMO]['ttl'], 0)
        self.assertEqual(catalog['models'][swarm.QWEN]['concurrencyLimit'], 10)
        self.assertEqual(worker['sessions'], 10)
        self.assertEqual(profiles['models']['other'], {'sessions': 1})
        original = copy.deepcopy((catalog, profiles))
        configure.pair(catalog, profiles)
        self.assertEqual((catalog, profiles), original)
        configure.pair(catalog, profiles, slots=8)
        self.assertEqual(worker['sessions'], 8)
        self.assertEqual(catalog['models'][swarm.QWEN]['concurrencyLimit'], 8)
        worker['context'] *= 2
        with self.assertRaises(ValueError):
            configure.pair(catalog, profiles)

    def test_untrusted_plan_cannot_select_models_or_expand_work(self):
        for bad in ['["same"," SAME "]', '{"cmd":"cmd"}', '[1,2]', '[]', '["only"]',
                    '["a","b","c"]', '["a",""]', 'not json']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                swarm.tasks(bad, 2)

    def test_plan_fan_out_and_synthesis(self):
        calls = []
        barrier = threading.Barrier(3, timeout=5)

        def ask(model, prompt, limit):
            calls.append(model)
            meta = dict(truncated=False, output_tokens=6)
            if len(calls) == 1:
                return '["A","B","C"]', meta
            if model == swarm.WORKER:
                barrier.wait()
                return 'worker result', meta
            self.assertEqual(prompt.count('worker result'), 3)
            return 'final', meta

        answer, metrics = swarm.run('task', 3, 64, ask)
        self.assertEqual(answer, 'final')
        self.assertEqual(calls, [swarm.PLANNER] + [swarm.WORKER] * 3 + [swarm.PLANNER])
        self.assertEqual(len(metrics['worker_usage']), 3)
        self.assertNotIn('worker result', json.dumps(metrics))
