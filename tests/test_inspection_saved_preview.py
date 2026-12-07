"""Saved preview only: isolated artifacts, no model, database or TOS."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import inspection_saved_preview as preview


class SavedPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.samples = root / 'samples'
        self.directory = self.samples / 'sample_003'
        self.directory.mkdir(parents=True)
        self.images = root / 'images'
        self.images.mkdir()
        image = self.images / 'photo.jpg'
        image.write_bytes(b'original-jpeg-fixture')
        self.report = {'inspection_id': 'local-inspection', 'generation_id': 'sample003generation',
                       'image_results': [{'checks': [{'status': 'PASS'}]}], 'cross_image_results': []}
        values = {
            'vision_result.json': {'metrics': {'model': 'fixture', 'elapsed_seconds': 1},
                                  'observations_payload': {'observations': []}},
            'rule_report.json': self.report,
            'request_manifest.json': {'source_ids': ['image_1', 'image_2', 'image_3', 'image_4']},
            'input_manifest.json': {'assets': [{'source_id': 'image_1', 'path': str(image),
                'bytes': image.stat().st_size, 'sha256': hashlib.sha256(image.read_bytes()).hexdigest()}]},
        }
        for name, value in values.items():
            (self.directory / name).write_text(json.dumps(value), encoding='utf-8')
        self.freeze()
        for name, value in [('SAMPLES', self.samples), ('IMAGE_ROOT', self.images)]:
            patcher = patch.object(preview, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def freeze(self):
        files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.directory.glob('*.json') if p.name != 'baseline_freeze.json'}
        (self.directory / 'baseline_freeze.json').write_text(json.dumps({'files': files}), encoding='utf-8')

    def test_saved_report_identity_is_local_and_original_unchanged(self):
        before = (self.directory / 'rule_report.json').read_bytes()
        row = preview.load_sample('sample_003')
        self.assertEqual(len(row['generation_id']), 32)
        self.assertEqual(row['response']['inspection']['generation_id'], row['response']['inspection']['report']['generation_id'])
        self.assertFalse(row['response']['enabled'])
        self.assertFalse(row['response']['inspection']['can_retry'])
        self.assertEqual(before, (self.directory / 'rule_report.json').read_bytes())

    def test_changed_result_rejected(self):
        (self.directory / 'rule_report.json').write_text('{}')
        with self.assertRaises(ValueError): preview.load_sample('sample_003')

    def test_asset_read_does_not_change_files(self):
        before = {str(p): p.read_bytes() for p in Path(self.tmp.name).rglob('*') if p.is_file()}
        self.assertEqual(preview.read_image('sample_003', 'image_1'), b'original-jpeg-fixture')
        after = {str(p): p.read_bytes() for p in Path(self.tmp.name).rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_changed_image_rejected(self):
        (self.images / 'photo.jpg').write_bytes(b'changed')
        with self.assertRaises(ValueError): preview.read_image('sample_003', 'image_1')

    def test_manifest_cannot_expose_outside_directory(self):
        outside = Path(self.tmp.name) / 'private.jpg'
        outside.write_bytes(b'secret')
        path = self.directory / 'input_manifest.json'
        manifest = json.loads(path.read_text())
        manifest['assets'][0]['path'] = str(outside)
        path.write_text(json.dumps(manifest))
        self.freeze()
        with self.assertRaises(ValueError): preview.read_image('sample_003', 'image_1')

    def test_unknown_routes_and_retry_rejected(self):
        for route in ('/.env', '/preview/image/sample_003/../../.env', '/preview/sample/../',
                      '/api/generations/' + preview.generation_id('sample_003') + '/inspection/retry'):
            with self.subTest(route=route), self.assertRaises((ValueError, KeyError)):
                preview.saved_route(route)

    def test_catalog_omits_local_paths_and_report_routes_are_readonly(self):
        data, mime = preview.saved_route('/preview/catalog')
        self.assertNotIn(str(self.tmp.name), data.decode())
        self.assertIn('application/json', mime)
        gid = preview.generation_id('sample_003')
        data, _ = preview.saved_route('/api/generations/' + gid + '/inspection')
        self.assertEqual(json.loads(data)['inspection']['inspection_status'], 'COMPLETED')

    def test_sample_metadata_excludes_internal_response(self):
        data, _ = preview.saved_route('/preview/sample/sample_003')
        self.assertNotIn('response', json.loads(data))

    def test_new_rules_use_frozen_request_sources_and_keep_all_artifacts_unchanged(self):
        from tests.test_inspection_rules import complete_payload
        result_path = self.directory / 'vision_result.json'
        result = json.loads(result_path.read_text())
        result['observations_payload'] = complete_payload()
        result_path.write_text(json.dumps(result), encoding='utf-8')
        (self.directory / 'request_manifest.json').write_text(json.dumps({'source_ids': [
            'original_front','original_back','image_1','image_2','image_3','image_4']}))
        self.freeze()
        before = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        row = preview.load_sample('sample_003')
        self.assertEqual(row['counts']['PASS'], 63)
        self.assertEqual(row['counts']['NOT_CHECKED'], 5)
        self.assertEqual(row['counts']['NOT_APPLICABLE'], 1)
        self.assertEqual(row['counts']['REVIEW'], 0)
        self.assertEqual(row['interpretation'], '按新规则整理，未重新调用模型')
        self.assertFalse(row['response']['inspection']['report']['reinterpretation']['model_called'])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.directory.iterdir()})

    def test_tampered_request_availability_is_rejected(self):
        (self.directory / 'request_manifest.json').write_text('{"source_ids": []}')
        with self.assertRaisesRegex(ValueError, 'FROZEN_RESULT_CHANGED'):
            preview.load_sample('sample_003')

    def test_legacy_sample_has_no_missing_gaze_reviews(self):
        from tests.test_inspection_rules import complete_payload
        result_path = self.directory / 'vision_result.json'
        result = json.loads(result_path.read_text())
        payload = complete_payload()
        payload['observations'] = [r for r in payload['observations'] if r['rule_id'] != 'image.gaze']
        result['observations_payload'] = payload
        result_path.write_text(json.dumps(result), encoding='utf-8')
        (self.directory / 'request_manifest.json').write_text(json.dumps({'source_ids': [
            'original_front','original_back','image_1','image_2','image_3','image_4']}))
        self.freeze()
        before = result_path.read_bytes()
        report = preview.load_sample('sample_003')['response']['inspection']['report']
        self.assertEqual(report['detected_issues'], [])
        self.assertFalse(any(c['rule_id'] == 'image.gaze' for image in report['image_results'] for c in image['checks']))
        self.assertEqual(report['overall_status'], 'PASS')
        self.assertEqual(result_path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
