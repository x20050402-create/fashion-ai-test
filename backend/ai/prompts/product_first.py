"""File-owned follow-up prompts for the isolated direct backend.

Do not append the Qwen node prompts: image 1 carries their scene/outfit decisions.
"""
import io
import re
from pathlib import Path

from PIL import Image

PROMPT_DIR = Path(__file__).resolve().parents[3] / 'scripts' / 'prompts'
DEFAULT_POSE = '自然站立，轻微转移身体重心，双臂放松，不遮挡商品关键结构。'


class InvalidBackImageError(ValueError):
    pass


def validate_back_image(image):
    if image is None:
        return
    try:
        formats = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP'}
        if image.content_type not in formats or not image.data or len(image.data) > 15 * 1024 * 1024:
            raise ValueError()
        with Image.open(io.BytesIO(image.data)) as decoded:
            width, height = decoded.size
            if (decoded.format != formats[image.content_type] or min(width, height) < 15
                    or width * height > 36_000_000 or not 1 / 16 <= width / height <= 16):
                raise ValueError()
            decoded.verify()
        with Image.open(io.BytesIO(image.data)) as decoded:
            decoded.load()
    except Exception:
        raise InvalidBackImageError('Invalid back_image: provide a valid JPEG, PNG or WEBP product back photo') from None


def validate_prompt(prompt):
    if not isinstance(prompt, str) or not prompt.strip() or re.search(r'{{|}}', prompt):
        raise ValueError('Prompt is empty or contains unresolved template variables')
    return prompt


def build_followup_prompts(back_image=None, pose_prompt=None, *, brand_mode="normal", brand_image4_pose_prompt=None):
    """Return exact decoded TXT text, replacing only the declared pose variable."""
    validate_back_image(back_image)
    files = {
        2: 'image2_three_refs.txt' if back_image is not None else 'image2_product_first.txt',
        3: 'image3_product_first.txt',
        4: 'image4_baixiaot_product_first.txt' if brand_mode == 'baixiaot' else 'image4_product_first.txt',
    }
    pose = pose_prompt.strip() if isinstance(pose_prompt, str) and pose_prompt.strip() else DEFAULT_POSE
    prompts = {}
    for index, filename in files.items():
        try:
            text = (PROMPT_DIR / filename).read_bytes().decode('utf-8-sig')
        except (OSError, UnicodeError):
            raise ValueError(f'Required prompt file unavailable: {filename}') from None
        if index == 4:
            if brand_mode == 'baixiaot':
                validate_prompt(brand_image4_pose_prompt)
                text = text.replace('{{brand_image4_pose_prompt}}', brand_image4_pose_prompt)
            else:
                text = text.replace('{{pose_prompt}}', pose)
        prompts[index] = validate_prompt(text)
    return prompts, files
