"""Read-only inspection inputs. No DB connection, business startup or writes.

lookup(user_id, generation_id) is a trusted backend authorization boundary. It
must atomically join the live user, successful generation and optional context,
returning {user_exists: True, generation: dict, context: dict | None}. Never
expose this callback or caller-selected records to the model/client. Binding it
to the application's transaction/deletion lifecycle belongs to stage 4.
"""

from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import time
import warnings

from PIL import Image

from ..ai.schemas import FashionAnalysis

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 32_000_000
MAX_SNAPSHOT_BYTES = 256 * 1024
MIMES = {'jpg': 'image/jpeg', 'png': 'image/png', 'webp': 'image/webp'}
FORMATS = {'jpg': 'JPEG', 'png': 'PNG', 'webp': 'WEBP'}
PLAN_FIELDS = ('shoot_theme', 'background_prompt', *(f'image_{i}_prompt' for i in range(1, 5)))


class AssetError(RuntimeError):
    """Never include file paths, object keys or user records in errors."""


class StaleInspection(AssetError):
    pass


def _check(value):
    if not value:
        raise AssetError('ASSET_UNAVAILABLE')


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('DUPLICATE_JSON_KEY')
            result[key] = value
        return result

    def constant(_):
        raise ValueError('INVALID_JSON_CONSTANT')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


@dataclass(frozen=True)
class ImageAsset:
    source_id: str
    mime: str
    data: bytes
    sha256: str


@dataclass(frozen=True)
class InspectionBundle:
    user_id: int
    generation_id: str
    lease: str
    images: tuple
    snapshots_json: str
    available_sources: frozenset


def validate_image(source, data, extension):
    _check(extension in MIMES and type(data) is bytes and 0 < len(data) <= MAX_IMAGE_BYTES)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                _check(img.format == FORMATS[extension] and img.width * img.height <= MAX_PIXELS)
                _check(getattr(img, 'n_frames', 1) == 1)
                img.verify()
            # verify() alone does not decode truncated JPEG pixel data.
            with Image.open(io.BytesIO(data)) as img:
                img.load()
    except Exception:
        raise AssetError('ASSET_UNAVAILABLE') from None
    return ImageAsset(source, MIMES[extension], data, hashlib.sha256(data).hexdigest())


def _local_read(root, user_id, generation_id, index, extension):
    root = Path(root)
    _check(root.is_absolute() and root.is_dir() and not root.is_symlink())
    root = root.resolve(strict=True)
    path = root / str(user_id) / f'{generation_id}_{index}.{extension}'
    _check(not path.parent.is_symlink() and not path.is_symlink())
    resolved = path.resolve(strict=True)
    _check(resolved.is_relative_to(root) and resolved == path)
    before = path.stat()
    _check(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= MAX_IMAGE_BYTES)
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        opened = os.fstat(stream.fileno())
        _check((before.st_dev, before.st_ino) == (opened.st_dev, opened.st_ino))
        data = stream.read(MAX_IMAGE_BYTES + 1)
        after = os.fstat(stream.fileno())
    current = path.stat()
    # Windows stat() and fstat() can expose different ctime semantics. Compare
    # ctime within each API, while checking identity/size/mtime across both.
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    _check(identity(before) == identity(opened) == identity(after) == identity(current) and
           before.st_ctime_ns == current.st_ctime_ns and opened.st_ctime_ns == after.st_ctime_ns and
           len(data) == before.st_size)
    return data


