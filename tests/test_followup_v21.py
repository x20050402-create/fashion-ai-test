import asyncio
import io
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import httpx
from PIL import Image
from backend.ai.prompts.followup_v21 import render_node
from scripts.seedream_followup_test import generate_followups, build_prompts, IMAGE3_PROMPT

class FollowupTests(unittest.IsolatedAsyncioTestCase):
    def test_templates(self):
        for i in (2,3,4):
            prompt=render_node(i,'保留条纹方向','轻微移重心')
            self.assertNotIn('{{',prompt)
            self.assertEqual(prompt.count('【本图补充要求】'),1)
            self.assertIn('70%–78%',prompt)
        with self.assertRaises(ValueError): render_node(4,'','{{pose_prompt}}')
        with self.assertRaises(ValueError): render_node(2,'【完整规划器输出】')

    async def test_concurrency_refs_order_and_original_bytes(self):
        calls=[]; ready=asyncio.Event()
        async def generate(prompt,refs):
            calls.append((prompt,refs))
            if len(calls)==3: ready.set()
            await asyncio.wait_for(ready.wait(),1)
            return 'https://example.invalid/result.png'
        buf=io.BytesIO();Image.new('RGB',(20,20)).save(buf,format='PNG'); original=buf.getvalue()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=original))) as client:
            with tempfile.TemporaryDirectory() as d:
                results=await generate_followups(SimpleNamespace(generate_image=generate),client,
                    SimpleNamespace(reference_back_image='back',reference_45_image='side',reference_frontimage='front'),
                    'anchor',{2:'p2',3:'p3',4:'p4'},Path(d))
                self.assertEqual([r['image_index'] for r in results],[2,3,4])
                self.assertEqual(calls,[('p2',['anchor','back']),('p3',['anchor','side']),('p4',['anchor','front'])])
                for r in results:
                    self.assertTrue(r['success'])
                    self.assertEqual(Path(r['output_path']).read_bytes(),original)

    async def test_partial_failure_keeps_success(self):
        from backend.ai.providers.seedream import SeedreamError
        async def generate(prompt,refs):
            if prompt=='p3': raise SeedreamError({'error_code':'RateLimit','http_status':429})
            return 'https://example.invalid/result.png'
        buf=io.BytesIO();Image.new('RGB',(20,20)).save(buf,format='PNG')
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=buf.getvalue()))) as client:
            with tempfile.TemporaryDirectory() as d:
                results=await generate_followups(SimpleNamespace(generate_image=generate),client,
                    SimpleNamespace(reference_back_image='back',reference_45_image='side',reference_frontimage='front'),
                    'anchor',{2:'p2',3:'p3',4:'p4'},Path(d))
                self.assertEqual([r['success'] for r in results],[True,False,True])
                self.assertEqual(results[1]['http_status'],429)

    async def test_only_image3_prompt_order_diagnostics(self):
        from backend.ai.providers.seedream import SeedreamProvider
        prompts=build_prompts((3,), 'must not append', 'must not append')
        self.assertEqual(prompts[3], IMAGE3_PROMPT.read_text(encoding='utf-8').strip())
        self.assertNotIn('must not append',prompts[3])
        calls=[]
        buf=io.BytesIO();Image.new('RGB',(20,20)).save(buf,format='PNG'); raw=buf.getvalue()
        anchor='data:image/png;base64,cHJpdmF0ZQ=='
        side='https://example.invalid/side?signature=private'
        def handler(request):
            if request.method=='POST':
                body=json.loads(request.content);calls.append(body)
                self.assertEqual(body['image'],[anchor,side])
                self.assertEqual(body['prompt'],prompts[3])
                return httpx.Response(200,json={'data':[{'url':'https://example.invalid/new.png'}]})
            return httpx.Response(200,content=raw)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)
                results=await generate_followups(SeedreamProvider(http_client=client,api_key='mock'),client,
                    SimpleNamespace(reference_back_image='unused',reference_45_image=side,reference_frontimage='unused'),
                    anchor,prompts,p)
                self.assertEqual(len(calls),1)
                self.assertEqual([r['image_index'] for r in results],[3])
                self.assertEqual((p/'image_3.png').read_bytes(),raw)
                self.assertFalse((p/'image_2.png').exists())
                self.assertFalse((p/'image_4.png').exists())
                text=(p/'diagnostic_3.json').read_text(encoding='utf-8')
                diag=json.loads(text)
                self.assertEqual(diag['prompt_sha256'],hashlib.sha256(prompts[3].encode()).hexdigest())
                self.assertEqual([r['role'] for r in diag['references']],['product_image1','model_M001_angle45'])
                self.assertNotIn(anchor,text);self.assertNotIn(side,text)
                self.assertNotIn('signature=private',text)

    async def test_unresolved_variable_rejected_before_call(self):
        async def forbidden(*args):
            self.fail('API should not be called')
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                await generate_followups(SimpleNamespace(generate_image=forbidden),None,None,'a',{3:'{{image_prompt}}'},Path(d))

    async def test_only_image4_order_prompt_and_diagnostics(self):
        from backend.ai.providers.seedream import SeedreamProvider
        prompts=build_prompts((4,), '不要拼接此补充', '轻微转身，双手自然放松')
        from scripts.seedream_followup_test import IMAGE4_PROMPT
        self.assertEqual(prompts[4], IMAGE4_PROMPT.read_text(encoding='utf-8').strip().replace('{{pose_prompt}}','轻微转身，双手自然放松'))
        self.assertIn('轻微转身，双手自然放松',prompts[4])
        self.assertNotIn('{{',prompts[4]); self.assertNotIn('不要拼接此补充',prompts[4])
        calls=[]
        buf=io.BytesIO(); Image.new('RGB',(20,20)).save(buf,format='PNG'); raw=buf.getvalue()
        def handler(request):
            if request.method=='POST':
                body=json.loads(request.content); calls.append(body)
                self.assertEqual(body['image'],['anchor','https://example.invalid/front'])
                self.assertEqual(body['prompt'],prompts[4])
                return httpx.Response(200,json={'data':[{'url':'https://example.invalid/result'}]})
            return httpx.Response(200,content=raw)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)
                results=await generate_followups(SeedreamProvider(http_client=client,api_key='mock'),client,
                    SimpleNamespace(reference_back_image='unused',reference_45_image='unused',reference_frontimage='https://example.invalid/front'),
                    'anchor',prompts,p)
                self.assertEqual(len(calls),1)
                self.assertEqual([r['image_index'] for r in results],[4])
                self.assertEqual((p/'image_4.png').read_bytes(),raw)
                self.assertFalse((p/'image_2.png').exists()); self.assertFalse((p/'image_3.png').exists())
                diagnostic=json.loads((p/'diagnostic_4.json').read_text(encoding='utf-8'))
                self.assertEqual([r['role'] for r in diagnostic['references']],['product_image1','model_M001_front'])
                self.assertEqual(diagnostic['prompt_sha256'],hashlib.sha256(prompts[4].encode()).hexdigest())

    def test_image4_requires_resolved_pose(self):
        for pose in ('', '{{pose_prompt}}'):
            with self.assertRaises(ValueError): build_prompts((4,), '', pose)

    async def test_image2_verbatim_single_call_and_order(self):
        from scripts.seedream_followup_test import IMAGE2_PROMPT
        from backend.ai.providers.seedream import SeedreamProvider
        before=IMAGE2_PROMPT.read_bytes()
        prompts=build_prompts((2,), '不得追加', '不得追加')
        self.assertEqual(prompts[2],before.decode('utf-8-sig'))
        calls=[]
        buf=io.BytesIO();Image.new('RGB',(20,20)).save(buf,format='PNG');raw=buf.getvalue()
        def handler(request):
            if request.method=='POST':
                body=json.loads(request.content); calls.append(body)
                self.assertEqual(body['image'],['anchor','https://example.invalid/back'])
                self.assertEqual(body['prompt'],before.decode('utf-8-sig'))
                return httpx.Response(200,json={'data':[{'url':'https://example.invalid/result'}]})
            return httpx.Response(200,content=raw)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)
                results=await generate_followups(SeedreamProvider(http_client=client,api_key='mock'),client,
                    SimpleNamespace(reference_back_image='https://example.invalid/back',reference_45_image='unused',reference_frontimage='unused'),
                    'anchor',prompts,p)
                self.assertEqual(len(calls),1)
                self.assertEqual([r['image_index'] for r in results],[2])
                self.assertTrue(results[0]['success'])
                self.assertEqual((p/'image_2.png').read_bytes(),raw)
                self.assertFalse((p/'image_3.png').exists());self.assertFalse((p/'image_4.png').exists())
                diag=json.loads((p/'diagnostic_2.json').read_text(encoding='utf-8'))
                self.assertEqual([r['role'] for r in diag['references']],['product_image1','model_M001_back'])
                self.assertEqual(diag['prompt'],before.decode('utf-8-sig'))
        self.assertEqual(IMAGE2_PROMPT.read_bytes(),before)

    async def test_image2_three_refs_verbatim_and_order(self):
        from unittest.mock import patch
        from backend.ai.providers.seedream import SeedreamProvider
        from scripts.seedream_followup_test import IMAGE2_PROMPT
        calls=[]
        buf=io.BytesIO(); Image.new('RGB',(20,20)).save(buf,format='PNG');raw=buf.getvalue()
        def handler(request):
            if request.method=='POST':
                body=json.loads(request.content);calls.append(body)
                self.assertEqual(body['image'],['anchor','https://example.invalid/back','product-back'])
                self.assertEqual(body['prompt'],'Mock三图原文\r\n保留换行\r\n')
                return httpx.Response(200,json={'data':[{'url':'https://example.invalid/result'}]})
            return httpx.Response(200,content=raw)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); fixture=p/'three.txt';fixture.write_bytes('Mock三图原文\r\n保留换行\r\n'.encode('utf-8'))
            with patch('scripts.seedream_followup_test.IMAGE2_THREE_REFS_PROMPT',fixture):
                prompts=build_prompts((2,), '', '', back_image='product-back')
                self.assertEqual(build_prompts((2,), '', '')[2],IMAGE2_PROMPT.read_bytes().decode('utf-8-sig'))
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    results=await generate_followups(SeedreamProvider(http_client=client,api_key='mock'),client,
                        SimpleNamespace(reference_back_image='https://example.invalid/back',reference_45_image='unused',reference_frontimage='unused'),
                        'anchor',prompts,p,back_image='product-back')
                self.assertEqual(len(calls),1);self.assertTrue(results[0]['success'])
                diag=json.loads((p/'diagnostic_2.json').read_text(encoding='utf-8'))
                self.assertEqual(diag['image2_mode'],'B')
                self.assertEqual([r['role'] for r in diag['references']],['product_image1','model_M001_back','product_back_original'])
                self.assertEqual((p/'image_2.png').read_bytes(),raw)

    def test_missing_three_prompt_fails_and_other_prompts_unchanged(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            with patch('scripts.seedream_followup_test.IMAGE2_THREE_REFS_PROMPT',Path(d)/'missing.txt'):
                with self.assertRaisesRegex(ValueError, 'Prompt 文件缺失'): build_prompts((2,), '', '', back_image='back')
                self.assertEqual(build_prompts((3,4),'','动作',back_image='back'),build_prompts((3,4),'','动作'))

    def test_invalid_back_image_is_explicit(self):
        from scripts.seedream_followup_test import read_back_reference
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'invalid.jpg'
            with self.assertRaisesRegex(ValueError,'不存在'): read_back_reference(p)
            p.write_bytes(b'not an image')
            with self.assertRaisesRegex(ValueError,'无效'): read_back_reference(p)
        self.assertIsNone(read_back_reference(None))
