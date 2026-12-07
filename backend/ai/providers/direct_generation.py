import asyncio
import base64
import hashlib
import logging
import time
from uuid import uuid4
from dataclasses import asdict
from ..schemas import GenerationResult
from ..brand_image import load_brand_logo
from ..model_pose import ModelSelector, PoseSelector
from ..model_pose.brand_image4_poses import BrandImage4PoseSelector
from ..footwear import select_footwear
from .gemini_vision import GeminiVisionProvider
from .qwen_marketing import QwenMarketingProvider
from .prompt_planner import FourImagePromptPlanner, parse_plan
from .seedream import SeedreamProvider
from ..prompts.product_first import build_followup_prompts, validate_prompt
import json
import os

logger = logging.getLogger(__name__)


class DirectGenerationDisabledError(ValueError):
    """Real direct calls are disabled by the environment safety switch."""


class PartialGenerationError(RuntimeError):
    """Keep successful URLs in memory only; never include them in exception text."""
    def __init__(self, images, diagnostics):
        super().__init__('Four-image generation incomplete; no automatic retry')
        self.images = images
        self.diagnostics = diagnostics

def image_data_url(image):
    return f'data:{image.content_type};base64,' + base64.b64encode(image.data).decode('ascii')

class FourImageOrchestrator:
    def __init__(self, image_provider):
        self.image_provider = image_provider

    async def generate(self, plan, model, request, *, pose_prompt=None, prepared=None, diagnostics=None):
        started = time.perf_counter()
        audit = diagnostics if diagnostics is not None else {}
        audit.setdefault('run_id', uuid4().hex)
        audit['images'] = {}
        try:
            return await self._generate(plan, model, request, pose_prompt, prepared, audit)
        finally:
            audit['image_total_seconds'] = round(time.perf_counter() - started, 3)
            logger.info('Direct images completed: run_id=%s elapsed_seconds=%.3f',
                        audit['run_id'], audit['image_total_seconds'])

    async def _generate(self, plan, model, request, pose_prompt, prepared, audit):
        parse_plan(json.dumps(plan))
        validate_prompt(plan['image_1_prompt'])
        prompts, files = prepared if prepared is not None else build_followup_prompts(request.back_image, pose_prompt, brand_mode=request.brand_mode)
        if not all((model.reference_frontimage, model.reference_back_image, model.reference_45_image)):
            raise ValueError('All three model reference angles are required')

        async def generate_one(index, prompt, references, roles, source):
            entry = dict(prompt=prompt, prompt_source=source,
                         prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                         references=[{'position': n, 'role': role,
                                      'source_type': 'inline_image' if ref.startswith('data:') else 'remote_image',
                                      'reference_sha256': hashlib.sha256(ref.encode('utf-8')).hexdigest()}
                                     for n, (role, ref) in enumerate(zip(roles, references), 1)],
                         success=False)
            audit['images'][index] = entry
            started = time.perf_counter()
            try:
                options = {'size': '1728x2304', 'watermark': False} if index == 4 and request.brand_mode == 'baixiaot' else {}
                result = await self.image_provider.generate_image(prompt, references, **options)
                entry['success'] = True
                return result
            except Exception as exc:
                # SeedreamError diagnostics are already scrubbed by the provider.
                from .seedream import SeedreamError
                entry['error'] = dict(exc.diagnostics) if isinstance(exc, SeedreamError) else {
                    'failure_stage': 'image_generation', 'error_code': None, 'http_status': None}
                raise
            finally:
                entry['api_seconds'] = round(time.perf_counter() - started, 3)
                logger.info('Direct image: run_id=%s index=%s success=%s api_seconds=%.3f error=%s',
                            audit['run_id'], index, entry['success'], entry['api_seconds'], entry.get('error'))

        # Keep the previously verified image-1 reference order and Qwen prompt.
        references = [model.reference_frontimage, image_data_url(request.front_image)]
        roles = ['model_front', 'product_front']
        if request.back_image is not None:
            references.append(image_data_url(request.back_image))
            roles.append('product_back')
        first = await generate_one(1, plan['image_1_prompt'], references, roles, 'qwen:image_1_prompt')
        jobs = []
        for index, reference, role in ((2, model.reference_back_image, 'model_back'),
                                        (3, model.reference_45_image, 'model_side'),
                                        (4, model.reference_frontimage, 'model_front')):
            refs, roles = [first, reference], ['generated_image_1', role]
            if index == 2 and request.back_image is not None:
                refs.append(image_data_url(request.back_image))
                roles.append('product_back')
            jobs.append(generate_one(index, prompts[index], refs, roles, files[index]))
        # Finish already-paid siblings; never automatically retry a failed branch.
        following = await asyncio.gather(*jobs, return_exceptions=True)
        if any(isinstance(item, BaseException) for item in following):
            raise PartialGenerationError([first, *[None if isinstance(item, BaseException) else item
                                                   for item in following]], audit)
        return [first, *following]

