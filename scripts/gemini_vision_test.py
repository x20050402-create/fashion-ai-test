import argparse
import asyncio
import json
import mimetypes
import sys
import time
from pathlib import Path

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.ai.providers.gemini_vision import (  # noqa: E402
    GeminiVisionError,
    GeminiVisionProvider,
)
from backend.ai.schemas import FASHION_ANALYSIS_FIELDS, GenerationImageInput  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Gemini Vision fashion analysis without production generation.")
    parser.add_argument("--front-image", required=True, help="Path to the required front garment image.")
    parser.add_argument("--back-image", help="Optional path to the back garment image.")
    parser.add_argument("--model", help="Override GEMINI_VISION_MODEL for this run.")
    args = parser.parse_args()

    front_image = _read_generation_image_input(Path(args.front_image))
    back_image = _read_generation_image_input(Path(args.back_image)) if args.back_image else None

    started_at = time.perf_counter()
    provider = GeminiVisionProvider(model=args.model)
    try:
        analysis = asyncio.run(provider.analyze_product(front_image, back_image))
    except GeminiVisionError as exc:
        elapsed_seconds = time.perf_counter() - started_at
        print(
            json.dumps(
                {
                    "success": False,
                    "elapsed_seconds": elapsed_seconds,
                    "http_status": exc.http_status,
                    "json_parse_success": False,
                    "fields_present": _empty_fields_present(),
                    "raw_error_type": exc.error_type,
                    "error": "Gemini analysis failed; inspect safe_failure_diagnostics.",
                    "safe_failure_diagnostics": getattr(exc, "safe_diagnostics", None),
                    "diagnostics": provider.last_diagnostics.to_dict() if provider.last_diagnostics else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    except Exception as exc:
        elapsed_seconds = time.perf_counter() - started_at
        print(
            json.dumps(
                {
                    "success": False,
                    "elapsed_seconds": elapsed_seconds,
                    "http_status": None,
                    "json_parse_success": False,
                    "fields_present": _empty_fields_present(),
                    "raw_error_type": type(exc).__name__,
                    "error": "Gemini analysis failed; raw exception text omitted.",
                    "safe_failure_diagnostics": getattr(exc, "safe_diagnostics", None),
                    "diagnostics": provider.last_diagnostics.to_dict() if provider.last_diagnostics else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    diagnostics = provider.last_diagnostics.to_dict() if provider.last_diagnostics else {}
    print(
        json.dumps(
            {
                "success": True,
                "analysis": analysis.to_dict(),
                "diagnostics": diagnostics,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _read_generation_image_input(path: Path) -> GenerationImageInput:
    content_type = mimetypes.guess_type(path.name)[0] or _detect_content_type(path)
    return GenerationImageInput(
        filename=path.name,
        content_type=content_type,
        data=path.read_bytes(),
    )


def _detect_content_type(path: Path) -> str:
    with Image.open(path) as image:
        format_name = (image.format or "").lower()
    return {"jpeg": "image/jpeg", "jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(format_name, "")


def _empty_fields_present() -> dict[str, bool]:
    return {field_name: False for field_name in FASHION_ANALYSIS_FIELDS}


if __name__ == "__main__":
    raise SystemExit(main())
