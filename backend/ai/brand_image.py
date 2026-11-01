"""Deterministic image-4 finishing; no network or persistence side effects."""
import io
import math
from pathlib import Path
from PIL import Image, ImageOps

LOGO_PATH = Path(__file__).resolve().parents[2] / 'assets/brand/baixiaot_logo.png'
BACKGROUND = (211, 220, 227)
MAX_PIXELS = 36_000_000

class BrandImageError(ValueError):
    pass


def load_brand_logo():
    try:
        with Image.open(LOGO_PATH) as source:
            if source.format != 'PNG' or source.width * source.height > MAX_PIXELS:
                raise ValueError()
            logo = source.convert('RGBA')
            low, high = logo.getchannel('A').getextrema()
            if low == 255 or high == 0:
                raise ValueError()
            return logo
    except Exception:
        raise BrandImageError('品牌Logo缺失、无效或没有透明背景，已终止品牌图4处理。') from None


def logo_geometry(canvas_size, logo_size):
    width, height = canvas_size
    target_width = max(1, round(width * 0.28))
    target_height = max(1, round(target_width * logo_size[1] / logo_size[0]))
    return (round(width * 0.06), round(height * 0.045)), (target_width, target_height)


def compose_brand_image(image_bytes, content_type):
    logo = load_brand_logo()
    try:
        formats = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP'}
        if content_type not in formats or len(image_bytes) > 50 * 1024 * 1024:
            raise ValueError()
        with Image.open(io.BytesIO(image_bytes)) as source:
            if source.format != formats[content_type] or source.width * source.height > MAX_PIXELS:
                raise ValueError()
            source.verify()
        with Image.open(io.BytesIO(image_bytes)) as source:
            picture = ImageOps.exif_transpose(source).convert('RGBA')
        # Expand the canvas only: never crop, stretch or rescale the garment.
        unit = max(math.ceil(picture.width / 3), math.ceil(picture.height / 4))
        size = (3 * unit, 4 * unit)
        if size[0] * size[1] > MAX_PIXELS:
            raise ValueError()
        canvas = Image.new('RGBA', size, BACKGROUND + (255,))
        canvas.alpha_composite(picture, ((size[0] - picture.width) // 2, (size[1] - picture.height) // 2))
        position, logo_size = logo_geometry(size, logo.size)
        canvas.alpha_composite(logo.resize(logo_size, Image.Resampling.LANCZOS), position)
        output = io.BytesIO()
        canvas.convert('RGB').save(output, format='PNG')
        return output.getvalue(), 'image/png'
    except Exception:
        raise BrandImageError('品牌图4图片校验或Logo合成失败，未保存成功结果。') from None
