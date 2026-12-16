"""Optional client compatibility test. Use the installed Bifrost, no devices or weights."""
import asyncio
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import wave

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from openai import AsyncOpenAI

import server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'system_files/usr/share/ai-box'))
import bifrost

CLIENT = 'sk-bf-fixture-general-client-' + 'g' * 32
VOICE = 'sk-bf-fixture-speech-client-' + 's' * 32
BACKEND = 'fixture-speech-backend-' + 'b' * 32
MODEL = f'local-stt/{server.MODEL}'


def recording():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setparams((1, 2, 16000, 0, 'NONE', ''))
        output.writeframes(bytes(32000))
    return buffer.getvalue()


async def exercise(home, session, speech_port, chat_port=None):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    bifrost.SPEECH_PORT = speech_port
    providers = {'local-chat': {'models': ['other'], 'requests': ['chat_completion']}}
    config = bifrost.configuration(chat_port, providers if chat_port else None, speech=True)
    (home / 'config.json').write_text(json.dumps(config))
    env = dict(HOME=str(home), PATH='/usr/bin:/usr/sbin', AI_BOX_SPEECH_KEY=BACKEND,
               AI_BOX_BACKEND_KEY='fixture-other-engine-' + 'o' * 32,
               AI_BOX_BIFROST_KEY=CLIENT, AI_BOX_SPEECH_CLIENT_KEY=VOICE,
               AI_BOX_BIFROST_ADMIN_PASSWORD='fixture-admin-' + 'a' * 32,
               AI_BOX_BIFROST_ENCRYPTION_KEY='e' * 32)
    process = await asyncio.create_subprocess_exec(
        bifrost.BINARY, '-app-dir', str(home), '-host', '127.0.0.1', '-port', str(port),
        '-log-level', 'error', cwd=home, env=env, stdout=asyncio.subprocess.DEVNULL)
    url = f'http://127.0.0.1:{port}/v1'
    try:
        async with asyncio.timeout(45):
            while process.returncode is None:
                try:
                    async with session.get(f'http://127.0.0.1:{port}/health') as r:
                        if r.status == 200:
                            break
                except aiohttp.ClientConnectionError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('Gateway exited during startup')
        async with session.get(url + '/models', headers={'Authorization': 'Bearer ' + BACKEND}) as r:
            assert r.status in (401, 403)
        for key in (VOICE, CLIENT):
            async with AsyncOpenAI(base_url=url, api_key=key, max_retries=0, timeout=15) as api:
                ids = {entry.id async for entry in api.models.list()}
                expected = {MODEL} if key == VOICE or not chat_port else {MODEL, 'local-chat/other'}
                assert ids == expected, ids
                if key == VOICE:
                    async with session.post(url + '/chat/completions',
                            json={'model': 'local-chat/other', 'messages': [{'role': 'user', 'content': 'test'}]},
                            headers={'Authorization': 'Bearer ' + key}) as r:
                        assert r.status >= 400
                    # Match the OpenAI Compatible Home Assistant STT client.
                    result = await api.audio.transcriptions.create(
                        model=MODEL, file=('a.wav', recording()), response_format='json',
                        language='en', prompt='Synthetic transcription hint')
                else:
                    result = await api.audio.transcriptions.create(
                        model=MODEL, file=('recording.wav', recording()))
                assert result.text == 'synthetic transcript', result
    finally:
        if process.returncode is None:
            process.terminate()
        await asyncio.wait_for(process.wait(), 20)


async def main():
    if os.geteuid() == 0:
        raise SystemExit('Run the gateway fixture as an unprivileged user')
    os.umask(0o077)
    calls = []

    async def transcribe(request):
        assert 'Authorization' not in request.headers
        data = await request.post()
        assert data['model'] == server.FLM_MODEL and 'prompt' not in data
        assert data['response_format'] == 'json'
        assert data.get('language') == ('en' if len(calls) % 2 == 0 else None)
        assert data['file'].file.read() == recording()
        calls.append('audio')
        return web.json_response({'text': 'synthetic transcript'})

    async def models(request):
        return web.json_response({'object': 'list', 'data': [
            {'id': 'other', 'object': 'model', 'owned_by': 'fixture'}]})

    async def chat(request):
        calls.append('chat')
        return web.Response(status=500)

    fake = web.Application()
    fake.router.add_post('/v1/audio/transcriptions', transcribe)
    fake.router.add_get('/v1/models', models)
    fake.router.add_post('/v1/chat/completions', chat)
    with tempfile.TemporaryDirectory() as home:
        async with TestServer(fake) as engine, aiohttp.ClientSession() as session:
            server.UPSTREAM = str(engine.make_url('/v1/audio/transcriptions'))
            async with TestServer(server.application(session, BACKEND.encode())) as adapter:
                async with session.get(adapter.make_url('/v1/models'),
                                       headers={'Authorization': 'Bearer ' + VOICE}) as r:
                    assert r.status == 401
                await exercise(Path(home), session, adapter.port)
                await exercise(Path(home), session, adapter.port, engine.port)
    assert calls == ['audio'] * 4, calls
    print('Gateway discovery, credential isolation and both transcription clients passed.')


if __name__ == '__main__':
    asyncio.run(main())
