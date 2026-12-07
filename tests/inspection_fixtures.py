"""Synthetic images and records only; never load application/production data."""
import copy
import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from backend.ai.schemas import FASHION_ANALYSIS_FIELDS
from backend.inspection.resources import InspectionResourceLoader, PLAN_FIELDS

GID = 'a' * 32
UID = 7


def png(color='white'):
    stream = io.BytesIO()
    Image.new('RGB', (16, 20), color).save(stream, format='PNG')
    return stream.getvalue()


class FakeTos:
    def __init__(self):
        self.objects = {}
        self.reads = []
        self.after_read = None

    def read(self, key, **kwargs):
        self.reads.append((key, kwargs))
        data = self.objects[key]
        if self.after_read:
            self.after_read()
        return data


class ResourceFixture:
    def __init__(self, root):
        self.root = Path(root) / 'generated_images'
        (self.root / str(UID)).mkdir(parents=True)
        self.tos = FakeTos()
        gen = {'generation_id': GID, 'user_id': UID, 'status': 'success', 'created_at': 'synthetic',
               'password_hash': 'PRIVATE_SENTINEL', 'marketing_json': 'PRIVATE_SENTINEL'}
        for i in range(1, 5):
            key = f'generated_images/{UID}/{GID}/image_{i}.png'
            gen[f'image_{i}_key'] = key
            data = png(('white', 'black', 'red', 'blue')[i - 1])
            self.tos.objects[key] = data
            (self.root / str(UID) / f'{GID}_{i}.png').write_bytes(data)
        context = {'generation_id': GID, 'user_id': UID, 'status': 'COMPLETED',
                   'stage_id': 'stage-synthetic', 'snapshot_schema_version': 1,
                   'delete_requested_at': None, 'front_state': 'COMPLETED', 'back_state': 'NOT_PROVIDED'}
        self.record = {'user_exists': True, 'generation': gen, 'context': context}
        self.add_original('front')
        analysis = {name: ([] if name == 'style_tags' else 'synthetic ' + name) for name in FASHION_ANALYSIS_FIELDS}
        context['fashion_analysis_json'] = json.dumps(analysis)
        context['qwen_plan_json'] = json.dumps({key: 'planned ' + key for key in PLAN_FIELDS})
        context['executed_prompts_json'] = json.dumps({str(i): {'prompt': f'ACTUAL_PROMPT_{i}', 'source': f'file_{i}'} for i in range(1, 5)})
        context['selection_json'] = json.dumps({'model': {'model_id': 'M001', 'model_name': 'Synthetic Model'},
            'pose': {'pose_id': 'P001', 'pose_name': 'Synthetic Pose', 'pose_prompt': 'actual pose'},
            'brand_mode': 'baixiaot',
            'brand_image4_pose': {'pose_id': 'P401', 'pose_name': 'Synthetic Brand Pose', 'pose_prompt': 'actual image4 pose'},
            'footwear': {'shoe_id': 'S001', 'shoe_name': 'Synthetic Shoe', 'shoe_type': 'sneaker',
                        'shoe_color': 'white', 'shoe_prompt': 'actual shoe', 'shoe_lock': 'same shoe'},
            'password_hash': 'PRIVATE_SENTINEL'})

    def add_original(self, role):
        data = png()
        key = f'original_images/{UID}/{GID}/{role}.png'
        self.tos.objects[key] = data
        self.record['context'].update({role + '_state': 'COMPLETED', role + '_object_key': key,
            role + '_format': 'png', role + '_mime': 'image/png', role + '_bytes': len(data),
            role + '_sha256': hashlib.sha256(data).hexdigest()})

    def lookup(self, uid, gid):
        return copy.deepcopy(self.record)

    def loader(self, backend='local'):
        return InspectionResourceLoader(self.lookup, generated_backend=backend,
                                        generated_root=self.root, tos_reader=self.tos)


def api_response(payload=None, **kwargs):
    if payload is None:
        payload = {'observations': []}
    return {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(payload)}]}}], **kwargs}
