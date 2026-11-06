"""Independent, task-local pose selection for Baixiaot image 4."""
import json
import random
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BrandImage4Pose:
    pose_id: str
    pose_name: str
    pose_prompt: str


class BrandImage4PoseSelector:
    def __init__(self, *, rng=None, path=None):
        self.rng = rng if rng is not None else random.Random()
        self.path = Path(path) if path is not None else Path(__file__).resolve().parents[2] / 'data' / 'baixiaot_image4_poses.json'

    def get_all(self):
        try:
            rows = json.loads(self.path.read_text(encoding='utf-8-sig'))
            poses = tuple(BrandImage4Pose(**row) for row in rows)
            if len(poses) != 5 or {p.pose_id for p in poses} != {f'P{i}' for i in range(401, 406)}:
                raise ValueError()
            if any(not isinstance(v, str) or not v.strip() or '{{' in v or '}}' in v
                   for p in poses for v in (p.pose_id, p.pose_name, p.pose_prompt)):
                raise ValueError()
            return poses
        except (OSError, ValueError, TypeError):
            raise ValueError('Invalid or unavailable Baixiaot image4 pose library') from None

    def select_random(self):
        return self.rng.choice(self.get_all())
