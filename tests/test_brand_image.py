import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image
from backend.ai import brand_image
from backend.ai.prompts.product_first import build_followup_prompts, PROMPT_DIR
from backend.ai.providers.seedream import SeedreamProvider
from backend.ai.model_pose import ModelRepository
from backend.ai.schemas import GenerationRequest
from tests.test_direct_generation import REQUEST
from tests.test_v2_backend_integration import make_provider


def png(size=(300, 400), color=(211, 220, 227)):
    data = io.BytesIO()
    Image.new('RGB', size, color).save(data, format='PNG')
    return data.getvalue()


def main_module():
    with patch('dotenv.load_dotenv'):
        from backend import main
    return main


class BrandImageTests(unittest.IsolatedAsyncioTestCase):
    def test_prompt_selection_and_first_three_unchanged(self):
        normal, nf = build_followup_prompts(pose_prompt='TEST_ACTION')
        brand, bf = build_followup_prompts(pose_prompt='TEST_ACTION', brand_mode='baixiaot', brand_image4_pose_prompt='品牌独立动作')
        self.assertEqual(normal[2], brand[2])
        self.assertEqual(normal[3], brand[3])
        self.assertEqual(normal[4], (PROMPT_DIR / nf[4]).read_bytes().decode('utf-8-sig').replace('{{pose_prompt}}', 'TEST_ACTION'))
        self.assertEqual(brand[4], (PROMPT_DIR / bf[4]).read_bytes().decode('utf-8-sig').replace('{{brand_image4_pose_prompt}}', '品牌独立动作'))
        self.assertNotIn('TEST_ACTION', brand[4])
        self.assertNotIn('{{', brand[4])
        self.assertEqual(bf[4], 'image4_baixiaot_product_first.txt')

    async def test_same_model_first_three_and_only_fourth_options(self):
        model = ModelRepository().get_model_by_id('M004')
        p = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor')))
        p.model_selector = SimpleNamespace(select_baixiaot=Mock(return_value=model))
        result = await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
        p.model_selector.select_baixiaot.assert_called_once()
        calls = p.images.image_provider.generate_image.call_args_list
        self.assertEqual(len(calls), 4)
        normal = build_followup_prompts()[0]
        self.assertEqual(calls[0].args[0], 'image_1_prompt')
        self.assertEqual(calls[0].args[1][0], model.reference_frontimage)
        for i, ref in ((1,model.reference_back_image),(2,model.reference_45_image),(3,model.reference_frontimage)):
            self.assertEqual(calls[i].args[1], ['https://example.invalid/anchor', ref])
        self.assertEqual(calls[1].args[0], normal[2])
        self.assertEqual(calls[2].args[0], normal[3].replace('M001','M004'))
        self.assertTrue(all(not c.kwargs for c in calls[:3]))
        self.assertEqual(calls[3].kwargs, {'size':'1728x2304','watermark':False})
        self.assertEqual(result.provider_metadata['diagnostics']['selected_model_id'], 'M004')

    async def test_real_http_client_request_options_do_not_leak(self):
        bodies=[]
        def handler(request):
            import json
            bodies.append(json.loads(request.content))
            return httpx.Response(200,json={'data':[{'url':'https://example.invalid/result'}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p=SeedreamProvider(http_client=client,api_key='mock',size='2048x2048')
            await p.generate_image('brand',['https://example.invalid/a','https://example.invalid/b'],size='1728x2304',watermark=False)
            await p.generate_image('normal',['https://example.invalid/a'])
        self.assertEqual((bodies[0]['size'],bodies[0]['watermark']),('1728x2304',False))
        self.assertEqual((bodies[1]['size'],bodies[1]['watermark']),('2048x2048',True))
        self.assertFalse(bodies[0]['stream'])

    def test_actual_logo_transparency_geometry_and_readable_output(self):
        logo=brand_image.load_brand_logo()
        self.assertEqual(logo.mode,'RGBA')
        self.assertEqual(logo.getchannel('A').getextrema(),(0,255))
        position,size=brand_image.logo_geometry((1728,2304),logo.size)
        self.assertEqual(position,(104,104))
        self.assertLessEqual(abs(size[1]-size[0]*logo.height/logo.width),0.5)
        data,kind=brand_image.compose_brand_image(png(), 'image/png')
        self.assertEqual(kind,'image/png')
        with Image.open(io.BytesIO(data)) as im:
            im.load();self.assertEqual(im.size,(300,400))
            self.assertEqual(im.getpixel((0,0)),brand_image.BACKGROUND)
            x,y=brand_image.logo_geometry(im.size,logo.size)[0]
            w,h=brand_image.logo_geometry(im.size,logo.size)[1]
            self.assertTrue(any(pixel!=brand_image.BACKGROUND for pixel in im.crop((x,y,x+w,y+h)).getdata()))
            self.assertEqual(im.getpixel((150,300)),brand_image.BACKGROUND)

    def test_canvas_adapts_without_cropping_or_stretching(self):
        for size in ((400,400),(300,600),(301,400)):
            data,_=brand_image.compose_brand_image(png(size,(201,30,40)),'image/png')
            with Image.open(io.BytesIO(data)) as im:
                self.assertEqual(im.width*4,im.height*3)
                self.assertGreaterEqual(im.width,size[0]);self.assertGreaterEqual(im.height,size[1])
                # Bottom corners of the original garment region remain intact.
                x=(im.width-size[0])//2;y=(im.height-size[1])//2
                self.assertEqual(im.getpixel((x,y+size[1]-1)),(201,30,40))
                self.assertEqual(im.getpixel((x+size[0]-1,y+size[1]-1)),(201,30,40))

    async def test_missing_logo_stops_before_paid_stages(self):
        p=make_provider(SimpleNamespace(generate_image=AsyncMock()))
        with patch.object(brand_image,'LOGO_PATH',Path('does-not-exist-logo.png')):
            with self.assertRaises(brand_image.BrandImageError):
                await p.generate_product_assets(GenerationRequest(REQUEST.front_image,brand_mode='baixiaot'))
        p.vision.analyze_product.assert_not_called();p.planner.plan.assert_not_called()
        p.images.image_provider.generate_image.assert_not_called()

    def test_invalid_image_or_opaque_logo_fails(self):
        for data,kind in ((b'bad','image/png'),(png(),'image/jpeg')):
            with self.assertRaises(brand_image.BrandImageError):brand_image.compose_brand_image(data,kind)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'logo.png';path.write_bytes(png())
            with patch.object(brand_image,'LOGO_PATH',path):
                with self.assertRaises(brand_image.BrandImageError):brand_image.load_brand_logo()

    async def test_tos_receives_final_png_and_each_source_downloaded_once(self):
        main=main_module();raw=png();final,_=brand_image.compose_brand_image(raw,'image/png');captured=[]
        def upload(items,**kwargs):
            captured.extend(items)
            return main.TosUploadBatchResult([main.TosUploadResult(i.image_index,i.object_key,i.filename,True,0) for i in items],0,0)
        with patch.object(main,'is_tos_storage_enabled',return_value=True),patch.object(main,'TosStorageClient'),patch.object(main,'_upload_tos_images_in_parallel',side_effect=upload),patch.object(main,'_fetch_trusted_image',new=AsyncMock(return_value=(raw,'image/png'))) as download:
            urls=await main._persist_generated_images(['https://example.invalid/'+str(i) for i in range(4)],1,'mock',brand_mode='baixiaot')
        self.assertEqual(download.await_count,4);self.assertEqual(len(urls),4)
        self.assertEqual([i.image_bytes for i in captured[:3]],[raw]*3)
        self.assertEqual(captured[3].image_bytes,final);self.assertNotEqual(raw,final)
        self.assertEqual(captured[3].content_type,'image/png')

    async def test_failure_prevents_storage(self):
        main=main_module()
        with patch.object(main,'_fetch_trusted_image',new=AsyncMock(return_value=(b'bad','image/png'))),patch.object(main,'_persist_generated_images_to_tos',new=AsyncMock()) as tos,patch.object(main,'_persist_generated_images_to_legacy_volume',new=AsyncMock()) as volume:
            with self.assertRaises(brand_image.BrandImageError):
                await main._persist_generated_images(['https://example.invalid/a']*4,1,'mock',brand_mode='baixiaot')
            tos.assert_not_called();volume.assert_not_called()

    async def test_normal_does_not_compose(self):
        main=main_module()
        with patch.object(main,'is_tos_storage_enabled',return_value=False),patch.object(main,'compose_brand_image',side_effect=AssertionError('must not compose')),patch.object(main,'_persist_generated_images_to_legacy_volume',new=AsyncMock(return_value=['stored']*4)) as volume:
            self.assertEqual(await main._persist_generated_images(['url']*4,1,'mock'),['stored']*4)
            volume.assert_awaited_once_with(['url']*4,1)

    async def test_final_file_history_and_failure_credit_transaction(self):
        main=main_module()
        from backend import database
        class ClosingConnection(sqlite3.Connection):
            def __exit__(self,*args):
                try:return super().__exit__(*args)
                finally:self.close()
        with tempfile.TemporaryDirectory() as directory:
            def connect():
                c=sqlite3.connect(str(Path(directory)/'test.db'),factory=ClosingConnection);c.row_factory=sqlite3.Row;return c
            with patch.object(database,'get_connection',connect),patch.dict(os.environ,{'IMAGE_STORAGE_BACKEND':'','RAILWAY_VOLUME_MOUNT_PATH':directory}),patch.object(main,'GENERATION_TASKS',{}),patch.object(main,'_require_sufficient_disk_space'):
                database.init_db();user=database.create_user(username='offline-brand',password_hash='mock',remaining_credits=3)
                p=make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/image')))
                p.model_selector=SimpleNamespace(select_baixiaot=Mock(return_value=ModelRepository().get_model_by_id('M004')))
                with patch.object(main,'AI_ORCHESTRATOR',p),patch.object(main,'_fetch_trusted_image',new=AsyncMock(return_value=(png(),'image/png'))):
                    main.GENERATION_TASKS['success']={}
                    await main._run_generate_task('success',user.id,REQUEST.front_image,None,'baixiaot')
                    self.assertEqual(main.GENERATION_TASKS['success']['status'],'success')
                    history=database.list_generations_for_user(user.id);self.assertEqual(len(history),1)
                    result=main.GENERATION_TASKS['success']['result']
                    saved=Path(directory)/'generated_images'/str(user.id)/result['images'][3].rsplit('/',1)[-1]
                    self.assertEqual(saved.read_bytes(),brand_image.compose_brand_image(png(),'image/png')[0])
                    self.assertEqual(main._generation_image_keys_from_urls(user.id,result['images'])[1][3],history[0].image_4_key)
                    self.assertEqual(database.get_user_by_id(user.id).remaining_credits,2)
                    with patch.object(main,'compose_brand_image',side_effect=brand_image.BrandImageError('品牌图4合成失败')):
                        main.GENERATION_TASKS['failure']={}
                        await main._run_generate_task('failure',user.id,REQUEST.front_image,None,'baixiaot')
                    self.assertEqual(main.GENERATION_TASKS['failure']['status'],'failed')
                    self.assertIn('品牌图4',main.GENERATION_TASKS['failure']['detail'])
                    self.assertEqual(database.get_user_by_id(user.id).remaining_credits,2)
                    self.assertEqual(len(database.list_generations_for_user(user.id)),1)
                    self.assertEqual(p.images.image_provider.generate_image.await_count,8)
