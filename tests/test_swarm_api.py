"""Exercise the gateway policy, operator install and HTTP adapter without a GPU."""
import ast
import base64
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'workloads/swarm'),
                               str(ROOT / 'system_files/usr/share/ai-box'), *sys.path]):
    import api
    import configure
    import bifrost
    import coordinator
    import install_api
    import llama_swap
    import swarm
    import verify_delegation as probe
    import verify_vision as visual
    import vision


WORKER_META = dict(truncated=False, input_tokens=10, output_tokens=3, seconds=1.5, cached_tokens=4)
NEMO_PROFILE = json.loads((ROOT / 'workloads/gufo/profiles' / (swarm.NEMO + '.json')).read_text())


class SwarmRoute(unittest.TestCase):
    def test_direct_requests_use_worker_ports_and_separate_native_profiles(self):
        route = json.loads((ROOT / 'examples/routes/swap-only.json').read_text())
        catalog = json.loads((ROOT / 'examples/ai-box/llama-swap/config.json').read_text())
        profile = json.loads((ROOT / 'workloads/gufo/profiles/qwen4-35b-a3b.json').read_text())
        configure.pair(catalog, {'models': {swarm.QWEN: profile, swarm.NEMO: NEMO_PROFILE}}, route)
        configure.add_muse(catalog, route, 4)
        route['swarm'] = True
        original = copy.deepcopy((catalog, route))
        for _ in range(2):
            configure.direct_routes(catalog, route, True)
        example = ROOT / 'examples/shared-workers'
        self.assertEqual(catalog, json.loads((example / 'llama-swap/config.json').read_text()))
        self.assertEqual(route, json.loads((example / 'bifrost-backend.json').read_text()))
        config, auth, launchers = llama_swap.render(route, catalog, 'test')
        self.assertTrue(config['includeAliasesInList'])
        self.assertEqual(len(launchers), len(original[0]['models']) + 1)
        self.assertEqual(config['routing'], llama_swap.render(original[1], original[0], 'test')[0]['routing'])
        general, internal = bifrost.configuration(**route)['governance']['virtual_keys']
        def grants(key, provider):
            return next(g['allowed_models'] for g in key['provider_configs'] if g['provider'] == provider)
        for provider, base in [('local-chat', swarm.MUSE), ('local-agent', swarm.QWEN)]:
            worker = base + '-worker'
            self.assertEqual(config['models'][worker]['aliases'], [base, base + '-256k'])
            self.assertEqual(config['models'][worker]['useModelName'], worker)
            self.assertIn(worker, grants(internal, provider))
            self.assertNotIn(worker, grants(general, provider))
            self.assertNotIn(base, config['models'])
            for public in [base, base + '-256k', base + '-1m']:
                self.assertIn(public, grants(general, provider))
                self.assertNotIn(public, grants(internal, provider))
        self.assertEqual(config['models'][swarm.MUSE + '-1m']['concurrencyLimit'], 1)
        self.assertEqual(config['models'][swarm.MUSE_POOL_ID]['concurrencyLimit'], 4)
        self.assertNotIn(swarm.MUSE_POOL_ID, grants(general, 'local-chat'))
        self.assertIn(swarm.MUSE_POOL_ID, grants(internal, 'local-chat'))
        self.assertIn(swarm.ALL_MUSE_MODEL, grants(general, 'local-swarm'))
        disabled = bifrost.configuration(**dict(route, swarm=False))['governance']['virtual_keys'][0]
        self.assertNotIn(swarm.MUSE_POOL_ID, grants(disabled, 'local-chat'))
        collision = copy.deepcopy(catalog)
        collision['models'][swarm.MUSE_POOL_ID]['concurrencyLimit'] = 5
        with self.assertRaises(ValueError):
            configure.direct_routes(collision, copy.deepcopy(route), False)
        with self.assertRaises(ValueError):
            api.worker_profiles(collision)
        for aliases in ([swarm.NEMO], [swarm.MUSE], [swarm.QWEN] * 2, 'invalid', ['unknown']):
            bad = copy.deepcopy(catalog)
            bad['models'][swarm.WORKER_ID]['aliases'] = aliases
            with self.assertRaises(ValueError):
                llama_swap.render(route, bad, 'test')
        configure.direct_routes(catalog, route, False)
        self.assertEqual((catalog, route), original)
        configure.add_muse(catalog, route, 3)
        with self.assertRaisesRegex(ValueError, 'four libosmos'):
            configure.direct_routes(catalog, route, True)

    def test_muse_option_preserves_qwen_and_limits_grants(self):
        route = json.loads((ROOT / 'examples/routes/swap-only.json').read_text())
        catalog = json.loads((ROOT / 'examples/ai-box/llama-swap/config.json').read_text())
        profile = json.loads((ROOT / 'workloads/gufo/profiles/qwen4-35b-a3b.json').read_text())
        configure.pair(catalog, {'models': {swarm.QWEN: profile, swarm.NEMO: NEMO_PROFILE}}, route, slots=3)
        for slots in (4, 4, 3):
            configure.add_muse(catalog, route, slots)
            self.assertEqual(swarm.muse_limit(catalog), slots)
            self.assertEqual(catalog['models'][swarm.WORKER_ID]['concurrencyLimit'], 3)
            self.assertEqual(catalog['alternateWorker'], swarm.MUSE_ID)
            self.assertIn(f'--worker-slots {slots}', catalog['models'][swarm.MUSE_ID]['cmd'])
            rendered, _, _ = llama_swap.render(dict(route, swarm=True), catalog, 'test')
            for worker in (swarm.WORKER_ID, swarm.MUSE_ID):
                self.assertEqual(rendered['models'][worker]['ttl'], 0)
        catalog['models'][swarm.MUSE_ID]['ttl'] = 5400
        configure.pair(catalog, {'models': {swarm.QWEN: profile, swarm.NEMO: NEMO_PROFILE}}, route, slots=3)
        self.assertEqual(catalog['models'][swarm.MUSE_ID]['ttl'], 0)
        self.assertEqual(swarm.muse_limit(catalog), 3)
        config = bifrost.configuration(**route, swarm=True)
        for gateway in (config, bifrost.configuration(**route)):
            providers = gateway['providers']
            chat = providers['local-chat']['network_config']
            self.assertEqual(chat['default_request_timeout_in_seconds'], 7200)
            self.assertEqual(chat['stream_idle_timeout_in_seconds'], 3600)
            self.assertEqual(providers['local-agent']['network_config']['default_request_timeout_in_seconds'], 7200)
        outer = config['providers']['local-swarm']['network_config']
        self.assertEqual(outer['default_request_timeout_in_seconds'], swarm.SWARM_DEADLINE + 60)
        self.assertEqual(outer['stream_idle_timeout_in_seconds'], 3600)
        general, internal = config['governance']['virtual_keys']
        def grants(client):
            return {g['provider']: g['allowed_models'] for g in client['provider_configs']}
        self.assertEqual(grants(general)['local-swarm'], [api.MODEL, api.QWEN_MODEL, api.MUSE_MODEL])
        self.assertIn(swarm.MUSE, grants(general)['local-chat'])
        self.assertNotIn(swarm.MUSE_ID, grants(general)['local-chat'])
        self.assertEqual(grants(internal), {'local-chat': [swarm.NEMO, swarm.MUSE_ID],
                                           'local-agent': [swarm.WORKER_ID]})
        catalog['models'][swarm.MUSE_ID]['cmd'] = 'other'
        with self.assertRaises(ValueError):
            configure.add_muse(catalog, route, 4)

    def test_image_upgrade_preserves_pre_migration_pair(self):
        route = json.loads((ROOT / 'examples/routes/swap-only.json').read_text())
        config = bifrost.configuration(swarm=True, **route)
        for name in ('local-chat', 'local-swarm'):
            network = config['providers'][name]['network_config']
            self.assertEqual(network['default_request_timeout_in_seconds'], 600)
            self.assertNotIn('stream_idle_timeout_in_seconds', network)
        general, internal = config['governance']['virtual_keys']
        self.assertEqual({g['provider']: g['allowed_models'] for g in internal['provider_configs']},
                         {'local-chat': [swarm.NEMO], 'local-agent': [swarm.QWEN]})
        direct = next(g for g in general['provider_configs'] if g['provider'] == 'local-agent')
        self.assertIn(swarm.QWEN, direct['allowed_models'])

    def test_opt_in_preserves_existing_models_and_separates_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            cfg = bifrost.directory().parent
            (cfg / 'llama-swap').mkdir(parents=True)
            route = json.loads((ROOT / 'examples/ai-box/bifrost-backend.json').read_text())
            catalog = json.loads((ROOT / 'examples/ai-box/llama-swap/config.json').read_text())
            bifrost.private_write(cfg / 'bifrost-backend.json', json.dumps(route))
            bifrost.private_write(cfg / 'api-key', 'x' * 48)
            path = cfg / 'llama-swap/config.json'
            bifrost.private_write(path, json.dumps(catalog))
            with self.assertRaises(ValueError):
                install_api.install(False)
            profile = json.loads((ROOT / 'workloads/gufo/profiles/qwen4-35b-a3b.json').read_text())
            configure.pair(catalog, {'models': {swarm.QWEN: profile, swarm.NEMO: NEMO_PROFILE}}, route)
            bifrost.private_write(cfg / 'bifrost-backend.json', json.dumps(route))
            bifrost.private_write(path, json.dumps(catalog))
            install_api.install(False)
            directory = Path(tmp) / '.local/share/ai-box/swarm'
            self.assertTrue((directory / 'coordinator.py').is_file())
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            history = directory / 'activity.db'
            history.touch(mode=0o600)
            history.write_bytes(b'preserve')
            self.assertEqual(bifrost.backend_route(), dict(route, swarm=True))
            self.assertEqual(json.loads(path.read_text()), catalog)
            config = json.loads((cfg / 'bifrost/config.json').read_text())
            self.assertNotIn(api.MODEL, catalog['models'])
            provider = config['providers']['local-swarm']
            self.assertEqual(provider['network_config']['default_request_timeout_in_seconds'], 10860)
            for name in ('local-chat', 'local-agent'):
                network = config['providers'][name]['network_config']
                self.assertEqual(network['default_request_timeout_in_seconds'], 7200)
                self.assertEqual(network['stream_idle_timeout_in_seconds'], 3600)
            self.assertEqual(provider['network_config']['base_url'], f'http://127.0.0.1:{api.PORT}')
            self.assertEqual(provider['keys'][0]['models'], [api.MODEL, api.QWEN_MODEL])
            self.assertEqual(provider['keys'][0]['value'], 'env.AI_BOX_SWARM_KEY')
            self.assertEqual(set(provider['custom_provider_config']['allowed_requests']),
                             {'list_models', 'chat_completion', 'chat_completion_stream'})
            general, internal, speech = config['governance']['virtual_keys']
            self.assertIn('local-swarm', [g['provider'] for g in general['provider_configs']])
            self.assertEqual({g['provider']: g['allowed_models'] for g in internal['provider_configs']},
                             {'local-chat': [swarm.NEMO], 'local-agent': [swarm.WORKER_ID]})
            allowed = next(g['allowed_models'] for g in general['provider_configs'] if g['provider'] == 'local-agent')
            self.assertIn(swarm.QWEN, allowed)
            self.assertNotIn(swarm.WORKER_ID, allowed)
            self.assertEqual([g['provider'] for g in speech['provider_configs']], ['local-stt'])
            files = [cfg / 'bifrost' / name for name in ('swarm-key', 'swarm-client-key', 'client-key', 'swarm-view-key')]
            keys = [p.read_text() for p in files]
            self.assertEqual(len(set(keys)), len(files))
            for p in files:
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(p.read_text().strip(), json.dumps(config))
            install_api.install(False)
            self.assertEqual(history.read_bytes(), b'preserve')
            self.assertEqual(keys, [p.read_text() for p in files])
            with patch.object(bifrost.os, 'geteuid', return_value=1000), \
                    patch.object(bifrost.subprocess, 'run', return_value=SimpleNamespace(returncode=0)), \
                    patch.object(bifrost.os, 'execve') as launch, patch.object(bifrost.os, 'umask'), \
                    patch.object(bifrost.os, 'chdir'):
                bifrost.serve()
            env = launch.call_args.args[2]
            self.assertEqual(env['AI_BOX_SWARM_KEY'], keys[0].strip())
            self.assertEqual(env['AI_BOX_SWARM_CLIENT_KEY'], keys[1].strip())

    def test_reject_bad_routes(self):
        route = json.loads((ROOT / 'examples/routes/swap-only.json').read_text())
        providers = route['providers']
        for kwargs in [dict(swarm=1), dict(swarm=True, port=api.PORT),
                       dict(swarm=True, providers=None),
                       dict(swarm=True, providers=dict(providers, **{'local-swarm': providers['local-chat']})),
                       dict(swarm=True, providers={'local-chat': providers['local-chat']})]:
            with self.assertRaises(ValueError):
                bifrost.configuration(**dict(route, **kwargs))