class TosInspectionReader:
    """GET-only adapter. Reuses the original GET/hash implementation; no PUT/DELETE.

    A fresh, explicitly configured storage factory is required per read. The
    factory is injected; importing this module never reads credentials or TOS.
    """
    def __init__(self, storage_factory):
        self.storage_factory = storage_factory

    def read(self, key, *, size=None, sha256=None):
        storage = self.storage_factory()
        output = None
        try:
            if size is not None:
                return storage.read_verified(key, size, sha256)
            output = storage.client.get_object(storage.config.bucket, key)
            parts, count, started = [], 0, time.monotonic()
            while True:
                chunk = output.read(64 * 1024)
                _check(time.monotonic() - started <= 30)
                if not chunk:
                    break
                count += len(chunk)
                _check(count <= MAX_IMAGE_BYTES)
                parts.append(chunk)
            return b''.join(parts)
        except Exception:
            raise AssetError('ASSET_UNAVAILABLE') from None
        finally:
            closer = getattr(output, 'close', None) or getattr(
                getattr(getattr(output, 'content', None), 'resp', None), 'close', None)
            try:
                try:
                    if closer:
                        closer()
                finally:
                    storage.close()
            except Exception:
                raise AssetError('ASSET_UNAVAILABLE') from None


def _snapshots(context):
    result = {}
    for name in ('fashion_analysis', 'qwen_plan', 'executed_prompts', 'selection'):
        raw = context.get(name + '_json')
        if raw is None:
            continue
        _check(type(raw) is str and len(raw.encode('utf-8')) <= MAX_SNAPSHOT_BYTES)
        value = strict_json(raw)
        _check(type(value) is dict)
        if name == 'fashion_analysis':
            value = FashionAnalysis.from_dict(value).to_dict()
        elif name == 'qwen_plan':
            _check(set(value) == set(PLAN_FIELDS) and all(type(v) is str and v.strip() for v in value.values()))
        elif name == 'executed_prompts':
            _check(set(value) == {'1', '2', '3', '4'})
            for prompt in value.values():
                _check(type(prompt) is dict and set(prompt) == {'prompt', 'source'} and
                       all(type(v) is str and v.strip() for v in prompt.values()))
        else:
            # Project only the persisted choice fields. No current/random model
            # lookup: changing a catalog must not rewrite historical evidence.
            selected = {}
            for field, keys in {
                'model': ('model_id', 'model_name', 'visual_age', 'temperament', 'hairstyle',
                          'hair_color', 'body_type', 'fit_tags', 'suitable_products', 'model_prompt', 'model_profile'),
                'pose': ('pose_id', 'pose_name', 'pose_prompt'),
                'footwear': ('shoe_id', 'shoe_name', 'shoe_type', 'shoe_color', 'shoe_prompt', 'shoe_lock'),
                'brand_image4_pose': ('pose_id', 'pose_name', 'pose_prompt'),
            }.items():
                item = value.get(field)
                _check(item is None or type(item) is dict)
                if item is not None:
                    selected[field] = {k: item[k] for k in keys if k in item}
                    _check(all(v is None or type(v) in (str, bool) for v in selected[field].values()))
                    if field == 'model':
                        _check(all(v is None or type(v) is str for v in selected[field].values()))
            mode = value.get('brand_mode')
            _check(mode is None or mode in ('normal', 'baixiaot'))
            selected['brand_mode'] = mode
            value = selected
        result[name] = value
    return result


