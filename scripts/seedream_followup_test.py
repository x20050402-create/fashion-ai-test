"""Offline by default. --image 2/3/4 selects a single image; all selects 2/3/4."""
import argparse
import asyncio
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4
from urllib.parse import urlsplit
import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.ai.model_pose.repositories import ModelRepository
from backend.ai.prompts.followup_v21 import render_node
from backend.ai.providers.seedream import SeedreamProvider, SeedreamError
from scripts.seedream_image1_test import reference

IMAGE3_PROMPT = ROOT / 'scripts/prompts/image3_product_first.txt'
IMAGE2_PROMPT = ROOT / 'scripts/prompts/image2_product_first.txt'
IMAGE2_THREE_REFS_PROMPT = ROOT / 'scripts/prompts/image2_three_refs.txt'
IMAGE4_PROMPT = ROOT / 'scripts/prompts/image4_product_first.txt'

class Image2PreflightError(ValueError):
    """Safe user-facing input errors, without image data or credentials."""

def read_image2_prompt(back_image):
    path = IMAGE2_THREE_REFS_PROMPT if back_image is not None else IMAGE2_PROMPT
    try:
        text = path.read_bytes().decode('utf-8-sig')
    except FileNotFoundError:
        raise Image2PreflightError(f'图2 Prompt 文件缺失：{path.name}；已停止，不切换模式。') from None
    except (OSError, UnicodeError):
        raise Image2PreflightError(f'图2 Prompt 无法读取或不是 UTF-8：{path.name}；已停止。') from None
    if not text.strip():
        raise Image2PreflightError(f'图2 Prompt 为空：{path.name}；已停止。')
    return text

def read_back_reference(path):
    if path is None:
        return None
    try:
        return reference(path)
    except FileNotFoundError:
        raise Image2PreflightError('商品背面图片文件不存在；已停止，不回退模式A。') from None
    except Exception:
        raise Image2PreflightError('商品背面图片无效、不可读或不符合图片格式/尺寸限制；已停止，不回退模式A。') from None

def build_prompts(indices, supplement, pose, back_image=None):
    if 4 in indices and not pose.strip():
        raise ValueError('Marketing pose is required')
    prompts = {i: (IMAGE3_PROMPT.read_text(encoding='utf-8').strip() if i == 3
                   else IMAGE4_PROMPT.read_text(encoding='utf-8').strip().replace('{{pose_prompt}}', pose) if i == 4
                   else read_image2_prompt(back_image)) for i in indices}
    if any(not p.strip() for p in prompts.values()):
        raise ValueError('Prompt file is empty')
    if any('{{' in p or '}}' in p for p in prompts.values()):
        raise ValueError('Unresolved prompt variables')
    return prompts

def digest(data):
    return hashlib.sha256(data).hexdigest()

async def save_original(client, url, destination):
    if urlsplit(url).scheme != 'https':
        raise ValueError('HTTPS image URL required')
    response = await client.get(url)
    response.raise_for_status()
    content = response.content
    if len(content) > 30 * 1024 * 1024:
        raise ValueError('Image too large')
    with Image.open(io.BytesIO(content)) as im:
        fmt = im.format
        im.verify()
    suffix = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}[fmt]
    path = destination.with_suffix(suffix)
    path.write_bytes(content)
    return path

async def generate_followups(provider, client, model, anchor, prompts, output, reference_metadata=None, back_image=None):
    if back_image is not None and not back_image:
        raise ValueError('Empty back image reference')
    if not prompts or not set(prompts).issubset({2,3,4}):
        raise ValueError('Invalid image selection')
    if any('{{' in p or '}}' in p for p in prompts.values()):
        raise ValueError('Unresolved prompt variables')
    async def one(index, model_ref):
        refs = [anchor, model_ref]
        model_role = {2:'model_M001_back',3:'model_M001_angle45',4:'model_M001_front'}[index]
        roles = ['product_image1', model_role]
        if index == 2 and back_image is not None:
            refs.append(back_image)
            roles.append('product_back_original')
        diagnostic = {'image_index': index, 'prompt': prompts[index],
                      'prompt_sha256': digest(prompts[index].encode('utf-8')),
                      'unresolved_variables': False, 'references': [
                          dict(position=n, role=role,
                               source_type='data_url' if value.startswith('data:') else 'https_url',
                               input_sha256=digest(value.encode('utf-8')),
                               **(reference_metadata or {}).get(role, {}))
                          for n,(role,value) in enumerate(zip(roles,refs),1)]}
        if index == 2:
            diagnostic.update(image2_mode='B' if back_image is not None else 'A',
                              prompt_source=('scripts/prompts/image2_three_refs.txt' if back_image is not None
                                             else 'scripts/prompts/image2_product_first.txt'),
                              back_detail_authority='product_back_original' if back_image is not None else 'unconfirmed')
        (output/f'diagnostic_{index}.json').write_text(json.dumps(diagnostic,ensure_ascii=False,indent=2),encoding='utf-8')
        started = time.perf_counter()
        record = {'image_index': index, 'success': False, 'output_path': None,
                  'error_code': None, 'failure_stage': None}
        try:
            url = await provider.generate_image(prompts[index], refs)
            record['api_elapsed_seconds'] = round(time.perf_counter()-started, 3)
            record['generation_success'] = True
            record['output_path'] = str(await save_original(client, url, output / f'image_{index}'))
            record['success'] = True
        except SeedreamError as exc:
            record.update(exc.diagnostics)
        except Exception as exc:
            record.update(failure_stage='download_or_local', error_type=type(exc).__name__)
        record.setdefault('api_elapsed_seconds', round(time.perf_counter()-started, 3))
        record['total_elapsed_seconds'] = round(time.perf_counter()-started, 3)
        return record
    # Each branch retains its successful original even if another branch fails.
    return await asyncio.gather(*(one(i, ref) for i, ref in (
        (2, model.reference_back_image), (3, model.reference_45_image), (4, model.reference_frontimage)) if i in prompts))

