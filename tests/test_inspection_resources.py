import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend.inspection.resources import (
    AssetError, StaleInspection, InspectionResourceLoader, TosInspectionReader,
    validate_image, strict_json,
)
from tests.inspection_fixtures import GID, UID, ResourceFixture, png


class InspectionResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = ResourceFixture(self.temp.name)
        self.loader = self.fixture.loader()

    def load(self):
        return self.loader.load(UID, GID)

    def test_local_final_images_original_hash_and_immutable_snapshots(self):
        before = copy.deepcopy(self.fixture.record)
        bundle = self.load()
        self.assertEqual([i.source_id for i in bundle.images], ['original_front', 'image_1', 'image_2', 'image_3', 'image_4'])
        self.assertIn('fashion_analysis', bundle.available_sources)
        self.assertIn('photography_plan', bundle.available_sources)
        self.assertNotIn('garment_lock', bundle.available_sources)
        self.assertNotIn('model_reference', bundle.available_sources)
        self.assertEqual(self.fixture.record, before)
        snap = json.loads(bundle.snapshots_json)
        self.assertEqual(snap['executed_prompts']['4']['prompt'], 'ACTUAL_PROMPT_4')
        self.assertEqual(snap['selection']['footwear']['shoe_id'], 'S001')
        self.assertEqual(snap['selection']['brand_image4_pose']['pose_id'], 'P401')
        self.assertEqual(snap['fashion_analysis'], json.loads(before['context']['fashion_analysis_json']))
        self.assertNotIn('PRIVATE_SENTINEL', bundle.snapshots_json)
        snap['fashion_analysis']['fashion_analysis'] = 'mutated'
        self.assertNotIn('mutated', bundle.snapshots_json)
        self.assertEqual(bundle.images[0].sha256, hashlib.sha256(png()).hexdigest())

    def test_two_originals_and_four_tos_generated_images(self):
        self.fixture.add_original('back')
        bundle = self.fixture.loader('tos').load(UID, GID)
        self.assertEqual(len(bundle.images), 6)
        self.assertEqual(len(self.fixture.tos.reads), 6)
        self.assertIn('original_back', bundle.available_sources)

    def test_saved_model_description_is_used_without_catalog_lookup_or_url_fetch(self):
        context = self.fixture.record['context']
        selection = json.loads(context['selection_json'])
        selection['model'].update(body_type='高挑匀称', hairstyle='短发', hair_color='黑色',
                                  model_profile='本次模特资料', model_prompt='本次模特提示词',
                                  reference_frontimage='https://private.invalid/secret')
        context['selection_json'] = json.dumps(selection)
        before = copy.deepcopy(context)
        bundle = self.load()
        model = json.loads(bundle.snapshots_json)['selection']['model']
        self.assertEqual(model['body_type'], '高挑匀称')
        self.assertEqual(model['model_profile'], '本次模特资料')
        self.assertNotIn('reference_frontimage', model)
        self.assertIn('model_reference', bundle.available_sources)
        self.assertIn('executed_prompts', bundle.available_sources)
        self.assertIn('selection', bundle.available_sources)
        self.assertEqual(context, before)
        self.assertEqual(len(self.fixture.tos.reads), 1)

    def test_model_ids_empty_body_or_profile_only_are_not_body_reference(self):
        context = self.fixture.record['context']
        for body in (None, '', '   '):
            selection = json.loads(context['selection_json'])
            selection['model'].update(body_type=body, model_profile='模特 ID 资料')
            context['selection_json'] = json.dumps(selection)
            self.assertNotIn('model_reference', self.load().available_sources)

    def test_model_description_change_invalidates_inspection_lease(self):
        bundle = self.load()
        context = self.fixture.record['context']
        selection = json.loads(context['selection_json'])
        selection['model']['body_type'] = 'changed'
        context['selection_json'] = json.dumps(selection)
        with self.assertRaises(StaleInspection): self.loader.assert_current(bundle)

    def test_malformed_model_body_is_rejected(self):
        context = self.fixture.record['context']
        selection = json.loads(context['selection_json'])
        selection['model']['body_type'] = True
        context['selection_json'] = json.dumps(selection)
        with self.assertRaises(AssetError): self.load()

    def test_partial_selection_is_sent_without_claiming_complete_constraints(self):
        context = self.fixture.record['context']
        selection = json.loads(context['selection_json'])
        selection.pop('footwear')
        context['selection_json'] = json.dumps(selection)
        bundle = self.load()
        self.assertNotIn('selection', bundle.available_sources)
        self.assertIn('pose', json.loads(bundle.snapshots_json)['selection'])

    def test_historical_record_without_context_retains_four_images(self):
        self.fixture.record['context'] = None
        bundle = self.load()
        self.assertEqual(bundle.available_sources, frozenset(f'image_{i}' for i in range(1, 5)))

    def test_unready_original_is_not_read_or_claimed_as_evidence(self):
        self.fixture.record['context']['front_state'] = 'PENDING'
        bundle = self.load()
        self.assertNotIn('original_front', bundle.available_sources)
        self.assertEqual(self.fixture.tos.reads, [])

    def test_completed_original_get_failure_is_error_not_missing(self):
        self.fixture.tos.objects.clear()
        with self.assertRaisesRegex(AssetError, '^ASSET_UNAVAILABLE$'):
            self.load()

    def test_original_hash_mismatch_rejected_even_if_adapter_lies(self):
        self.fixture.record['context']['front_sha256'] = '0' * 64
        with self.assertRaises(AssetError):
            self.load()

    def test_original_size_mismatch_rejected(self):
        self.fixture.record['context']['front_bytes'] += 1
        with self.assertRaises(AssetError):
            self.load()

    def test_original_mime_and_extension_must_match(self):
        self.fixture.record['context']['front_mime'] = 'image/jpeg'
        with self.assertRaises(AssetError):
            self.load()
        self.assertFalse(self.fixture.tos.reads)

    def test_owner_and_generation_mismatches_rejected(self):
        for row, key, value in [('generation', 'user_id', 8), ('context', 'user_id', True),
                                ('context', 'generation_id', 'b' * 32)]:
            with self.subTest(row=row, key=key):
                saved = self.fixture.record[row][key]
                self.fixture.record[row][key] = value
                with self.assertRaises(AssetError):
                    self.load()
                self.fixture.record[row][key] = saved
        self.assertFalse(self.fixture.tos.reads)

    def test_invalid_identifiers_stop_before_lookup(self):
        lookup = Mock(side_effect=AssertionError())
        loader = InspectionResourceLoader(lookup, generated_backend='tos')
        for uid, gid in [(True, GID), (0, GID), (UID, '../x'), (UID, 'https://private')]:
            with self.assertRaises(AssetError):
                loader.load(uid, gid)
        lookup.assert_not_called()

    def test_user_delete_and_history_delete_stop_before_storage(self):
        for state in ('DELETING', 'DELETE_ERROR'):
            self.fixture.record['context']['status'] = state
            with self.assertRaises(StaleInspection):
                self.load()
        self.fixture.record['context']['status'] = 'COMPLETED'
        self.fixture.record['user_exists'] = False
        with self.assertRaises(StaleInspection):
            self.load()
        self.assertFalse(self.fixture.tos.reads)

    def test_delete_during_read_drops_bundle(self):
        self.fixture.tos.after_read = lambda: self.fixture.record['context'].update(delete_requested_at='now')
        with self.assertRaises(StaleInspection):
            self.load()

    def test_snapshot_change_invalidates_lease(self):
        bundle = self.load()
        self.fixture.record['context']['selection_json'] = '{}'
        with self.assertRaises(StaleInspection):
            self.loader.assert_current(bundle)

    def test_heartbeat_only_change_does_not_invalidate_evidence(self):
        bundle = self.load()
        self.fixture.record['context']['heartbeat_at'] = 'later'
        self.loader.assert_current(bundle)

    def test_url_traversal_wrong_index_and_other_owner_keys_rejected(self):
        for key in ['https://example.com/a.png', '../image_1.png',
                    f'generated_images/8/{GID}/image_1.png', f'generated_images/{UID}/{GID}/image_2.png']:
            with self.subTest(key=key):
                self.fixture.record['generation']['image_1_key'] = key
                with self.assertRaises(AssetError):
                    self.load()

    def test_original_other_owner_key_is_not_requested(self):
        self.fixture.record['context']['front_object_key'] = f'original_images/8/{GID}/front.png'
        with self.assertRaises(AssetError):
            self.load()
        self.assertFalse(self.fixture.tos.reads)

    def test_symlink_detected_before_read(self):
        with patch.object(Path, 'is_symlink', return_value=True):
            with self.assertRaises(AssetError):
                self.load()

    def test_file_replaced_between_stat_and_open_is_rejected(self):
        import os
        original = os.open
        def replaced(path, flags, *args, **kwargs):
            replacement = Path(path).with_suffix('.replacement')
            replacement.write_bytes(png('green'))
            replacement.replace(path)
            return original(path, flags, *args, **kwargs)
        with patch('backend.inspection.resources.os.open', side_effect=replaced):
            with self.assertRaises(AssetError):
                self.load()

    def test_changing_file_size_during_read_is_rejected(self):
        import os
        original = os.fstat
        calls = 0
        def changed(fd):
            nonlocal calls
            calls += 1
            value = original(fd)
            if calls == 2:
                return SimpleNamespace(st_dev=value.st_dev, st_ino=value.st_ino, st_size=value.st_size + 1,
                    st_mtime_ns=value.st_mtime_ns, st_ctime_ns=value.st_ctime_ns)
            return value
        with patch('backend.inspection.resources.os.fstat', side_effect=changed):
            with self.assertRaises(AssetError):
                self.load()

    def test_animated_png_is_rejected(self):
        from PIL import Image
        output = io.BytesIO()
        Image.new('RGB', (4, 4), 'red').save(output, format='PNG', save_all=True,
                                           append_images=[Image.new('RGB', (4, 4), 'blue')])
        with self.assertRaises(AssetError):
            validate_image('image_1', output.getvalue(), 'png')

    def test_hardlinked_file_is_rejected(self):
        target = self.fixture.root / str(UID) / f'{GID}_1.png'
        alias = target.with_suffix('.alias')
        alias.hardlink_to(target)
        with self.assertRaises(AssetError):
            self.load()

    def test_absent_root_is_not_created(self):
        self.loader.root = Path(self.temp.name) / 'absent'
        with self.assertRaises(AssetError):
            self.load()
        self.assertFalse(self.loader.root.exists())

    def test_corrupt_and_mislabeled_images_fail(self):
        for data, ext in [(b'corrupt', 'png'), (png(), 'jpg'), (png(), 'gif')]:
            with self.assertRaises(AssetError):
                validate_image('image_1', data, ext)

    def test_image_byte_and_pixel_limits(self):
        with patch('backend.inspection.resources.MAX_IMAGE_BYTES', 1):
            with self.assertRaises(AssetError):
                validate_image('image_1', png(), 'png')
        with patch('backend.inspection.resources.MAX_PIXELS', 1):
            with self.assertRaises(AssetError):
                validate_image('image_1', png(), 'png')

    def test_missing_generated_image_never_falls_back_to_tos(self):
        (self.fixture.root / str(UID) / f'{GID}_1.png').unlink()
        with self.assertRaises(AssetError):
            self.load()
        self.assertEqual(len(self.fixture.tos.reads), 1)  # Original only.

    def test_malformed_snapshot_is_not_replaced_with_new_analysis(self):
        for field, raw in [('fashion_analysis_json', '{}'), ('qwen_plan_json', '{}'),
                           ('executed_prompts_json', '{}'), ('selection_json', '{"pose": []}')]:
            saved = self.fixture.record['context'][field]
            self.fixture.record['context'][field] = raw
            with self.subTest(field=field), self.assertRaises(AssetError):
                self.load()
            self.fixture.record['context'][field] = saved
        self.assertFalse(self.fixture.tos.reads)

    def test_unknown_snapshot_version_and_oversized_snapshot_are_rejected(self):
        self.fixture.record['context']['snapshot_schema_version'] = 2
        with self.assertRaises(AssetError):
            self.load()
        self.fixture.record['context']['snapshot_schema_version'] = 1
        with patch('backend.inspection.resources.MAX_SNAPSHOT_BYTES', 1), self.assertRaises(AssetError):
            self.load()

    def test_duplicate_keys_and_nonfinite_json_rejected(self):
        for raw in ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}']:
            with self.assertRaises(ValueError):
                strict_json(raw)

    def test_load_does_not_write_images_or_new_files(self):
        def inventory():
            return {str(p): p.read_bytes() for p in Path(self.temp.name).rglob('*') if p.is_file()}
        before = inventory()
        self.load()
        self.assertEqual(before, inventory())