def tool(name):
    return dict(type='function', function=dict(name=name, parameters=dict(type='object')))


def call(name, ident='abc', args='{}'):
    return dict(type='function', id=ident, function=dict(name=name, arguments=args))


def delegation(jobs):
    return call(coordinator.DELEGATE, args=json.dumps(dict(assignments=jobs)))


def reply(text=None, calls=None, stream=False):
    usage = dict(prompt_tokens=7, completion_tokens=2, total_tokens=9)
    reason = 'tool_calls' if calls else 'stop'
    msg = dict(role='assistant', content=text)
    if calls:
        msg['tool_calls'] = calls
    if not stream:
        return io.BytesIO(json.dumps(dict(choices=[dict(message=msg, finish_reason=reason)],
                                          usage=usage)).encode())
    deltas = []
    for i, item in enumerate(calls or []):
        fn = item['function']
        deltas.append(dict(tool_calls=[dict(index=i, type='function', id=item['id'],
                           function=dict(name=fn['name'], arguments=fn['arguments'][:1]))]))
        deltas.append(dict(tool_calls=[dict(index=i, function=dict(arguments=fn['arguments'][1:]))]))
    if text:
        deltas.append(dict(content=text))
    frames = [dict(choices=[dict(delta=d)]) for d in deltas]
    frames += [dict(choices=[dict(delta={}, finish_reason=reason)]), dict(choices=[], usage=usage)]
    return io.BytesIO((''.join('data: ' + json.dumps(f) + '\n\n' for f in frames) +
                       'data: [DONE]\n\n').encode())


