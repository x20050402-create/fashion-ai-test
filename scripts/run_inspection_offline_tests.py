"""Local synthetic regression only. No application startup or external network.

Run from the project root: python -B scripts/run_inspection_offline_tests.py
Add --full for the existing data-foundation/generation/diagnostics suites.
"""
import argparse
import faulthandler
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--full', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.chdir(root)
    sys.dont_write_bytecode = True

    def prohibit_external_network(event, values):
        if event == 'socket.connect':
            address = values[1]
            if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
                raise AssertionError('External network forbidden in offline tests')
        if event == 'socket.getaddrinfo' and values[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError('External DNS forbidden in offline tests')

    sys.addaudithook(prohibit_external_network)
    names = ['test_inspection_rules', 'test_inspection_resources', 'test_inspection_vision', 'test_inspection_tool']
    names += ['test_inspection_repository', 'test_inspection_service', 'test_inspection_api', 'test_inspection_frontend']
    names += ['test_inspection_saved_preview', 'test_inspection_generation_bridge']
    if args.full:
        names += ['test_sqlite_readonly_diagnostics', 'test_generation_contexts', 'test_context_repairs',
                  'test_v2_backend_integration', 'test_generation_delete', 'test_direct_generation',
                  'test_image_access', 'test_history_detail', 'test_footwear_selector', 'test_brand_image4_poses']
    faulthandler.dump_traceback_later(180, exit=True)
    try:
        with tempfile.TemporaryDirectory(prefix='inspection_offline_tests_') as tmp:
            with patch.dict(os.environ, {'APP_DATABASE_PATH': str(Path(tmp) / 'isolated.db'),
                    'APP_ENV': 'test', 'DIRECT_PRODUCTION_ENABLED': '0', 'DIRECT_TEST_ALLOW_PAID_API': '0',
                    'INSPECTION_VISION_ENABLED': '0', 'GEMINI_API_KEY': '', 'TOS_ACCESS_KEY': '', 'TOS_SECRET_KEY': ''}):
                suite = unittest.defaultTestLoader.loadTestsFromNames(['tests.' + name for name in names])
                result = unittest.TextTestRunner(verbosity=1).run(suite)
                print(f'OFFLINE_RESULT total={result.testsRun} failures={len(result.failures)} '
                      f'errors={len(result.errors)} skipped={len(result.skipped)}', flush=True)
                return 0 if result.wasSuccessful() else 1
    finally:
        faulthandler.cancel_dump_traceback_later()


if __name__ == '__main__':
    raise SystemExit(main())