class TosInspectionAdapterTests(unittest.TestCase):
    def make_storage(self, content):
        stream = io.BytesIO(content)
        storage = Mock()
        storage.config = SimpleNamespace(bucket='synthetic-bucket')
        storage.client.get_object.return_value = stream
        return storage, stream, TosInspectionReader(lambda: storage)

    def test_generated_get_closes_stream_and_client_without_writes(self):
        storage, stream, reader = self.make_storage(png())
        self.assertEqual(reader.read('authorized-key'), png())
        self.assertTrue(stream.closed)
        storage.close.assert_called_once()
        storage.client.put_object.assert_not_called()
        storage.client.delete_object.assert_not_called()

    def test_original_reuses_verified_get(self):
        storage, stream, reader = self.make_storage(b'')
        storage.read_verified.return_value = png()
        self.assertEqual(reader.read('key', size=10, sha256='digest'), png())
        storage.read_verified.assert_called_once_with('key', 10, 'digest')
        storage.client.get_object.assert_not_called()
        storage.close.assert_called_once()
        stream.close()

    def test_oversized_stream_closes_and_errors(self):
        storage, stream, reader = self.make_storage(png())
        with patch('backend.inspection.resources.MAX_IMAGE_BYTES', 1), self.assertRaises(AssetError):
            reader.read('key')
        self.assertTrue(stream.closed)
        storage.close.assert_called_once()

    def test_tos_error_is_sanitized_and_client_closed(self):
        storage, stream, reader = self.make_storage(b'')
        storage.client.get_object.side_effect = RuntimeError('SECRET_ENDPOINT')
        with self.assertRaisesRegex(AssetError, '^ASSET_UNAVAILABLE$'):
            reader.read('key')
        storage.close.assert_called_once()
        stream.close()

    def test_tos_deadline_closes_stream(self):
        storage, stream, reader = self.make_storage(png())
        with patch('backend.inspection.resources.time.monotonic', side_effect=[0, 31]), self.assertRaises(AssetError):
            reader.read('key')
        self.assertTrue(stream.closed)
        storage.close.assert_called_once()


class InspectionImportTests(unittest.TestCase):
    def test_imports_never_start_business_open_database_or_touch_tos(self):
        code = '''import sys, sqlite3, socket, pathlib
def reject(*a, **k): raise AssertionError('Unexpected side effect')
sqlite3.connect = reject
socket.create_connection = reject
socket.getaddrinfo = reject
pathlib.Path.mkdir = reject
import backend.inspection.resources
import backend.inspection.vision
import backend.inspection.tool
for name in ('backend.main', 'backend.database', 'backend.context_worker', 'tos',
             'backend.ai.providers.direct_generation', 'backend.image_storage'):
    assert name not in sys.modules, name
'''
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
