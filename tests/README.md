# Automated tests

Run from the repository root with Python 3:

```bash
python3 -m unittest discover -s tests -v
```

No pytest installation, FFmpeg binary, camera, network access or real credentials
are required. The tests use the standard-library unittest runner and mocks.
Each test supplies an isolated fictitious RTSP_URL, or explicitly removes it.

Eleven test methods cover network success/refusal/timeout, decoded video frames,
FFmpeg failure, absent/zero/malformed frame counts, subprocess timeout, missing
FFmpeg, missing URL, explicit startup failure, and transition-only logging.
The success test also checks video selection, timeout and suppression of stderr.

These tests validate application logic, not real FFmpeg or camera behavior.
See [deployment and hardware validation](../docs/camera-monitor-systemd.md).
The original six pytest-style tests were replaced after the 7 November audit
found two failures and a false-positive timeout test when RTSP_URL was absent.
Never use real secrets or wildlife coordinates in fixtures.

## Ingestion V1 test inventory — 20 December 2026 (feature/ingestion-v1)

| Test module | Test methods |
| --- | ---: |
| test_camera_monitor.py | 11 |
| test_log_parser.py | 16 |
| test_sqlite_store.py | 24 |
| test_log_reader.py | 6 |
| test_log_reader_integration.py | 13 |
| test_log_source_integration.py | 7 |
| test_log_scanner.py | 8 |
| test_log_runner.py | 9 |
| test_ingestion_cli.py | 7 |
| test_ingestion_crash_recovery.py | 1 |
| **Total** | **102** |

Tests use synthetic or temporary inputs; no real camera data or credentials required. Linux-only subprocess SIGKILL and running-CLI rotation tests use private temporary directories and are skipped on unsupported platforms. Coverage includes complete/partial lines, byte offsets, UTF-8 and size bounds, idempotent and persistent replay, truncation and anchor mismatch, source identity and late writes, error isolation, idle SQL updates, periodic execution, CLI parameters, and transactional crash rollback. Operator reported 102 passing tests on Noctua; no independent rerun by reviewer. Manual real-log bench measurements are separate: [ingestion V1 evidence](../docs/ingestion-v1.md). No physical power-cut, field endurance or full transfer/media qualification implied.
