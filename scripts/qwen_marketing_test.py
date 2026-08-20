import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.ai.providers.qwen_marketing import (  # noqa: E402
    MarketingCopyParseError,
    QwenMarketingError,
    QwenMarketingProvider,
)
from backend.ai.schemas import FashionAnalysis, FashionAnalysisSchemaError, MarketingCopySchemaError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Qwen marketing copy generation without production generation.")
    parser.add_argument("fashion_analysis_json", help="Path to a FashionAnalysis JSON file.")
    parser.add_argument("--model", help="Override QWEN_MARKETING_MODEL for this run.")
    args = parser.parse_args()

    load_dotenv(ROOT_DIR / ".env")

    try:
        fashion_analysis = _read_fashion_analysis(Path(args.fashion_analysis_json))
    except (OSError, ValueError, FashionAnalysisSchemaError) as exc:
        print(
            json.dumps(
                {
                    "success": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    started_at = time.perf_counter()
    provider = QwenMarketingProvider(model=args.model)
    try:
        marketing_copy = asyncio.run(provider.generate_copy(fashion_analysis))
    except (QwenMarketingError, MarketingCopyParseError, MarketingCopySchemaError) as exc:
        elapsed_seconds = time.perf_counter() - started_at
        diagnostics = provider.last_diagnostics.to_dict() if provider.last_diagnostics else None
        print(
            json.dumps(
                {
                    "success": False,
                    "elapsed_seconds": elapsed_seconds,
                    "http_status": getattr(exc, "http_status", None),
                    "json_parse_success": diagnostics["json_parse_success"] if diagnostics else False,
                    "schema_valid": diagnostics["schema_valid"] if diagnostics else False,
                    "usage": diagnostics["usage"] if diagnostics else None,
                    "error_type": getattr(exc, "error_type", type(exc).__name__),
                    "error": str(exc),
                    "diagnostics": diagnostics,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    except Exception as exc:
        elapsed_seconds = time.perf_counter() - started_at
        diagnostics = provider.last_diagnostics.to_dict() if provider.last_diagnostics else None
        print(
            json.dumps(
                {
                    "success": False,
                    "elapsed_seconds": elapsed_seconds,
                    "http_status": None,
                    "json_parse_success": diagnostics["json_parse_success"] if diagnostics else False,
                    "schema_valid": diagnostics["schema_valid"] if diagnostics else False,
                    "usage": diagnostics["usage"] if diagnostics else None,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "diagnostics": diagnostics,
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
                "marketing_copy": marketing_copy.to_dict(),
                "diagnostics": diagnostics,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _read_fashion_analysis(path: Path) -> FashionAnalysis:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return FashionAnalysis.from_dict(payload)


if __name__ == "__main__":
    raise SystemExit(main())
