"""Isolated single-image probe. Default is offline; never imports backend.main."""
import argparse
import asyncio
import base64
import getpass
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.ai.providers.seedream import SeedreamProvider, SeedreamError, ARK_URL, failure_diagnostics


def reference(path):
    path = Path(path)
    if path.stat().st_size > 30 * 1024 * 1024:
        raise ValueError('Reference exceeds 30 MB')
    with Image.open(path) as img:
        width, height = img.size
        mime = Image.MIME.get(img.format)
        img.verify()
    if mime not in ('image/jpeg', 'image/png', 'image/webp'):
        raise ValueError('Use JPEG, PNG or WEBP references')
    if min(width, height) <= 14 or width * height > 36000000 or not 1/16 <= width/height <= 16:
        raise ValueError('Reference dimensions are outside API limits')
    return f'data:{mime};base64,' + base64.b64encode(path.read_bytes()).decode('ascii')


async def run(args):
    # No dotenv loading, database, account credit or TOS access.
    if args.live and os.getenv('DIRECT_TEST_ALLOW_PAID_API') != '1':
        raise ValueError('Live mode requires DIRECT_TEST_ALLOW_PAID_API=1 and --live')
    if args.live and not all((args.prompt_file, args.model_front, args.garment_front)):
        raise ValueError('Live mode requires prompt file, front model and front garment')
    prompt = Path(args.prompt_file).read_text(encoding='utf-8-sig').strip() if args.prompt_file else '离线 Mock 图1测试'
    if not prompt:
        raise ValueError('Prompt is empty')
    references = ([reference(args.model_front), reference(args.garment_front)]
                  if args.model_front and args.garment_front else
                  ['https://example.invalid/model-front.png', 'https://example.invalid/garment-front.png'])
    if args.garment_back:
        references.append(reference(args.garment_back))
    key = (os.getenv('ARK_API_KEY') or getpass.getpass('Ark API Key (hidden): ')) if args.live else 'offline-mock'
    record = {'mode': 'live' if args.live else 'mock', 'image_index': 1,
              'reference_count': len(references), 'request_count': 0}
    async def on_request(request):
        record['request_count'] += 1
    async def on_response(response):
        record['http_status'] = response.status_code
    def mock(request):
        assert str(request.url) == ARK_URL
        body = json.loads(request.content)
        assert body['image'] == references
        return httpx.Response(200, json={'data': [{'url': 'https://example.invalid/mock-image1.png'}]})
    started = time.perf_counter()
    async with httpx.AsyncClient(transport=None if args.live else httpx.MockTransport(mock),
                                 timeout=300, trust_env=False,
                                 event_hooks={'request': [on_request], 'response': [on_response]}) as client:
        provider = SeedreamProvider(http_client=client, api_key=key)
        record.update(model=provider.model, size=provider.size)
        try:
            record['image_url'] = await provider.generate_image(prompt, references)
            record['success'] = True
        except Exception as exc:
            record.update(success=False, error_type=type(exc).__name__,
                          **(exc.diagnostics if isinstance(exc, SeedreamError)
                             else failure_diagnostics(exc, secrets=(key,))))
    record['elapsed_seconds'] = round(time.perf_counter() - started, 3)
    output = ROOT / 'test_results' / 'seedream_image1' / uuid4().hex
    output.mkdir(parents=True, exist_ok=False)
    report = output / 'result.json'
    report.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    # Do not print signed result URLs into shared terminal logs.
    print(json.dumps({k: v for k, v in record.items() if k != 'image_url'}, ensure_ascii=False))
    print('Result file:', report)
    return 0 if record['success'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Explicit paid call; also requires environment opt-in')
    parser.add_argument('--prompt-file', help='UTF-8 text containing image_1_prompt only; no planner API call')
    parser.add_argument('--model-front', help='Local front model photograph')
    parser.add_argument('--garment-front', help='Local front product photograph')
    parser.add_argument('--garment-back', help='Optional local back product photograph')
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except Exception as exc:
        print('Preflight failed:', type(exc).__name__, '(check arguments, input files and explicit live opt-in)')
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