async def run(args):
    if args.live and os.getenv('DIRECT_TEST_ALLOW_PAID_API') != '1':
        raise ValueError('Live mode requires explicit environment opt-in')
    model = ModelRepository().get_model_by_id('M001')
    if model is None:
        raise ValueError('M001 missing')
    indices = (int(args.image),) if args.image in ('2','3','4') else (2,3,4)
    all_refs = {2:model.reference_back_image,3:model.reference_45_image,4:model.reference_frontimage}
    refs = [all_refs[i] for i in indices]
    if any(urlsplit(u).scheme != 'https' or '.tos-' not in (urlsplit(u).hostname or '') for u in refs):
        raise ValueError('M001 requires existing HTTPS TOS references')
    back_path = getattr(args, 'back_image', None)
    # Only image2 consumes the actual product back photograph. Preserve original bytes.
    back_image = read_back_reference(back_path) if 2 in indices else None
    prompts = build_prompts(indices, args.supplement, args.pose, back_image=back_image)
    out = ROOT / 'test_results/seedream_followup' / uuid4().hex
    out.mkdir(parents=True)
    (out/'prompts.json').write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding='utf-8')
    def mock(request):
        if request.method == 'POST':
            return httpx.Response(200, json={'data': [{'url': 'https://example.invalid/result.png'}]})
        buf = io.BytesIO(); Image.new('RGB',(32,32)).save(buf,format='PNG')
        return httpx.Response(200, content=buf.getvalue())
    async with httpx.AsyncClient(timeout=300, trust_env=False, transport=None if args.live else httpx.MockTransport(mock)) as client:
        metadata = {}
        if back_image is not None:
            metadata['product_back_original'] = {'content_sha256':digest(Path(back_path).read_bytes()),
                                                  'origin':'supplied_product_back_file'}
        if args.live:
            if not args.image1_result and not args.image1_file:
                raise ValueError('Select an existing successful live image1 result explicitly')
            if args.image1_file:
                anchor_path = Path(args.image1_file)
            else:
                report_path = Path(args.image1_result)
                report = json.loads(report_path.read_text(encoding='utf-8-sig'))
                if report.get('mode') != 'live' or report.get('success') is not True:
                    raise ValueError('Anchor must be a successful live result')
                local = list(report_path.parent.glob('original_image1.*'))
                anchor_path = local[0] if len(local)==1 else await save_original(client, report['image_url'], out/'original_image1')
            anchor = reference(anchor_path)
            metadata['product_image1'] = {'content_sha256':digest(anchor_path.read_bytes()), 'origin':'existing_original_file'}
            for i, url in zip(indices, refs):
                response = await client.get(url)
                response.raise_for_status()
                with Image.open(io.BytesIO(response.content)) as im:
                    im.verify()
                role = {2:'model_M001_back',3:'model_M001_angle45',4:'model_M001_front'}[i]
                metadata[role] = {'content_sha256':digest(response.content), 'origin':'existing_tos_catalog',
                                  'hash_scope':'preflight_download; API subsequently fetches URL'}
            key = os.getenv('ARK_API_KEY') or getpass.getpass('Ark API Key (hidden): ')
        else:
            anchor = 'https://example.invalid/anchor.png'
            key = 'mock'
        results = await generate_followups(SeedreamProvider(http_client=client, api_key=key), client, model, anchor, prompts, out, metadata, back_image=back_image)
    (out/'result.json').write_text(json.dumps({'mode':'live' if args.live else 'mock', 'results':results},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(results,ensure_ascii=False)); print('Report directory:',out)
    return 0 if all(r['success'] for r in results) else 1

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--image1-result')
    parser.add_argument('--back-image', help='Actual product back photograph: selects image2 three-reference mode')
    parser.add_argument('--image1-file', help='Existing original product image1; no resizing or re-generation')
    parser.add_argument('--image', choices=('all','2','3','4'), default='all', help='Select image2, image3, image4 or all followups')
    parser.add_argument('--supplement',default='以已生成图1为商品与穿搭依据，未确认的背面细节不作额外设计。')
    parser.add_argument('--pose',default='重心自然移至一条腿，另一只脚轻微向前，双手放松且不遮挡商品。')
    try:
        return asyncio.run(run(parser.parse_args()))
    except Image2PreflightError as exc:
        print('Preflight failed:', str(exc))
        return 2
    except Exception as exc:
        print('Preflight failed:',type(exc).__name__, '; no retry; check reference availability and input configuration')
        return 2

if __name__=='__main__':
    raise SystemExit(main())