class SwarmHTTP(unittest.TestCase):
    def setUp(self):
        self.server = SimpleNamespace(authorization=b'Bearer private', client_key='internal',
                                      history=api.activity.History(), viewer=b'Basic dmlld2VyOnRlc3Q=',
                                      busy=threading.Lock(), profiles={api.MODEL: (2, swarm.WORKER)})
        self.addCleanup(self.server.history.close)
        self.body = json.loads((ROOT / 'examples/requests/swarm.json').read_text())
        self.assertEqual(self.body['model'], 'local-swarm/' + api.MODEL)
        self.body['model'] = api.MODEL

    def send(self, body=None, key='private', path='/v1/models', scheme='Bearer'):
        # Run the actual HTTP parser and writer against a memory-backed socket.
        data = json.dumps(body).encode() if body else b''
        method = 'POST /v1/chat/completions' if body else f'GET {path}'
        request = (f'{method} HTTP/1.1\r\nAuthorization: {scheme} {key}\r\n'
                   f'Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n')
        output = io.BytesIO()
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(request.encode() + data)
        sock.sendall.side_effect = output.write
        api.Handler(sock, ('127.0.0.1', 1234), self.server)
        header, payload = output.getvalue().split(b'\r\n\r\n', 1)
        return int(header.split()[1]), payload

    def test_access_errors_and_limits_before_planning(self):
        with patch.object(swarm, 'complete') as complete:
            self.assertEqual(self.send(key='wrong')[0], 401)
            self.assertEqual(self.send(self.body, key='wrong')[0], 401)
            self.assertEqual(json.loads(self.send()[1])['data'][0]['id'], api.MODEL)
            with patch.object(swarm, 'MAX_BODY', 50):
                self.assertEqual(self.send(self.body)[0], 413)
            for changes in [dict(model=swarm.PLANNER), dict(stream='yes'), dict(max_tokens=-1),
                            dict(n=2), dict(tool_choice='required'), dict(messages=[]),
                            dict(messages=[dict(role='user', content=[dict(type='image_url')])])]:
                self.assertEqual(self.send(dict(self.body, **changes))[0], 400)
            with self.server.busy:
                self.assertEqual(self.send(self.body)[0], 429)
            complete.assert_not_called()
            with patch.object(swarm, 'exchange', return_value=reply(calls=[call('unlisted')])):
                code, payload = self.send(self.body)
            self.assertEqual(code, 502)
            self.assertNotIn(b'private', payload)
            self.assertFalse(self.server.busy.locked())

    def test_inline_images_only_and_bounded_before_planning(self):
        red = visual.picture('red')
        url = red['image_url']['url']
        bad = ['http://localhost/secret', 'file:///etc/hosts', 'data:image/png;base64,!',
               url.replace('image/png', 'image/jpeg'), url[:-4], url + ' ']
        examples = [[dict(role='user', content=[dict(type='image_url', image_url=dict(url=u))])]
                    for u in bad]
        examples += [[dict(role=role, content=[red]), dict(role='user', content='ok')]
                     for role in ('system', 'developer', 'assistant')]
        examples += [[dict(role='user', content=[red] * (vision.MAX_IMAGES - 1)), dict(role='user', content=[red] * 2)]]
        with patch.object(swarm, 'exchange') as send:
            for messages in examples:
                code, payload = self.send(dict(self.body, messages=messages))
                self.assertEqual(code, 400)
                self.assertNotIn(b'base64', payload)
            with patch.object(vision, 'MAX_PIXELS', 100):
                self.assertEqual(self.send(dict(self.body, messages=[dict(role='user', content=[red])]))[0], 400)
            send.assert_not_called()

    def test_media_capacity_and_assignment_bounds(self):
        pictures = [visual.picture('blue')] * 16
        normalized, remaining = vision.normalize(pictures, 'user', vision.MAX_IMAGES)
        self.assertEqual((normalized, remaining), (pictures, 0))
        self.assertEqual(len(vision.select(pictures, list(range(9, 17)))), 16)
        with self.assertRaises(ValueError):
            vision.select(pictures, list(range(1, 10)))
        schema = coordinator.delegation_tool(4, 1, 16)['function']['parameters']
        refs = schema['properties']['assignments']['items']['properties']['images']
        self.assertEqual((refs['maxItems'], refs['items']['maximum']), (8, 16))

    def test_pdf_and_webp_are_rendered_in_order_without_file_access(self):
        pdf = dict(type='file', file=dict(filename='ignored.pdf',
                   file_data='data:application/pdf;base64,' + base64.b64encode(b'%PDF-1.7').decode()))
        webp = dict(type='image_url', image_url=dict(
            url='data:image/webp;base64,' + base64.b64encode(b'RIFF0000WEBP').decode()))
        red, blue, green = [visual.picture(c) for c in ('red', 'blue', 'green')]
        with patch.object(vision, 'render', side_effect=[[red], [blue, green]]) as decode:
            messages = coordinator.history([dict(role='user', content=[webp, pdf])])
            self.assertEqual(decode.call_args_list[0].args, (b'RIFF0000WEBP', 'webp', 16))
            self.assertEqual(decode.call_args_list[1].args, (b'%PDF-1.7', 'pdf', 15))
            self.assertEqual(vision.label(messages), [red, blue, green])
            chunks = coordinator.sources(messages)
            self.assertIn('[PDF page 2 of 2]', chunks[0])
            self.assertNotIn('base64', chunks[0])
            self.assertNotIn('ignored.pdf', str(messages))
        bad = [dict(type='file', file=dict(file_id='abc')),
               dict(type='file', file=dict(file_data='file:///tmp/x.pdf')),
               dict(type='file', file=dict(file_data='data:application/pdf;base64,AAAA')),
               dict(type='image_url', image_url=dict(url='data:image/webp;base64,AAAA'))]
        with patch.object(vision, 'render') as decode:
            for part in bad:
                with self.assertRaises(ValueError):
                    vision.normalize([part], 'user', 16)
            with self.assertRaises(ValueError):
                vision.normalize([pdf], 'system', 16)
            decode.assert_not_called()

    def test_renderer_is_isolated_and_output_revalidated(self):
        with patch.object(vision, 'MEDIA', ROOT), patch.object(vision.subprocess, 'run') as run:
            def renderer(cmd, **kwargs):
                self.assertIn('--unshare-all', cmd)
                self.assertIn('--disable-userns', cmd)
                self.assertIn('--clearenv', cmd)
                self.assertNotIn('--share-net', cmd)
                self.assertEqual(kwargs['input'], b'example')
                kwargs['stdout'].write(b'["https://invalid.test/image.png"]')
                return SimpleNamespace(returncode=0)
            run.side_effect = renderer
            with self.assertRaisesRegex(ValueError, 'inline'):
                vision.render(b'example', 'pdf', 1)

    def test_selective_image_fanout_and_receipt_replay(self):
        red, blue = visual.picture('red'), visual.picture('blue')
        body = dict(self.body, stream=False, tools=[tool('read')],
                    messages=[dict(role='user', content=[red, visual.text('compare'), blue])])
        original = copy.deepcopy(body)
        plan = delegation([dict(section=1, task='inspect', images=[2]), dict(section=1, task='text')])
        replies = [reply(calls=[plan]), reply(calls=[call('read')])]
        with patch.object(swarm, 'exchange', side_effect=replies) as gateway, \
                patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
            status, payload = self.send(body)
            self.assertEqual(status, 200)
            self.assertNotIn(b'base64', payload)
            prompts = [c.args[2] for c in worker.call_args_list]
            picture, = [x for x in prompts if isinstance(x, list)]
            self.assertIn(blue, picture)
            self.assertNotIn(red, picture)
            calls = self.server.history.snapshot()[0]['calls']
            self.assertEqual([c['images'] for c in calls], [2, 1, 0, 2])
            self.assertNotIn('base64', next(x for x in prompts if isinstance(x, str)))
            for req in gateway.call_args_list:
                parts = req.args[1]['messages'][1]['content']
                self.assertIn(blue, parts)
                self.assertIn(red, parts)
        self.assertEqual(body, original)
        message = json.loads(payload)['choices'][0]['message']
        body['messages'].extend([message, dict(role='tool', tool_call_id=message['tool_calls'][0]['id'],
                                               content=[visual.picture('yellow')])])
        for tamper in (False, True):
            if tamper:
                body['messages'][0]['content'][0] = blue
            with patch.object(swarm, 'exchange', return_value=reply('ok')) as gateway:
                self.assertEqual(self.send(body)[0], 200)
                req = gateway.call_args.args[1]
                self.assertEqual(req['tools'], body['tools'])
                self.assertEqual(coordinator.RECEIPT in str(req['messages']), not tamper)

    def test_client_tool_attachments_and_omitted_images(self):
        prefix = [dict(role='user', content='audit')]
        calls = [call('read')]
        calls[0]['id'], = coordinator.batch_ids(swarm.WORKER, prefix, calls, 'f' * 16)
        prefix.append(dict(role='assistant', tool_calls=calls, content=None))
        result = dict(role='tool', tool_call_id=calls[0]['id'], content='swatch')
        image = visual.picture('blue')
        attached = dict(role='user', content=[visual.text(vision.TOOL_IMAGES), image])
        client = coordinator.history([*prefix, result, attached])
        self.assertEqual(client, coordinator.history([*prefix, dict(result, content=[visual.text('swatch'), image])]))
        self.assertEqual(coordinator.resume_batch(client, swarm.WORKER), 'verified')
        next_turn = dict(attached, content=[visual.text('new task'), image])
        self.assertIsNone(coordinator.resume_batch([*prefix, result, next_turn], swarm.WORKER))
        omitted = dict(result, content='[image/png, 852 bytes returned by the tool, not shown]')
        with patch.object(swarm, 'exchange') as send:
            self.assertEqual(self.send(dict(self.body, messages=[*prefix, omitted]))[0], 400)
            send.assert_not_called()

    def test_long_sections_keep_image_order_and_exclude_pixels(self):
        red, blue = visual.picture('red'), visual.picture('blue')
        parts = [visual.text('left' * 32000), red, visual.text('middle' * 24000), blue, visual.text('right')]
        messages = coordinator.history([dict(role='user', content=parts)])
        self.assertEqual(vision.label(messages), [red, blue])
        chunks = coordinator.sources(messages, swarm.WORKER_CONTEXT - 2 * vision.IMAGE_BUDGET)
        self.assertGreater(len(chunks), 1)
        self.assertNotIn('base64', ''.join(chunks))
        marked = messages[0]['content']
        self.assertEqual([p for p in marked if p['type'] == 'image_url'], [red, blue])
        self.assertIn('[Section 2]', vision.text(marked))
        self.assertTrue(marked[-1]['text'].endswith('right'))

    def test_invalid_image_references_fail_before_fanout(self):
        body = dict(self.body, stream=False, messages=[dict(role='user', content=[visual.picture('red')])])
        for refs in ([0], [2], [True], [1, 1], ['1'], '1', None, [{}]):
            plan = delegation([dict(section=1, task='valid'), dict(section=1, task='invalid', images=refs)])
            with patch.object(swarm, 'exchange', return_value=reply(calls=[plan])), \
                    patch.object(swarm, 'complete') as worker:
                self.assertEqual(self.send(body)[0], 502)
                worker.assert_not_called()

    def test_large_history_coordinator_keeps_all_sections_and_workers_get_selected_text(self):
        body = dict(self.body, stream=False, messages=[
            dict(role='user', content='FIRST ' + 'x' * 1100000),
            dict(role='assistant', content='OK'),
            dict(role='user', content='LAST')])
        chunks = coordinator.sources(coordinator.history(body['messages']))
        plan = delegation([dict(section=len(chunks), task='read end'), dict(section=1, task='read start')])
        with patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), reply('ok')]) as gateway, \
                patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
            self.assertEqual(self.send(body)[0], 200)
        first, last = [c.args[1] for c in gateway.call_args_list]
        self.assertEqual(first['reasoning_effort'], 'high')
        self.assertEqual(last['reasoning_effort'], 'high')
        self.assertEqual(api.MAX_OUTPUT, 32768)
        self.assertTrue(all(c.args[3] == 16384 for c in worker.call_args_list))
        self.assertEqual(first['messages'], last['messages'][:3])
        self.assertEqual(first['tools'], last['tools'])
        self.assertIn('FIRST', first['messages'][0]['content'])
        self.assertIn('LAST', first['messages'][2]['content'])
        self.assertEqual(first['messages'][0]['content'].count('x'), 1100000)
        workers = [c.args[2] for c in worker.call_args_list]
        self.assertCountEqual([('FIRST' in p, 'LAST' in p) for p in workers], [(True, False), (False, True)])
        self.assertTrue(all(len(p.encode()) + swarm.WORKER_OUTPUT < swarm.WORKER_CONTEXT for p in workers))

    def test_default_tracks_installed_muse_and_explicit_routes_keep_their_workers(self):
        catalog = {'models': {swarm.WORKER_ID: {'concurrencyLimit': 2}}}
        self.assertEqual(api.worker_profiles(catalog), {
            api.MODEL: (2, swarm.WORKER), api.QWEN_MODEL: (2, swarm.WORKER)})
        catalog['alternateWorker'] = swarm.MUSE_ID
        catalog['models'][swarm.MUSE_ID] = {'concurrencyLimit': 4}
        self.server.profiles = api.worker_profiles(catalog)
        self.assertEqual(self.server.profiles[api.MODEL], (4, swarm.MUSE_WORKER))
        self.assertEqual(self.server.profiles[api.MODEL], self.server.profiles[api.MUSE_MODEL])
        self.assertEqual(self.server.profiles[api.QWEN_MODEL], (2, swarm.WORKER))
        discovered = {row['id'] for row in json.loads(self.send()[1])['data']}
        self.assertEqual(discovered, {'nemochonk-swarm', 'nemochonk-muse-swarm', 'nemochonk-qwen4-swarm'})
        omp = (ROOT / 'examples/omp/models.yml').read_text()
        for example, expected in [('swarm', swarm.MUSE_WORKER), ('swarm-muse', swarm.MUSE_WORKER),
                                  ('swarm-qwen4', swarm.WORKER)]:
            body = json.loads((ROOT / f'examples/requests/{example}.json').read_text())
            self.assertIn('id: ' + body['model'], omp)
            model = body['model'].removeprefix('local-swarm/')
            plan = delegation([dict(section=1, task='review')])
            with patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), reply('ok')]), \
                    patch.object(swarm, 'complete', return_value=('brief', WORKER_META)) as worker:
                status, data = self.send(dict(body, model=model, stream=False))
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(data)['model'], model)
                self.assertEqual([c.args[1] for c in worker.call_args_list], [expected])

    def test_all_muse_uses_one_pool_for_planning_four_workers_and_synthesis(self):
        catalog = json.loads((ROOT / 'examples/shared-workers/llama-swap/config.json').read_text())
        self.server.profiles = api.worker_profiles(catalog)
        self.assertEqual(self.server.profiles[api.MODEL], (4, swarm.MUSE_WORKER))
        self.assertEqual(self.server.profiles[swarm.ALL_MUSE_MODEL], (4, swarm.MUSE_POOL))
        self.assertEqual(swarm.worker_context(swarm.MUSE_POOL, 4), 262144)
        body = json.loads((ROOT / 'examples/requests/swarm-all-muse.json').read_text())
        self.assertEqual(body['model'], 'local-swarm/' + swarm.ALL_MUSE_MODEL)
        plan = delegation([dict(section=1, task=str(i)) for i in range(4)])
        replies = [reply(calls=[plan]), *[reply('brief') for _ in range(4)], reply('ok')]
        with patch.object(swarm, 'exchange', side_effect=replies) as exchange:
            status, _ = self.send(dict(body, model=swarm.ALL_MUSE_MODEL, stream=False))
        self.assertEqual(status, 200)
        calls = [c.args[1] for c in exchange.call_args_list]
        self.assertEqual([c['max_tokens'] for c in calls], [32768] + [16384] * 4 + [32768])
        for c in calls:
            self.assertEqual(c['model'], swarm.MUSE_POOL)
            self.assertEqual((c['temperature'], c['top_p'], c['top_k']), (1.0, 0.95, 64))
            self.assertNotIn('reasoning_budget_tokens', c)

    def test_libosmos_sampling_is_scoped_to_selected_engine(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            path = Path(home) / '.config/ai-box/llama-swap/config.json'
            path.parent.mkdir(parents=True)
            path.write_bytes((ROOT / 'examples/shared-workers/llama-swap/config.json').read_bytes())
            self.assertEqual(swarm.generation(swarm.MUSE_WORKER, 100)['temperature'], 0)
            selector = Path(home) / '.local/share/ai-box/libosmos/image-id'
            selector.parent.mkdir(parents=True)
            selector.touch()
            options = swarm.generation(swarm.MUSE_WORKER, 100)
            with patch.object(swarm.urllib.request, 'build_opener') as build:
                swarm.exchange('dummy', options, 30)
                request = build.return_value.open.call_args.args[0]
                self.assertEqual(request.get_header('X-bf-passthrough-extra-params'), 'true')
            self.assertEqual((options['temperature'], options['top_p'], options['top_k']), (1.0, 0.95, 64))
            for model in (swarm.PLANNER, swarm.WORKER):
                self.assertEqual(swarm.generation(model, 100)['temperature'], 0)
                self.assertNotIn('top_k', swarm.generation(model, 100))

    def test_muse_delegation_is_opt_in_and_bounded(self):
        body = json.loads((ROOT / 'examples/requests/swarm-muse.json').read_text())
        self.assertEqual(body['model'], 'local-swarm/' + api.MUSE_MODEL)
        body.update(model=api.MUSE_MODEL, stream=False)
        self.assertEqual(self.send(body)[0], 400)
        self.server.profiles[api.MUSE_MODEL] = (4, swarm.MUSE_WORKER)
        jobs = [dict(section=1, task=str(i)) for i in range(4)]
        plan = delegation(jobs)
        with patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), reply('ok')]), \
                patch.object(swarm, 'complete', return_value=('brief', WORKER_META)) as worker:
            status, payload = self.send(body)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(payload)['model'], api.MUSE_MODEL)
            self.assertEqual([c.args[1] for c in worker.call_args_list], [swarm.MUSE_WORKER] * 4)
        self.server.profiles[api.MUSE_MODEL] = (3, swarm.MUSE_WORKER)
        with patch.object(swarm, 'exchange', return_value=reply(calls=[plan])), \
                patch.object(swarm, 'complete') as worker:
            self.assertEqual(self.send(body)[0], 502)
            worker.assert_not_called()

    def test_libosmos_large_unicode_sections_and_four_full_worker_budgets(self):
        self.server.profiles[api.MUSE_MODEL] = (4, swarm.MUSE_WORKER)
        source = '🙂' * (236736 // 4)
        text = source * 4
        body = dict(self.body, model=api.MUSE_MODEL, stream=False,
                    messages=[dict(role='user', content=text)])
        plan = delegation([dict(section=i, task=f'read {i}') for i in range(1, 5)])
        with patch.object(swarm, 'worker_context', return_value=swarm.OSMOS_CONTEXT), \
                patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), reply('ok')]) as gateway, \
                patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as ask:
            self.assertEqual(self.send(body)[0], 200)
        request = gateway.call_args_list[0].args[1]
        self.assertEqual(request['tools'][-1]['function']['parameters']['properties']['assignments']['maxItems'], 4)
        self.assertEqual(ask.call_count, 4)
        for c in ask.call_args_list:
            self.assertIn(source, c.args[2])
            self.assertLessEqual(len(c.args[2].encode()) + c.args[3], 262144)
            self.assertGreater(c.kwargs['timeout'], 7200)
        for c in gateway.call_args_list:
            self.assertLessEqual(c.args[2], swarm.SWARM_DEADLINE)
            self.assertGreater(c.args[2], 7200)

    def test_activity_is_bounded_and_read_only(self):
        password = 'dmlld2VyOnRlc3Q='
        for path in ('/activity', '/activity.json'):
            self.assertEqual(self.send(path=path)[0], 401)
            self.assertEqual(self.send(path=path, scheme='Basic', key='other')[0], 401)
        self.assertEqual(self.send(self.body, key=password, scheme='Basic')[0], 401)
        self.assertEqual(self.send(key=password, scheme='Basic')[0], 401)
        for i in range(101):
            trace = api.activity.Trace(str(i), api.MODEL, swarm.WORKER, 2)
            self.server.history.add(trace)
            if i < 100:
                trace.finish('stop')
                self.server.history.save(trace.snapshot())
        trace.phase('workers')
        trace.begin(swarm.WORKER, 1)
        code, data = self.send(path='/activity.json', scheme='Basic', key=password)
        rows = json.loads(data)
        self.assertEqual((code, len(rows), rows[-1]['id']), (200, 100, '1'))
        self.assertEqual((rows[0]['phase'], rows[0]['assigned'], rows[0]['completed']), ('workers', 1, 0))
        code, data = self.send(path='/activity.json?before=2', scheme='Basic', key=password)
        self.assertEqual((code, json.loads(data)[0]['id']), (200, '0'))
        self.assertEqual(self.send(path='/activity?before=2')[0], 401)
        self.assertEqual(self.send(path='/activity?before=-1', scheme='Basic', key=password)[0], 400)
        trace.finish('failed')
        self.server.history.save(trace.snapshot())
        code, data = self.send(path='/activity', scheme='Basic', key=password)
        self.assertEqual(code, 200)
        self.assertIn(b'/activity?before=2', data)
        self.assertIn(b'incomplete', data)
        self.assertNotIn(b'private', data)

    def test_persistent_activity_reopens_and_expires_without_leaking_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'activity.db'
            history = self.server.history = api.activity.History(path)
            plan = delegation([dict(section=1, task='assignment-secret')])
            with patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), reply('answer-secret')]), \
                    patch.object(swarm, 'complete', return_value=('worker-secret', WORKER_META)):
                status, _ = self.send(dict(self.body, stream=False, messages=[
                    dict(role='user', content='prompt-secret')]))
            self.assertEqual(status, 200)
            row, = history.snapshot()
            self.assertEqual(row['completed'], 1)
            row['extra'] = 'debug-secret'
            row['calls'][0]['extra'] = 'tool-secret'
            history.save(dict(row, id='test-id'))
            history.close()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b'-secret', path.read_bytes())
            reopened = api.activity.History(path)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.snapshot()[1], api.activity.metadata(row))
            self.assertEqual(api.activity.RETENTION.days, 30)
            with patch.object(api.activity, 'cutoff', return_value='9999-01-01'):
                self.assertEqual(reopened.snapshot(), [])
                reopened.prune()
            self.assertEqual(reopened.snapshot(), [])

    def test_history_rejects_linked_database_or_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'activity.db'
            for suffix in ('', '-journal', '-wal', '-shm'):
                link = path.with_name(path.name + suffix)
                link.symlink_to(Path(tmp) / 'absent')
                with self.assertRaises(ValueError):
                    api.activity.History(path)
                link.unlink()

    def test_retention_uses_request_start_and_cleans_up_during_idle_periods(self):
        history = self.server.history
        now = api.activity.datetime.now(api.activity.timezone.utc)
        for days in (29, 31):
            trace = api.activity.Trace(str(days), api.MODEL, swarm.WORKER, 2)
            trace.finish('stop')
            row = trace.snapshot()
            row['started'] = (now - api.activity.timedelta(days=days)).isoformat(timespec='seconds')
            with patch.object(api.activity, 'cutoff', return_value='2000-01-01'):
                history.save(row)
        self.assertEqual([r['id'] for r in history.snapshot()], ['29'])
        self.server.next_cleanup = 0
        api.Server.service_actions(self.server)
        with patch.object(api.activity, 'cutoff', return_value='2000-01-01'):
            self.assertEqual([r['id'] for r in history.snapshot()], ['29'])

    def test_synthesis_only_and_usage(self):
        for stream in (True, False):
            plan = delegation([dict(section=1, task='first'), dict(section=1, task='second-token')])
            body = dict(self.body, stream=stream, max_completion_tokens=130,
                        messages=[dict(role='system', content='remember'),
                                  dict(role='user', content=[dict(type='text', text='last turn')])])
            replies = [reply(calls=[plan], stream=stream), reply('answer!', stream=stream)]
            with patch.object(swarm, 'exchange', side_effect=replies) as gateway, \
                    patch.object(swarm, 'complete', return_value=('private worker', WORKER_META)) as worker:
                code, payload = self.send(body)
            self.assertEqual(code, 200)
            self.assertEqual(worker.call_count, 2)
            for c in worker.call_args_list:
                self.assertEqual(c.args[:2], ('internal', swarm.WORKER))
                self.assertNotIn('remember', c.args[2])
                self.assertNotIn('tools', c.kwargs)
            for c in gateway.call_args_list:
                key, req, remaining = c.args
                self.assertEqual(key, 'internal')
                self.assertLessEqual(remaining, swarm.SWARM_DEADLINE)
                self.assertGreater(remaining, 7200)
                self.assertEqual(req['reasoning_budget_tokens'], 97)
                self.assertEqual(req['model'], swarm.PLANNER)
                self.assertEqual(req['max_tokens'], 130)
                self.assertEqual(req['messages'][0], body['messages'][0])
            self.assertNotIn(b'private', payload)
            self.assertNotIn(b'ai_box_delegate', payload)
            if stream:
                events = payload.decode().strip().split('\n\n')
                self.assertEqual(events.pop(), 'data: [DONE]')
                frames = [json.loads(e[6:]) for e in events]
                self.assertEqual(len({f['id'] for f in frames}), 1)
                final = frames.pop()
                self.assertEqual(frames[-1]['choices'][0]['finish_reason'], 'stop')
                self.assertEqual(''.join(f['choices'][0]['delta'].get('content', '') for f in frames),
                                 'answer!')
            else:
                final = json.loads(payload)
                self.assertEqual(final['choices'][0]['message']['content'], 'answer!')
            self.assertEqual(final['usage']['total_tokens'], 44)
            self.assertEqual(final['usage']['prompt_tokens'], 34)
            self.assertEqual(final['usage']['completion_tokens'], 10)
            self.assertEqual(final['usage']['prompt_tokens_details']['cached_tokens'], 8)
            row = self.server.history.snapshot()[0]
            self.assertEqual(row['usage'], final['usage'])
            self.assertEqual((row['assigned'], row['completed']), (2, 2))
            self.assertEqual(list(row['seconds']), ['planning', 'workers', 'synthesis'])
            self.assertEqual([call['section'] for call in row['calls']], [None, 1, 1, None])
            for secret in ['private worker', 'last turn', 'remember', 'answer!', 'first', 'second-token']:
                self.assertNotIn(secret, json.dumps(row))

    def test_reuse_preserves_prefix_and_returns_only_client_calls(self):
        self.server.profiles[api.MUSE_MODEL] = (4, swarm.MUSE_WORKER)
        plan = delegation([dict(section=1, task='review')])
        for model in self.server.profiles:
            for stream in (True, False):
                body = dict(self.body, stream=stream, model=model, parallel_tool_calls=False,
                            tools=[tool('write'), tool('read')])
                replies = [reply(calls=[plan], stream=stream),
                           reply(calls=[call('read', args='{"key":"BLUE"}')], stream=stream)]
                with self.subTest(model=model, stream=stream), \
                        patch.object(swarm, 'exchange', side_effect=replies) as gateway, \
                        patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
                    code, payload = self.send(body)
                    self.assertEqual(code, 200)
                    worker.assert_called_once()
                    first, last = [c.args[1] for c in gateway.call_args_list]
                    self.assertEqual(first['tools'][:-1], body['tools'])
                    self.assertEqual(first['tools'][-1]['function']['name'], coordinator.DELEGATE)
                    self.assertEqual(dict(last, messages=last['messages'][:-2]), first)
                    self.assertIn(b'call_sw_', payload)
                    self.assertIn(b'read', payload)
                    self.assertNotIn(b'ai_box_delegate', payload)

    def test_repeat_delegation_retries_only_synthesis_without_private_tool(self):
        plan = delegation([dict(section=1, task='review')])
        for stream in (True, False):
            for tools in ([], [tool('read')]):
                body = dict(self.body, stream=stream, tools=tools)
                replies = [reply(calls=[plan], stream=stream) for _ in range(2)]
                replies.append(reply(calls=[call('read')], stream=stream) if tools else
                               reply('done', stream=stream))
                with self.subTest(stream=stream, tools=tools), \
                        patch.object(swarm, 'exchange', side_effect=replies) as gateway, \
                        patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
                    code, payload = self.send(body)
                    self.assertEqual(code, 200)
                    worker.assert_called_once()
                    first, last, retry = [c.args[1] for c in gateway.call_args_list]
                    row = self.server.history.snapshot()[0]
                    self.assertEqual(list(row['seconds']), ['planning', 'workers', 'synthesis', 'retry'])
                    self.assertEqual(row['usage']['total_tokens'], 3 * 9 + 13)
                    self.assertEqual(row['completed'], 1)
                    self.assertEqual(last['tools'], first['tools'])
                    self.assertEqual(retry.get('tools', []), tools)
                    self.assertEqual(retry['messages'], last['messages'])
                    self.assertIn(b'call_sw_' if tools else b'done', payload)
                    self.assertNotIn(b'ai_box_delegate', payload)

    def test_mixed_or_persistent_redelegation_fails_closed(self):
        plan = delegation([dict(section=1, task='review')])
        for invalid in ([reply(calls=[plan, call('write', 'two')])],
                        [reply('partial', [plan])],
                        [reply(calls=[plan]), reply(calls=[plan])]):
            body = dict(self.body, stream=False, tools=[tool('write')])
            with patch.object(swarm, 'exchange', side_effect=[reply(calls=[plan]), *invalid]) as gateway, \
                    patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
                code, payload = self.send(body)
                self.assertEqual(code, 502)
                self.assertNotIn(b'ai_box_delegate', payload)
                self.assertNotIn(b'write', payload)
                worker.assert_called_once()
                self.assertEqual(gateway.call_count, 1 + len(invalid))

    def test_repeat_after_streamed_text_cannot_replay_output(self):
        plan = delegation([dict(section=1, task='review')])
        replies = [reply(calls=[plan], stream=True), reply('partial', [plan], stream=True)]
        with patch.object(swarm, 'exchange', side_effect=replies) as gateway, \
                patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
            code, payload = self.send(dict(self.body, stream=True))
        self.assertEqual(code, 200)  # The SSE stream had already begun.
        self.assertIn(b'"error"', payload)
        self.assertEqual(payload.count(b'partial'), 1)
        self.assertNotIn(b'ai_box_delegate', payload)
        self.assertNotIn(b'[DONE]', payload)
        worker.assert_called_once()
        self.assertEqual(gateway.call_count, 2)

    def test_sse_requires_completion_and_filters_reasoning(self):
        lines = [b'data: {"choices":[{"delta":{"reasoning":"private"}}]}',
                 b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"length"}]}',
                 b'data: {"choices":[],"usage":{"completion_tokens":1}}']
        parts = []
        with self.assertRaises(ValueError):
            swarm.read_stream(lines, parts.append)
        parts.clear()
        result = swarm.read_stream(lines + [b'data: [DONE]'], parts.append)
        self.assertEqual(parts, ['ok'])
        self.assertEqual(result, ('ok', 'length', {'completion_tokens': 1}))

    def test_parallel_client_calls_and_out_of_order_results(self):
        calls = [call('read', 'first', '{"path":"a"}'), call('read', 'second', '{"path":"b"}')]
        body = dict(self.body, tools=[tool('read')], stream=False)
        with patch.object(swarm, 'exchange', side_effect=[reply(calls=calls), reply('answer')]) as gateway, \
                patch.object(swarm, 'complete') as worker:
            code, payload = self.send(body)
            self.assertEqual(code, 200)
            choice = json.loads(payload)['choices'][0]
            self.assertEqual(choice['finish_reason'], 'tool_calls')
            assistant = choice['message']
            ids = [item['id'] for item in assistant['tool_calls']]
            self.assertEqual(len(set(ids)), 2)
            results = [dict(role='tool', tool_call_id=k, content=v) for k, v in zip(ids, ['A', 'B'])]
            followup = dict(body, messages=[*body['messages'], assistant, *reversed(results)])
            self.assertEqual(self.send(followup)[0], 200)
            self.assertEqual(gateway.call_args.args[1]['messages'][-2:], results)
            worker.assert_not_called()

    def test_streamed_tool_choices_and_direct_turns(self):
        for choice in ['auto', 'required', {'type': 'function', 'function': {'name': 'read'}}]:
            body = dict(self.body, tools=[tool('read'), tool('write')], tool_choice=choice)
            with patch.object(swarm, 'exchange', return_value=reply(
                    calls=[call('read', args='{"path":"test"}')], stream=True)) as gateway:
                code, payload = self.send(body)
                self.assertEqual(code, 200)
                frames = [json.loads(line[6:]) for line in payload.splitlines() if line.startswith(b'data: {')]
                item = frames[1]['choices'][0]['delta']['tool_calls'][0]
                self.assertEqual(item['index'], 0)
                self.assertEqual(item['function'], dict(name='read', arguments='{"path":"test"}'))
                self.assertEqual(frames[2]['choices'][0]['finish_reason'], 'tool_calls')
                self.assertTrue(payload.endswith(b'data: [DONE]\n\n'))
                offered = gateway.call_args.args[1]['tools']
                if isinstance(choice, dict):
                    self.assertEqual(offered, [tool('read')])
                elif choice == 'required':
                    self.assertEqual(offered, body['tools'])
        with patch.object(swarm, 'exchange', return_value=reply('ok')) as gateway:
            self.assertEqual(self.send(dict(body, stream=False, tool_choice='none'))[0], 200)
            self.assertNotIn('tools', gateway.call_args.args[1])
            gateway.assert_called_once()

    def test_reject_bad_client_history_and_tool_definitions(self):
        request = dict(role='assistant', tool_calls=[call('read')])
        result = dict(role='tool', tool_call_id='abc', content='answer')
        with patch.object(swarm, 'exchange') as gateway:
            for tail in [[request], [result], [request, result, result],
                         [request, dict(result, tool_call_id='wrong')],
                         [dict(request, tool_calls=[call('read'), call('read')]), result],
                         [dict(request, tool_calls=[call(coordinator.DELEGATE)]), result]]:
                self.assertEqual(self.send(dict(self.body, messages=[*self.body['messages'], *tail]))[0], 400)
            for options in [dict(tools=[tool('read'), tool('read')]), dict(tools=[tool(coordinator.DELEGATE)]),
                            dict(tools=[tool('read')], tool_choice=tool('unknown')),
                            dict(parallel_tool_calls=1), dict(tools=[{}])]:
                self.assertEqual(self.send(dict(self.body, **options))[0], 400)
            gateway.assert_not_called()

    def test_model_cannot_bypass_client_choice_or_worker_bounds(self):
        job = dict(task='review', section=1)
        with patch.object(swarm, 'complete') as worker:
            for calls, options in [
                ([call('read')], dict(tool_choice='none')),
                ([call('write')], dict(tool_choice=tool('read'))),
                ([], dict(tool_choice='required')),
                ([call('read'), call('write', 'two')], dict(parallel_tool_calls=False)),
                ([call('read', args='not-json')], {}),
                ([delegation([job]), call('read', 'two')], {}),
                ([delegation([job, job])], {}),
                ([delegation([dict(job, section=0)])], {}),
                ([delegation([dict(job, tools=['read'])])], {}),
                ([delegation([dict(job, task=str(i)) for i in range(3)])], {})]:
                with self.subTest(calls=calls, options=options), \
                        patch.object(swarm, 'exchange', return_value=reply('x', calls)):
                    body = dict(self.body, tools=[tool('read'), tool('write')], stream=False, **options)
                    self.assertEqual(self.send(body)[0], 502)
            worker.assert_not_called()

    def test_four_worker_limit_even_with_stale_router_and_extra_params(self):
        self.server.profiles[api.MODEL] = (10, swarm.WORKER)
        body = dict(self.body, stream=False, max_tokens=100000, reasoning_budget_tokens=1)
        with patch.object(swarm, 'exchange', return_value=reply('ok')) as gateway:
            self.assertEqual(self.send(body)[0], 200)
        req = gateway.call_args.args[1]
        self.assertEqual(req['max_tokens'], 32768)
        self.assertEqual(req['reasoning_budget_tokens'], 24576)
        schema = req['tools'][-1]['function']['parameters']
        self.assertEqual(schema['properties']['assignments']['maxItems'], 4)

    def test_shell_discovery_is_retried_once_without_another_batch(self):
        plan = delegation([dict(section=1, task='review')])
        body = dict(self.body, stream=False, tools=[tool('bash'), tool('write')])
        for command in ['which ai_box_delegate', "compgen -c | grep -i 'delegate|ai_box'"]:
            lookup = call('bash', args=json.dumps(dict(command=command)))
            turns = [reply(calls=[plan]), reply(calls=[lookup]), reply(calls=[call('write')])]
            with self.subTest(command=command), patch.object(swarm, 'exchange', side_effect=turns) as gateway, \
                    patch.object(swarm, 'complete', return_value=('ok', WORKER_META)) as worker:
                status, payload = self.send(body)
                self.assertEqual(status, 200)
                self.assertNotIn(b'command', payload)
                self.assertIn(b'call_sw_', payload)
                self.assertEqual(gateway.call_args.args[1]['tools'], body['tools'])
                worker.assert_called_once()
                assistant = json.loads(payload)['choices'][0]['message']
                ident = assistant['tool_calls'][0]['id']
                tail = [assistant, dict(role='tool', content='ok', tool_call_id=ident)]
                gateway.side_effect = [reply(calls=[lookup]), reply(calls=[lookup])]
                self.assertEqual(self.send(dict(body, messages=body['messages'] + tail))[0], 502)
                self.assertEqual(gateway.call_count, 5)
                worker.assert_called_once()
        self.assertFalse(coordinator.delegation_probe(
            call('bash', args=json.dumps(dict(command='grep ai_box_delegate coordinator.py')))))

    def test_no_redelegation_after_client_write(self):
        plan = delegation([dict(section=1, task='review')])
        body = dict(self.body, tools=[tool('write')], stream=False)
        turns = [reply(calls=[plan]), reply(calls=[call('write')]), reply('done'), reply('ok')]
        with patch.object(swarm, 'exchange', side_effect=turns) as gateway, \
                patch.object(swarm, 'complete', return_value=('text only', WORKER_META)) as worker:
            _, payload = self.send(body)
            assistant = json.loads(payload)['choices'][0]['message']
            ident = assistant['tool_calls'][0]['id']
            body['messages'] += [assistant, dict(role='tool', content='saved', tool_call_id=ident)]
            self.assertEqual(self.send(body)[0], 200)
            self.assertEqual(gateway.call_args.args[1]['tools'], [tool('write')])
            replay = gateway.call_args.args[1]['messages']
            self.assertEqual(replay[-2]['content'], coordinator.RECEIPT)
            self.assertIn('server confirms', replay[0]['content'])
            self.assertEqual(replay[-1]['content'], 'saved')
            self.assertNotIn('text only', str(replay))
            body['messages'] += [dict(role='user', content='Next task')]
            self.assertEqual(self.send(body)[0], 200)
            self.assertIn(coordinator.DELEGATE, str(gateway.call_args.args[1]['tools']))
            self.assertNotIn(coordinator.RECEIPT, str(gateway.call_args.args[1]['messages']))
            worker.assert_called_once()

    def test_receipt_binds_history_route_and_complete_parallel_call_set(self):
        prefix = [dict(role='user', content='review my input')]
        calls = [call('read', args='{"file":"blue"}'), call('write', 'second')]
        ids = coordinator.batch_ids(swarm.WORKER, prefix, calls, 'b' * 16)
        for fn, ident in zip(calls, ids):
            fn['id'] = ident
        messages = prefix + [dict(role='assistant', content='Checking.', tool_calls=calls)]
        messages += [dict(role='tool', tool_call_id=k, content='ok') for k in reversed(ids)]
        valid = coordinator.history(messages)
        valid[1]['tool_calls'][0]['function']['arguments'] = '{ "file" : "blue" }'
        self.assertTrue(coordinator.resume_batch(valid, swarm.WORKER))
        self.assertEqual(valid[1]['content'], 'Checking.\n' + coordinator.RECEIPT)
        for change in ('prefix', 'route', 'name', 'args', 'missing', 'order', 'id', 'legacy', 'restart'):
            items = copy.deepcopy(messages)
            altered = items[1]['tool_calls']
            if change == 'prefix':
                items[0]['content'] += ' now'
            if change == 'name':
                altered[0]['function']['name'] = 'other'
            if change == 'args':
                altered[0]['function']['arguments'] = '{}'
            if change == 'missing':
                altered.pop()
                items.pop(2)
            if change == 'order':
                altered.reverse()
            if change in ('id', 'legacy'):
                altered[0]['id'] = items[-1]['tool_call_id'] = (
                    ids[0][:-1] + '2' if change == 'id' else 'call_sw_old')
            route = swarm.MUSE_WORKER if change == 'route' else swarm.WORKER
            secret = b'x' * 32 if change == 'restart' else coordinator._RECEIPT_KEY
            with self.subTest(change=change), patch.object(coordinator, '_RECEIPT_KEY', secret):
                replay = coordinator.history(items)
                self.assertTrue(coordinator.resume_batch(replay, route))
                self.assertNotIn(coordinator.RECEIPT, str(replay))

    def test_replay_regressions_with_structured_results_on_both_routes(self):
        self.assertEqual(probe.SAMPLES, ('110', '210', '211', '212'))
        self.server.profiles[api.MUSE_MODEL] = (4, swarm.MUSE_WORKER)
        plan = delegation([dict(section=1, task='Check A'), dict(section=1, task='Check B')])
        for model in self.server.profiles:
            for sample in probe.SAMPLES:
                body = dict(probe.request_body('lookup', 2, sample, 16000), model=model,
                            stream=True, stream_options=dict(include_usage=True))
                self.assertIn('Trial ' + sample, body['messages'][2]['content'])
                fork = reply(calls=[plan], stream=True)
                lookup = reply(calls=[call('lookup', args='{"key":"MAPLE"}')], stream=True)
                with self.subTest(model=model, sample=sample), \
                        patch.object(swarm, 'exchange', side_effect=[fork, lookup]) as gateway, \
                        patch.object(swarm, 'complete', return_value=('yes', WORKER_META)) as worker:
                    status, data = self.send(body)
                    self.assertEqual(status, 200)
                    self.assertEqual(worker.call_count, 2)
                    for invocation in worker.call_args_list:
                        prompt = invocation.args[2]
                        self.assertIn('Analysis assignment', prompt)
                        for private in ('lookup', 'MAPLE', 'ai_box_delegate', ' apple'):
                            self.assertNotIn(private, prompt)
                    message, finish, _ = coordinator.read_reply(io.BytesIO(data), lambda text: None)
                    self.assertEqual(gateway.call_count, 2)
                    with patch.object(swarm, 'exchange', return_value=reply('COBALT57')) as client:
                        checks = probe.check_tool('client', body, message, finish, 'MAPLE')
                        self.assertTrue(all(checks.values()))
                        replay = client.call_args.args[1]
                    gateway.side_effect = [reply('COBALT57')]
                    status, payload = self.send(replay)
                    self.assertEqual(status, 200)
                    self.assertNotIn(coordinator.RECEIPT.encode(), payload)
                    upstream = gateway.call_args.args[1]
                    self.assertEqual(upstream['tools'], body['tools'])
                    self.assertEqual(upstream['messages'][-2]['content'], coordinator.RECEIPT)
                    self.assertEqual(json.loads(upstream['messages'][-1]['content']), {'label': 'COBALT57'})
                    self.assertEqual(worker.call_count, 2)

    def test_review_scores_final_results_separately_from_shrinking(self):
        combined = probe.request_body('combined', 2, '307', 16000)
        source = combined['messages'][-1]['content']
        self.assertIn('final returned output', source)
        self.assertNotIn('lookup', source)
        self.assertIn('at any step', probe.review(invariant=True))
        wrong, shrinks = [], []
        for line in source.splitlines()[-10:]:
            ident, raw = line.split(' ', 1)
            pairs = ast.literal_eval(raw)
            actual, expected = [], []
            for a, b in sorted(pairs):
                if actual and a < actual[-1][1]:
                    if b < actual[-1][1]:
                        shrinks.append(int(ident))
                    actual[-1][1] = b
                else:
                    actual.append([a, b])
                if a == b:
                    continue
                if expected and a <= expected[-1][1]:
                    expected[-1][1] = max(expected[-1][1], b)
                else:
                    expected.append([a, b])
            if actual != expected:
                wrong.append(int(ident))
        self.assertEqual(wrong, probe.FINAL_ERRORS)
        self.assertEqual(shrinks, probe.SHRINKS)
        self.assertEqual('MAPLE' + ''.join(map(str, wrong)), 'MAPLE1259')

    def test_omp_example_and_named_function_fixture(self):
        profile = (ROOT / 'examples/omp/models.yml').read_text()
        self.assertIn('api: openai-completions', profile)
        self.assertIn('apiKey: AI_BOX_BIFROST_KEY', profile)
        self.assertIn('id: local-swarm/' + api.MODEL, profile)
        request = json.loads((ROOT / 'examples/requests/swarm-tool.json').read_text())
        self.assertEqual(request['model'], 'local-swarm/' + api.MODEL)
        request['model'] = api.MODEL
        with patch.object(swarm, 'exchange', return_value=reply(
                calls=[call('lookup', args='{"key":"BLUE"}')])) as exchange:
            self.assertEqual(self.send(request)[0], 200)
            self.assertEqual(exchange.call_args.args[1]['tools'], request['tools'])
            self.assertFalse(exchange.call_args.args[1]['parallel_tool_calls'])

    def test_multiple_fragmented_streamed_calls(self):
        functions = [call('read', 'a', '{"file":"a"}'), call('read', 'b', '{"file":"b"}')]
        with patch.object(swarm, 'exchange', return_value=reply(calls=functions, stream=True)):
            code, data = self.send(dict(self.body, tools=[tool('read')]))
        self.assertEqual(code, 200)
        frames = [json.loads(line[6:]) for line in data.splitlines() if line.startswith(b'data: {')]
        calls = [c for frame in frames for row in frame['choices'] for c in row['delta'].get('tool_calls', [])]
        self.assertEqual([c['index'] for c in calls], [0, 1])
        self.assertEqual([c['function'] for c in calls], [c['function'] for c in functions])
        self.assertNotEqual(calls[0]['id'], calls[1]['id'])
