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
    @patch.object(swarm, 'worker_limit', return_value=3)
    def test_budget_reserves_answer_space_and_is_only_forwarded_to_gufo(self, _limit):
        for model in (swarm.PLANNER, swarm.WORKER, swarm.MUSE_WORKER):
            for limit in (1, 128, 32768):
                body = swarm.generation(model, limit)
                with self.subTest(model=model, limit=limit), patch.object(
                        swarm.urllib.request, 'build_opener') as build:
                    swarm.exchange('dummy', body, 30)
                    req = build.return_value.open.call_args.args[0]
                    flag = req.get_header('X-bf-passthrough-extra-params')
                    if model == swarm.MUSE_WORKER:
                        self.assertIsNone(flag)
                        self.assertNotIn('reasoning_budget_tokens', body)
                    else:
                        self.assertEqual(flag, 'true')
                        self.assertEqual(body['reasoning_budget_tokens'],
                                         min(limit * 3 // 4, 24576 if model == swarm.PLANNER else 12288))

    def test_worker_section_boundaries(self):
        for context, size in [(swarm.WORKER_CONTEXT, 236736), (swarm.MUSE_FALLBACK_CONTEXT, 40128)]:
            chunks = swarm.sections('x' * (size + 1), swarm.WORKER_OUTPUT, context)
            self.assertEqual(list(map(len, chunks)), [size, 1])

    def test_high_reasoning_on_all_internal_routes(self):
        response = dict(choices=[dict(message=dict(content='ok'), finish_reason='stop')],
                        usage=dict(prompt_tokens=2, completion_tokens=3))
        for model in (swarm.PLANNER, swarm.WORKER, swarm.MUSE_WORKER):
            limit = swarm.COORDINATOR_OUTPUT if model == swarm.PLANNER else swarm.WORKER_OUTPUT
            with self.subTest(model=model), patch.object(
                    swarm, 'exchange', return_value=io.StringIO(json.dumps(response))) as exchange:
                swarm.complete('dummy', model, 'test', limit)
                body = exchange.call_args.args[1]
                self.assertEqual(body['reasoning_effort'], 'high')
                self.assertEqual(body['max_tokens'], 32768 if model == swarm.PLANNER else 16384)
                self.assertEqual(body.get('reasoning_budget_tokens'),
                                 {swarm.PLANNER: 24576, swarm.WORKER: 12288}.get(model))
                if model == swarm.PLANNER:
                    self.assertEqual([m['role'] for m in body['messages']], ['user'])
                else:
                    self.assertEqual(body['messages'][0],
                                     dict(role='system', content=swarm.WORKER_INSTRUCTIONS))
                    self.assertNotIn('tools', body)

    def test_cli_reads_past_former_character_limit(self):
        task = 'hello ' * 4000 + 'final question'
        with patch.object(sys, 'stdin', io.StringIO(task)), patch.object(sys, 'argv', ['swarm']), \
                patch.object(swarm, 'client_key', return_value='dummy'), patch.object(swarm, 'worker_limit', return_value=4), \
                patch.object(swarm, 'run', return_value=('ok', {})) as run, patch('builtins.print'):
            swarm.main()
        self.assertEqual(run.call_args.args[0], task)

    def test_sections_preserve_unicode_and_worker_budget(self):
        task = '🙂🍏漢字' * 21000 + '\n' + 'y' * 70000
        for tokens in (32, 512, 2048, swarm.WORKER_OUTPUT):
            chunks = swarm.sections(task, tokens)
            self.assertEqual(''.join(chunks), task)
            self.assertGreater(len(chunks), 1)
            for chunk in chunks:
                self.assertLessEqual(len(chunk.encode()) + 4 * swarm.MAX_ASSIGNMENT + 1024 + tokens,
                                     swarm.WORKER_CONTEXT)

    def test_muse_budget_follows_installed_engine_even_for_one_assignment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            worker = swarm.MUSE_WORKER
            marker = Path(tmp) / '.local/share/ai-box/libosmos/image-id'
            marker.parent.mkdir(parents=True)
            self.assertEqual(swarm.worker_context(worker, 4), 65536)
            marker.write_text('a' * 64)
            self.assertEqual(swarm.worker_context(worker, 4), 262144)
            self.assertEqual(swarm.worker_context(worker, 3), 65536)
            self.assertEqual(swarm.worker_context(swarm.WORKER, 4), 262144)
            args = ['swarm', '--engine', 'muse', '--workers', '1']
            source = 'x' * 236736
            meta = dict(truncated=False, output_tokens=1)
            with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(source)), \
                    patch.object(swarm, 'worker_limit', return_value=4), \
                    patch.object(swarm, 'client_key', return_value='dummy'), patch('builtins.print'), \
                    patch.object(swarm, 'complete', side_effect=[('["read"]', meta), ('ok', meta),
                                                               ('summary', meta)]) as ask:
                swarm.main()
            self.assertIn(source, ask.call_args_list[1].args[2])
            self.assertEqual([call.kwargs['timeout'] for call in ask.call_args_list], [7220] * 3)
            marker.unlink()
            self.assertEqual(swarm.worker_context(worker, 4), 65536)

    def test_invalid_section_stops_before_any_worker_call(self):
        for bad in ('0: first', '20: second', 'wrong', '1: '):
            with patch.object(swarm, 'complete', return_value=(json.dumps(['1: read', bad]), {})) as ask:
                with self.assertRaises(ValueError):
                    swarm.run('x' * 300000, 2, 512, ask)
                ask.assert_called_once()

    def test_gateway_budget_counts_encoded_body(self):
        with patch.object(swarm, 'MAX_BODY', 2048), patch.object(swarm.urllib.request, 'build_opener') as build:
            with self.assertRaises(swarm.TooLarge):
                swarm.complete('key', swarm.PLANNER, '🙂' * 500, 128)
            build.assert_not_called()

    def test_worker_limit_tracks_the_installed_router(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            self.assertEqual(swarm.worker_limit(), 4)
            catalog = Path(tmp) / '.config/ai-box/llama-swap/config.json'
            catalog.parent.mkdir(parents=True)
            for slots in (3, 10, 21):
                catalog.write_text(json.dumps({'models': {swarm.WORKER_ID: {'concurrencyLimit': slots}}}))
                self.assertEqual(swarm.worker_limit(), min(4, slots))

    def test_cli_selects_installed_muse_pool_and_rejects_excess(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)), \
                patch.object(swarm, 'client_key', return_value='dummy'), patch.object(swarm, 'run',
                return_value=('ok', {})) as run, patch('builtins.print'), patch.object(sys, 'stderr', io.StringIO()):
            catalog = Path(tmp) / '.config/ai-box/llama-swap/config.json'
            catalog.parent.mkdir(parents=True)
            self.assertEqual(swarm.worker_limit(swarm.MUSE_WORKER), 0)
            self.assertEqual(swarm.select_worker(), (swarm.WORKER, 4))
            self.assertEqual(swarm.select_worker('muse'), (swarm.MUSE_WORKER, 0))
            for slots in (4, 3):
                catalog.write_text(json.dumps({'alternateWorker': swarm.MUSE_ID,
                    'models': {swarm.MUSE_ID: {'concurrencyLimit': slots},
                               swarm.WORKER_ID: {'concurrencyLimit': 2}}}))
                for flags, expected in [([], swarm.MUSE_WORKER), (['--engine', 'qwen4'], swarm.WORKER)]:
                    with patch.object(sys, 'argv', ['swarm', *flags]), patch.object(sys, 'stdin', io.StringIO('task')):
                        swarm.main()
                        self.assertEqual(run.call_args.kwargs['worker'], expected)
                argv = ['swarm', '--engine', 'muse']
                with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO('task')):
                    swarm.main()
                    self.assertEqual(run.call_args.args[1], slots)
                    self.assertEqual(run.call_args.kwargs['worker'], swarm.MUSE_WORKER)
                with patch.object(sys, 'argv', argv + ['--workers', str(slots + 1)]), self.assertRaises(SystemExit):
                    swarm.main()

    def test_cli_uses_internal_key_only_with_swarm_api(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            cfg = Path(tmp) / '.config/ai-box'
            (cfg / 'bifrost').mkdir(parents=True)
            (cfg / 'bifrost/client-key').write_text('general')
            (cfg / 'bifrost/swarm-client-key').write_text('internal')
            for enabled, expected in [(True, 'internal'), (False, 'general')]:
                (cfg / 'bifrost-backend.json').write_text(json.dumps({'swarm': enabled}))
                self.assertEqual(swarm.client_key(), expected)

    def test_profile_changes_are_scoped_and_repeatable(self):
        catalog = json.loads((ROOT / 'examples/ai-box/llama-swap/config.json').read_text())
        worker = json.loads((ROOT / 'workloads/gufo/profiles/qwen4-35b-a3b.json').read_text())
        nemo = json.loads((ROOT / 'workloads/gufo/profiles' / (swarm.NEMO + '.json')).read_text())
        profiles = {'models': {swarm.NEMO: nemo, swarm.QWEN: worker, 'other': {'sessions': 1}}}
        route = json.loads((ROOT / 'examples/ai-box/bifrost-backend.json').read_text())
        for invalid in (dict(context=65536), dict(speculative='off'), dict(drafter=''),
                        dict(model='UD-Q8_K_XL/old.gguf')):
            wrong = copy.deepcopy(profiles)
            wrong['models'][swarm.NEMO].update(invalid)
            with self.assertRaisesRegex(ValueError, 'Gufo NemoChonk Q4 MTP'):
                configure.pair(catalog, wrong, route)
        catalog['coResident'] = [swarm.NEMO, swarm.QWEN]
        catalog['models'][swarm.QWEN]['concurrencyLimit'] = 10
        worker['ttl'] = 300
        catalog['models'][swarm.QWEN]['ttl'] = 300
        configure.pair(catalog, profiles, route)
        self.assertEqual(catalog['coResident'], [swarm.NEMO, swarm.WORKER_ID])
        self.assertEqual(catalog['models'][swarm.NEMO]['ttl'], 0)
        self.assertNotIn('concurrencyLimit', catalog['models'][swarm.QWEN])
        alias = catalog['models'][swarm.WORKER_ID]
        self.assertEqual(alias['ttl'], 0)
        self.assertEqual(catalog['models'][swarm.QWEN]['ttl'], 300)
        self.assertEqual(alias['concurrencyLimit'], 4)
        self.assertIn('--worker-sessions 4', alias['cmd'])
        self.assertIn(swarm.WORKER_ID, route['providers']['local-agent']['models'])
        self.assertEqual((worker['sessions'], worker['context']), (2, 1048576))
        original = copy.deepcopy((catalog, profiles, route))
        configure.pair(catalog, profiles, route)
        self.assertEqual((catalog, profiles, route), original)
        with self.assertRaises(ValueError):
            configure.pair(catalog, profiles, route, slots=5)
        configure.pair(catalog, profiles, route, slots=3)
        self.assertEqual(catalog['models'][swarm.WORKER_ID]['concurrencyLimit'], 3)
        self.assertEqual(worker['sessions'], 2)
        catalog['models'][swarm.WORKER_ID]['cmd'] = 'other'
        with self.assertRaises(ValueError):
            configure.pair(catalog, profiles, route)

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
