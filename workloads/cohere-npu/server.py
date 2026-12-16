"""Authenticate Bifrost requests to the fixed, private FastFlowLM ASR endpoint."""
import asyncio
import hmac
import logging
import os
from pathlib import Path
import signal

import aiohttp
from aiohttp import web

MODEL = 'cohere-transcribe-2-nano'
FLM_MODEL = 'cohere-transcribe2:nano'
FLM_PORT = 52625
UPSTREAM = f'http://127.0.0.1:{FLM_PORT}/v1/audio/transcriptions'
LANGUAGES = 'ar de el en es fr it ja ko nl pl pt vi zh'.split()
MAX_UPLOAD = 8 * 1024 * 1024


def language(value):
    code = (value or '').lower().replace('_', '-').split('-', 1)[0]
    if code in ('', 'auto'):
        return ''
    if code not in LANGUAGES:
        raise ValueError('Unsupported language')
    return code


def form(audio, filename, lang, output='json', stream=False):
    # Never forward user credentials, model paths or arbitrary inference settings.
    body = aiohttp.FormData()
    body.add_field('model', FLM_MODEL)
    body.add_field('response_format', output)
    if lang:
        body.add_field('language', lang)
    if stream:
        body.add_field('stream', 'true')
    body.add_field('file', audio, filename=filename, content_type='application/octet-stream')
    return body


async def upload(request):
    if request.content_type != 'multipart/form-data':
        raise web.HTTPUnsupportedMediaType()
    if request.content_length is not None and request.content_length > MAX_UPLOAD:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=request.content_length)
    reader = await request.multipart()
    fields, audio = {}, None
    size = 0
    async for part in reader:
        if not isinstance(part, aiohttp.BodyPartReader):
            raise ValueError('Unexpected nested multipart')
        name = part.name
        if name == 'file' and audio is None:
            audio = bytearray()
            extension = Path(part.filename or 'input.wav').suffix.lower()
            if not extension[1:].isalnum() or len(extension) > 10:
                extension = '.wav'
            filename = 'input' + extension
            while chunk := await part.read_chunk():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=size)
                audio.extend(chunk)
        elif name in ('model', 'language', 'response_format', 'stream', 'temperature', 'prompt') and name not in fields:
            # Some OpenAI clients always send a prompt. FLM Nano has no prompt
            # parameter, so accept the hint but keep it out of the upstream form.
            limit = 4096 if name == 'prompt' else 128
            value = bytearray()
            while chunk := await part.read_chunk(4096):
                value.extend(chunk)
                if len(value) > limit:
                    raise ValueError('Invalid form field')
            fields[name] = value.decode().strip()
        else:
            raise ValueError('Unsupported or repeated field')
    if not audio or fields.get('model') != MODEL:
        raise ValueError('Expected model and audio')
    output = fields.get('response_format') or 'json'
    stream = fields.get('stream', 'false').lower()
    if (output not in ('json', 'text', 'verbose_json', 'srt', 'vtt')
            or stream not in ('false', 'true', '0', '1')
            or fields.get('temperature', '0') not in ('0', '0.0')):
        raise ValueError('Unsupported transcription settings')
    return form(audio, filename, language(fields.get('language')), output, stream in ('1', 'true'))


class Speech:
    def __init__(self, client, key):
        self.client = client
        self.authorization = b'Bearer ' + key
        self.capacity = asyncio.Semaphore(8)
        self.inference = asyncio.Lock()

    async def http(self, request):
        if not hmac.compare_digest(request.headers.get('Authorization', '').encode(), self.authorization):
            raise web.HTTPUnauthorized()
        if request.path == '/v1/models':
            return web.json_response({'object': 'list', 'data': [
                {'id': MODEL, 'object': 'model', 'owned_by': 'local'}]})
        if self.capacity.locked():
            raise web.HTTPTooManyRequests()
        async with self.capacity:
            try:
                async with asyncio.timeout(60):
                    body = await upload(request)
            except (ValueError, AssertionError, KeyError):
                raise web.HTTPBadRequest(text='Invalid transcription form') from None
            except TimeoutError:
                raise web.HTTPRequestTimeout() from None
            try:
                # Include time queued behind other clients in the upstream deadline.
                async with asyncio.timeout(540), self.inference, self.client.post(
                        UPSTREAM, data=body, allow_redirects=False) as result:
                    if result.status != 200:
                        status = result.status if 400 <= result.status < 500 else 503
                        return web.json_response({'error': {'message': 'Transcription unavailable'}},
                                                 status=status)
                    response = web.StreamResponse(headers={'Content-Type': result.headers.get(
                        'Content-Type', 'application/json'), 'Cache-Control': 'no-store'})
                    await response.prepare(request)
                    async for chunk in result.content.iter_chunked(65536):
                        await response.write(chunk)
                    return response
            except (aiohttp.ClientError, TimeoutError):
                raise web.HTTPServiceUnavailable() from None


def application(client, key):
    speech = Speech(client, key)
    app = web.Application(client_max_size=MAX_UPLOAD)
    app.router.add_get('/v1/models', speech.http)
    app.router.add_post('/v1/audio/transcriptions', speech.http)
    return app


async def serve():
    key = Path('/etc/ai-box-speech-key').read_bytes().strip()
    if len(key) < 32:
        raise RuntimeError('Missing private speech credential')
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    # Keep the unauthenticated engine on private loopback. A dead child
    # must fail the container so systemd can restart the complete workload.
    engine = await asyncio.create_subprocess_exec(
        '/opt/flm/flm', 'serve', '--host', '127.0.0.1', '--port', str(FLM_PORT), '--asr', FLM_MODEL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    exited = asyncio.create_task(engine.wait())
    stopping = asyncio.create_task(stop.wait())
    try:
        async with asyncio.timeout(240):
            while not stop.is_set():
                if exited.done():
                    raise RuntimeError('FastFlowLM exited during startup')
                try:
                    _, stream = await asyncio.open_connection('127.0.0.1', FLM_PORT)
                    stream.close()
                    await stream.wait_closed()
                    break
                except OSError:
                    await asyncio.sleep(1)
        if stop.is_set():
            return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=540),
                                         trust_env=False) as client:
            runner = web.AppRunner(application(client, key), access_log=None, shutdown_timeout=10)
            await runner.setup()
            try:
                await web.TCPSite(runner, '127.0.0.1', 9070).start()
                print('Cohere Nano transcription endpoint started', flush=True)
                await asyncio.wait((exited, stopping), return_when=asyncio.FIRST_COMPLETED)
                if not stop.is_set():
                    raise RuntimeError('FastFlowLM exited')
            finally:
                await runner.cleanup()
    finally:
        stopping.cancel()
        if engine.returncode is None:
            engine.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(exited), 10)
            except TimeoutError:
                engine.kill()
        await exited


if __name__ == '__main__':
    os.umask(0o077)
    if os.geteuid() == 0:
        raise SystemExit('Run with rootless Podman and keep-id')
    Path.home().mkdir(mode=0o700, exist_ok=True)
    # Avoid sending request details, decoder errors or transcripts to the journal.
    logging.disable(logging.CRITICAL)
    asyncio.run(serve())