class InspectionResourceLoader:
    def __init__(self, lookup, *, generated_backend, generated_root=None, tos_reader=None):
        _check(generated_backend in ('local', 'tos'))
        self.lookup = lookup
        self.backend = generated_backend
        self.root = generated_root
        self.tos = tos_reader

    def _record(self, user_id, generation_id):
        _check(type(user_id) is int and user_id > 0 and type(generation_id) is str and
               re.fullmatch(r'[0-9a-f]{32}', generation_id))
        raw = self.lookup(user_id, generation_id)
        if not raw or raw.get('user_exists') is not True:
            raise StaleInspection('CANCELLED')
        generation, context = raw.get('generation'), raw.get('context')
        _check(type(generation) is dict)
        for row in (generation, context):
            if row is not None:
                _check(type(row) is dict and type(row.get('user_id')) is int and
                       row['user_id'] == user_id and row.get('generation_id') == generation_id)
        if generation.get('status') != 'success' or (context and (
                context.get('delete_requested_at') or context.get('status') in ('DELETING', 'DELETE_ERROR'))):
            raise StaleInspection('CANCELLED')
        _check(context is None or context.get('status') in ('PENDING', 'UPLOADING', 'COMPLETED', 'PARTIAL', 'ERROR'))
        # Only inspect canonical keys and schema fields, not marketing/user data.
        selected = {'generation': {k: generation.get(k) for k in (
            'generation_id', 'user_id', 'status', 'created_at', *(f'image_{i}_key' for i in range(1, 5)))},
            'context': {k: context.get(k) for k in (
                'stage_id', 'created_at', 'snapshot_schema_version',
                *(name + '_json' for name in ('fashion_analysis', 'qwen_plan', 'executed_prompts', 'selection')),
                *(role + '_' + field for role in ('front', 'back')
                  for field in ('state', 'object_key', 'mime', 'format', 'bytes', 'sha256')))} if context is not None else None}
        lease = hashlib.sha256(json.dumps(selected, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return selected, lease

    def record_lease(self, user_id, generation_id):
        return self._record(user_id, generation_id)[1]

    def assert_current(self, bundle):
        try:
            _, lease = self._record(bundle.user_id, bundle.generation_id)
            if lease != bundle.lease:
                raise StaleInspection('CANCELLED')
        except Exception:
            raise StaleInspection('CANCELLED') from None

    def load(self, user_id, generation_id):
        try:
            selected, lease = self._record(user_id, generation_id)
            context = selected['context'] or {}
            _check(not context or context.get('snapshot_schema_version') == 1)
            snapshots = _snapshots(context)
            images = []
            for role in ('front', 'back'):
                state = context.get(role + '_state')
                _check(state in (None, 'NOT_PROVIDED', 'PENDING', 'UPLOADING', 'COMPLETED', 'ERROR'))
                if state != 'COMPLETED':
                    continue  # Absent/not ready is missing evidence, not a quality failure.
                ext = context.get(role + '_format')
                key = context.get(role + '_object_key')
                size, digest = context.get(role + '_bytes'), context.get(role + '_sha256')
                _check(ext in MIMES and key == f'original_images/{user_id}/{generation_id}/{role}.{ext}')
                _check(type(size) is int and 0 < size <= MAX_IMAGE_BYTES and type(digest) is str and
                       re.fullmatch('[0-9a-f]{64}', digest) and context.get(role + '_mime') == MIMES[ext])
                _check(self.tos is not None)
                data = self.tos.read(key, size=size, sha256=digest)
                asset = validate_image('original_' + role, data, ext)
                _check(len(data) == size and asset.sha256 == digest)
                images.append(asset)
            for index in range(1, 5):
                key = selected['generation'].get(f'image_{index}_key')
                _check(type(key) is str)
                match = re.fullmatch(rf'generated_images/{user_id}/{generation_id}/image_{index}\.(jpg|png|webp)', key)
                _check(match is not None)
                ext = match[1]
                if self.backend == 'local':
                    data = _local_read(self.root, user_id, generation_id, index, ext)
                else:
                    _check(self.tos is not None)
                    data = self.tos.read(key)
                images.append(validate_image(f'image_{index}', data, ext))
            available = {image.source_id for image in images}
            if 'fashion_analysis' in snapshots:
                available.add('fashion_analysis')
            if 'qwen_plan' in snapshots:
                available.add('photography_plan')
            if 'executed_prompts' in snapshots:
                available.add('executed_prompts')
            selection = snapshots.get('selection', {})
            if all(isinstance(value, str) and value.strip() for value in (
                    (selection.get('pose') or {}).get('pose_prompt'),
                    (selection.get('footwear') or {}).get('shoe_prompt'))):
                available.add('selection')
            body_type = (selection.get('model') or {}).get('body_type')
            if isinstance(body_type, str) and body_type.strip():
                available.add('model_reference')
            # Text body reference only; IDs/URLs never stand in for a portrait.
            bundle = InspectionBundle(user_id, generation_id, lease, tuple(images),
                json.dumps(snapshots, ensure_ascii=False), frozenset(available))
            self.assert_current(bundle)
            return bundle
        except (AssetError, StaleInspection):
            raise
        except Exception:
            raise AssetError('ASSET_UNAVAILABLE') from None
