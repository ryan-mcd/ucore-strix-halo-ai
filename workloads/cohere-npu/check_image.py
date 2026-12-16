"""Run via stdin inside the candidate image, with no network, NPU or weights."""
import asyncio
import io
import os
from pathlib import Path
import subprocess
import sys
import wave

from aiohttp import ClientSession, FormData, web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, '/usr/local/lib/ai-box-speech')
import server


def check_runtime():
    assert os.geteuid() != 0
    Path.home().mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ, FLM_MODEL_PATH='/tmp/empty-models')
    models = subprocess.check_output(['flm', 'list'], env=env, text=True, timeout=30)
    assert server.FLM_MODEL == 'cohere-transcribe2:nano' and server.FLM_MODEL in models
    for binary in ('flm-real', 'lib/libcohere_asr_npu.so', 'lib/libxrt_driver_xdna.so.2'):
        deps = subprocess.check_output(['ldd', '/opt/flm/' + binary], text=True,
                                       env=dict(env, LD_LIBRARY_PATH='/opt/flm/lib'))
        assert 'not found' not in deps, deps
    for filename in ('LICENSE_BINARY.txt', 'LICENSE_RUNTIME.txt', 'THIRD_PARTY_NOTICES.txt'):
        assert (Path('/opt/flm') / filename).is_file()


async def check_api():
    recording = io.BytesIO()
    with wave.open(recording, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', ''))
        audio.writeframes(bytes(3200))

    async def transcribe(request):
        assert 'Authorization' not in request.headers
        fields = await request.post()
        assert fields['model'] == server.FLM_MODEL
        assert fields['file'].file.read() == recording.getvalue()
        return web.json_response({'text': 'test'})

    stub = web.Application()
    stub.router.add_post('/v1/audio/transcriptions', transcribe)
    key = b'fixture-only-' + b'x' * 32
    headers = {'Authorization': 'Bearer ' + key.decode()}
    async with TestServer(stub) as engine, ClientSession() as session:
        server.UPSTREAM = str(engine.make_url('/v1/audio/transcriptions'))
        async with TestClient(TestServer(server.application(session, key))) as api:
            assert (await api.get('/v1/models')).status == 401
            assert (await api.post('/v1/audio/transcriptions')).status == 401
            models = await (await api.get('/v1/models', headers=headers)).json()
            assert [m['id'] for m in models['data']] == ['cohere-transcribe-2-nano']
            body = FormData()
            body.add_field('model', server.MODEL)
            body.add_field('file', recording.getvalue(), filename='test.wav')
            response = await api.post('/v1/audio/transcriptions', headers=headers, data=body)
            assert response.status == 200 and await response.json() == {'text': 'test'}


if __name__ == '__main__':
    check_runtime()
    asyncio.run(check_api())
    print('Nano catalog, XDNA dependencies and authenticated speech API checks passed.')
