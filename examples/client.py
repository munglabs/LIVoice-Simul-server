"""Stream raw PCM and write translated PCM. See README for invocation."""
import argparse
import asyncio
import base64
import os
from pathlib import Path
from urllib.parse import quote

from aiohttp import ClientSession, WSMsgType


async def run(args):
    # samefile catches symlinks and hard links; resolve also catches identical paths
    # when the output does not yet exist. Do this before opening the output.
    if args.input.resolve() == args.output.resolve() or (args.output.exists() and os.path.samefile(args.input, args.output)):
        raise ValueError('Input and output must be different files')
    key = os.environ['API_KEY']
    model = os.environ.get('LIVOICE_MODEL', 'tencent/LIVoice-Simul-4B')
    headers = {'Authorization': 'Bearer ' + key}
    gemini = args.protocol == 'gemini'
    path = ('/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
            if gemini else '/v1/realtime?model=' + quote(model, safe=''))
    async with ClientSession() as http:
        async with http.ws_connect(args.url.rstrip('/') + path, headers=headers) as ws:
            if gemini:
                await ws.send_json({'setup': {'model': model, 'generationConfig': {'responseModalities': ['AUDIO']}, 'outputAudioTranscription': {}}})
                first = await ws.receive_json()
                if 'setupComplete' not in first:
                    raise RuntimeError(str(first))
            else:
                first = await ws.receive_json()
                if first.get('type') != 'session.created':
                    raise RuntimeError(str(first))
            async def receive():
                with open(args.output, 'wb') as output:
                    async for msg in ws:
                        if msg.type != WSMsgType.TEXT:
                            break
                        event = msg.json()
                        if 'error' in event:
                            raise RuntimeError(str(event['error']))
                        if gemini:
                            content = event.get('serverContent', {})
                            for part in content.get('modelTurn', {}).get('parts', []):
                                output.write(base64.b64decode(part['inlineData']['data']))
                            print(content.get('outputTranscription', {}).get('text', ''), end='', flush=True)
                            if content.get('turnComplete'):
                                return
                        else:
                            kind = event.get('type')
                            if kind == 'response.output_audio.delta':
                                output.write(base64.b64decode(event['delta']))
                            elif kind == 'response.output_audio_transcript.delta':
                                print(event['delta'], end='', flush=True)
                            elif kind == 'response.done':
                                return
                    raise RuntimeError('Connection closed before completion')
            receiver = asyncio.create_task(receive())
            try:
                with open(args.input, 'rb') as source:
                    while chunk := source.read(3200 if gemini else 4800):
                        data = base64.b64encode(chunk).decode()
                        if gemini:
                            await ws.send_json({'realtimeInput': {'audio': {'mimeType': 'audio/pcm;rate=16000', 'data': data}}})
                        else:
                            await ws.send_json({'type': 'input_audio_buffer.append', 'audio': data})
                        await asyncio.sleep(0.1)
                await ws.send_json({'realtimeInput': {'audioStreamEnd': True}} if gemini else {'type': 'input_audio_buffer.commit'})
                await receiver
            finally:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('protocol', choices=('gemini', 'openai'))
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--url', default='http://127.0.0.1:8080')
    asyncio.run(run(parser.parse_args()))
