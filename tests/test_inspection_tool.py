import asyncio
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import httpx

from backend.inspection.tool import InspectionTool
from backend.inspection.vision import GeminiInspectionProvider, VisionConfig
from tests.inspection_fixtures import GID, UID, ResourceFixture, api_response
from tests.test_inspection_rules import complete_payload


class InspectionToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = ResourceFixture(self.temp.name)
        self.calls = 0
        self.payload = complete_payload()
        self.after_call = None
        async def handler(request):
            self.calls += 1
            if self.after_call:
                self.after_call()
            return httpx.Response(200, json=api_response(self.payload))
        self.provider = GeminiInspectionProvider(VisionConfig(True, 'fake-key', 'gemini-test'),
                                                  transport=httpx.MockTransport(handler))
        self.tool = InspectionTool(self.fixture.loader(), self.provider)

    async def run_tool(self):
        return await self.tool.run('inspection-test', UID, GID)

    async def test_missing_lock_is_review_even_when_model_reports_all_match(self):
        result = await self.run_tool()
        record = result['execution']
        self.assertEqual(record['inspection_status'], 'COMPLETED')
        self.assertEqual(record['overall_status'], 'REVIEW')
        self.assertEqual(record['generation_id'], GID)
        self.assertEqual(len(record['report']['image_results']), 4)
        self.assertIn('garment_lock', record['report']['missing_sources'])
        self.assertEqual(len(result['input_manifest']), 5)
        self.assertEqual(self.calls, 1)

    async def test_clear_authenticity_mismatch_still_fails_without_lock(self):
        self.payload['observations'][0].update(outcome='MISMATCH', severity='MINOR')
        result = await self.run_tool()
        self.assertEqual(result['execution']['overall_status'], 'FAIL')
        self.assertTrue(result['execution']['report']['manual_review_required'])

    async def test_no_originals_returns_review_without_paid_call(self):
        self.fixture.record['context'] = None
        result = await self.run_tool()
        self.assertEqual(result['execution']['overall_status'], 'REVIEW')
        self.assertEqual(result['metrics']['call_count'], 0)
        self.assertEqual(self.calls, 0)

    async def test_disabled_skips_lookup_storage_and_model(self):
        loader = Mock()
        tool = InspectionTool(loader, GeminiInspectionProvider())
        result = await tool.run('inspection-test', UID, GID)
        self.assertEqual(result['execution']['error_code'], 'INSPECTION_DISABLED')
        loader.load.assert_not_called()
        self.assertIsNone(result['execution']['overall_status'])

    async def test_bad_asset_is_error_with_no_report_and_no_model(self):
        self.fixture.tos.objects.clear()
        result = await self.run_tool()
        self.assertEqual(result['execution']['error_code'], 'ASSET_UNAVAILABLE')
        self.assertIsNone(result['execution']['report'])
        self.assertEqual(self.calls, 0)

    async def test_delete_while_model_runs_drops_report(self):
        self.after_call = lambda: self.fixture.record['context'].update(status='DELETING')
        result = await self.run_tool()
        self.assertEqual(result['execution']['error_code'], 'CANCELLED')
        self.assertIsNone(result['execution']['overall_status'])
        self.assertIsNone(result['execution']['report'])
        self.assertEqual(result['input_manifest'], [])
        self.assertEqual(result['metrics']['call_count'], 1)

    async def test_account_removed_while_model_runs_drops_report(self):
        self.after_call = lambda: self.fixture.record.update(user_exists=False)
        result = await self.run_tool()
        self.assertEqual(result['execution']['error_code'], 'CANCELLED')

    async def test_snapshot_replaced_while_model_runs_drops_report(self):
        self.after_call = lambda: self.fixture.record['context'].update(executed_prompts_json='{}')
        result = await self.run_tool()
        self.assertEqual(result['execution']['error_code'], 'CANCELLED')

    async def test_model_invalid_response_never_means_quality_fail(self):
        self.payload = {'overall_status': 'FAIL'}
        result = await self.run_tool()
        self.assertEqual(result['execution']['inspection_status'], 'ERROR')
        self.assertEqual(result['execution']['error_code'], 'INVALID_RESPONSE')
        self.assertIsNone(result['execution']['overall_status'])

    async def test_model_timeout_leaves_generation_and_credits_untouched(self):
        before = copy.deepcopy(self.fixture.record)
        def timeout(request):
            raise httpx.ReadTimeout('private data')
        self.tool.provider = GeminiInspectionProvider(VisionConfig(True, 'fake-key', 'gemini-test'),
                                                       transport=httpx.MockTransport(timeout))
        result = await self.run_tool()
        self.assertEqual(result['execution']['error_code'], 'PROVIDER_TIMEOUT')
        self.assertIsNone(result['execution']['overall_status'])
        self.assertEqual(before, self.fixture.record)

    async def test_repeated_explicit_calls_are_not_automatic_retries(self):
        await self.run_tool()
        self.assertEqual(self.calls, 1)
        await self.tool.run('inspection-manual-second', UID, GID)
        self.assertEqual(self.calls, 2)

    async def test_concurrent_calls_do_not_share_result_identity(self):
        results = await asyncio.gather(*(self.tool.run(f'inspection-{i}', UID, GID) for i in range(3)))
        self.assertEqual({r['execution']['inspection_id'] for r in results}, {'inspection-0', 'inspection-1', 'inspection-2'})
        self.assertTrue(all(r['metrics']['call_count'] == 1 for r in results))
        self.assertEqual(self.calls, 3)

    async def test_tool_does_not_modify_any_fixture_file_or_record(self):
        def files():
            return {str(p): p.read_bytes() for p in Path(self.temp.name).rglob('*') if p.is_file()}
        before, record = files(), copy.deepcopy(self.fixture.record)
        await self.run_tool()
        self.assertEqual(files(), before)
        self.assertEqual(self.fixture.record, record)
