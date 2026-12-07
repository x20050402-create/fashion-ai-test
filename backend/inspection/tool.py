"""Inspection orchestration. Persistence is an injected backend capability."""

import asyncio
import time

from .contracts import InspectionContractError, execution_record, identifier
from .evaluator import evaluate
from .resources import AssetError, StaleInspection
from .vision import empty_metrics


class InspectionTool:
    def __init__(self, resource_loader, provider, before_inspection=None):
        self.loader = resource_loader
        self.provider = provider
        self.before_inspection = before_inspection

    async def run(self, inspection_id, user_id, generation_id):
        identifier(inspection_id)
        identifier(generation_id)
        started = time.perf_counter()
        metrics = empty_metrics()
        error = self.provider.preflight()
        report, manifest = None, []
        try:
            if not error:
                bundle = await asyncio.to_thread(self.loader.load, user_id, generation_id)
                manifest = [{'source_id': i.source_id, 'sha256': i.sha256, 'bytes': len(i.data)} for i in bundle.images]
                await asyncio.to_thread(self.loader.assert_current, bundle)
                if self.before_inspection:
                    await asyncio.to_thread(self.before_inspection, bundle)
                if not bundle.available_sources & {'original_front', 'original_back'}:
                    # No product reference: deterministic REVIEW without a paid call.
                    payload = {'observations': []}
                else:
                    response = await self.provider.inspect(bundle)
                    metrics, error, payload = response.metrics, response.error_code, response.payload
                await asyncio.to_thread(self.loader.assert_current, bundle)
                if not error:
                    report = evaluate(inspection_id, generation_id, bundle.available_sources, payload)
        except StaleInspection:
            error = 'CANCELLED'
        except AssetError:
            error = 'ASSET_UNAVAILABLE'
        except InspectionContractError:
            error = 'INVALID_RESPONSE'
        except Exception:
            # No raw SDK error, path, prompt or credentials escape into a report.
            error = 'STORAGE_ERROR'
        metrics = {**metrics, 'total_elapsed_seconds': round(time.perf_counter() - started, 6)}
        record = execution_record(inspection_id, generation_id, 'ERROR' if error else 'COMPLETED',
                                  report=None if error else report, error_code=error)
        return {'execution': record, 'metrics': metrics, 'input_manifest': [] if error else manifest}