class DirectGenerationProvider:
    def __init__(self, *, vision=None, marketing=None, planner=None, images=None,
                 model_selector=None, pose_selector=None, brand_image4_pose_selector=None):
        self.injected_clients = all(x is not None for x in (vision, marketing, planner, images))
        self.vision = vision or GeminiVisionProvider()
        self.marketing = marketing or QwenMarketingProvider()
        self.planner = planner or FourImagePromptPlanner()
        self.images = FourImageOrchestrator(images or SeedreamProvider())
        self.model_selector = model_selector or ModelSelector()
        self.pose_selector = pose_selector or PoseSelector()
        self.brand_image4_pose_selector = brand_image4_pose_selector or BrandImage4PoseSelector()

    async def generate_product_assets(self, request):
        production = os.getenv('APP_ENV', '').strip().lower() == 'production'
        switch = 'DIRECT_PRODUCTION_ENABLED' if production else 'DIRECT_TEST_ALLOW_PAID_API'
        if not self.injected_clients and os.getenv(switch, '') != '1':
            raise DirectGenerationDisabledError('Direct API access is disabled')
        started = time.perf_counter()
        audit = {'run_id': uuid4().hex, 'success': False, 'stages': {}}
        try:
            result = await self._generate_product_assets(request, audit)
            audit['success'] = True
            return result
        finally:
            audit['total_seconds'] = round(time.perf_counter() - started, 3)
            logger.info('Direct generation completed: run_id=%s elapsed_seconds=%.3f',
                        audit['run_id'], audit['total_seconds'])

    async def _generate_product_assets(self, request, audit):
        async def timed(stage, coroutine):
            started = time.perf_counter()
            entry = {'success': False}
            audit['stages'][stage] = entry
            try:
                result = await coroutine
                entry['success'] = True
                return result
            finally:
                entry['elapsed_seconds'] = round(time.perf_counter() - started, 3)
                logger.info('Direct stage: run_id=%s stage=%s success=%s elapsed_seconds=%.3f',
                            audit['run_id'], stage, entry['success'], entry['elapsed_seconds'])

        # Preflight brand assets before any paid call.
        if request.brand_mode == "baixiaot":
            load_brand_logo()
        # Preflight all TXT files and the uploaded back photo before any paid call.
        pose = self.pose_selector.select_random()
        pose_prompt = getattr(pose, 'pose_prompt', None)
        brand_image4_pose_prompt = None
        if request.brand_mode == 'baixiaot':
            # Keep the exact selection in task-local diagnostics for same-task reuse.
            # No automatic retry is introduced; new requests receive new task contexts.
            if 'brand_image4_pose' not in audit:
                audit['brand_image4_pose'] = asdict(self.brand_image4_pose_selector.select_random())
            brand_image4_pose_prompt = audit['brand_image4_pose']['pose_prompt']
        prepared = build_followup_prompts(request.back_image, pose_prompt, brand_mode=request.brand_mode,
                                          brand_image4_pose_prompt=brand_image4_pose_prompt)
        model = (self.model_selector.select_baixiaot() if request.brand_mode == 'baixiaot'
                 else self.model_selector.select_random())
        if request.brand_mode == 'baixiaot':
            # Only disambiguate identity in this request's in-memory image-3 text.
            prompts, files = prepared
            prompts[3] = prompts[3].replace('M001', model.model_id)
        audit['brand_mode'] = request.brand_mode
        audit['selected_model_id'] = model.model_id
        if not all((model.reference_frontimage, model.reference_back_image, model.reference_45_image)):
            raise ValueError('All three model reference angles are required')
        analysis = await timed('gemini_analysis', self.vision.analyze_product(request.front_image, request.back_image))
        context = dict(request.planning_context)
        context.update(gemini_analysis=analysis.to_dict(), selected_model_id=model.model_id,
                       model_profile=model.model_profile, model_prompt=model.model_prompt,
                       hairstyle=model.hairstyle, model=asdict(model), pose_name=pose.pose_name,
                       pose_prompt=pose_prompt,
                       **select_footwear(analysis.product_type, analysis.style_tags))
        context.setdefault('product_type', analysis.product_type)
        context.setdefault('style_tags', analysis.style_tags)
        context['has_back_reference'] = request.back_image is not None
        # Missing garment locks/structures remain missing, never invented as confirmed facts.
        plan = await timed('qwen_planning', self.planner.plan(context))
        images, marketing = await asyncio.gather(
            self.images.generate(plan, model, request, prepared=prepared, diagnostics=audit),
            timed('qwen_marketing', self.marketing.generate_copy(analysis)), return_exceptions=True)
        if isinstance(images, BaseException):
            raise images
        if isinstance(marketing, BaseException):
            raise PartialGenerationError(images, audit) from None
        snapshot = {}
        try:
            from ..config import get_gemini_vision_model_name, get_qwen_marketing_model_name
            snapshot = json.loads(json.dumps({
                'fashion_analysis': analysis.to_dict(), 'qwen_plan': plan,
                'executed_prompts': {str(i): {'prompt': entry['prompt'], 'source': entry['prompt_source']}
                                     for i, entry in audit['images'].items()},
                'selection': {'model': {key: getattr(model, key, None) for key in
                    ('model_id', 'model_name', 'visual_age', 'temperament', 'hairstyle',
                     'hair_color', 'body_type', 'fit_tags', 'suitable_products', 'model_prompt', 'model_profile')},
                    'pose': {'pose_id': getattr(pose,'pose_id',None), 'pose_name': pose.pose_name,'pose_prompt':pose_prompt},
                    'brand_image4_pose': audit.get('brand_image4_pose'), 'brand_mode': request.brand_mode,
                    'footwear': {key: context.get(key) for key in
                                 ('shoe_id','shoe_name','shoe_type','shoe_color','shoe_prompt','shoe_lock')}},
                'gemini_model': getattr(self.vision,'model',None) or get_gemini_vision_model_name(),
                'qwen_model': getattr(getattr(self.planner,'client',None),'model',None) or get_qwen_marketing_model_name(),
            }, ensure_ascii=False))
        except Exception:
            logger.warning('Generation context snapshot unavailable: run_id=%s',audit['run_id'])
        return GenerationResult(success=True, images=images, marketing=marketing.to_dict(),
                                usage={}, provider_metadata={'provider': 'direct', 'plan': plan,
                                                             'diagnostics': audit, 'generation_context': snapshot})
