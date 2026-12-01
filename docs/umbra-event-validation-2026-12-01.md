# Umbra event recording validation — 2026-12-01

## Bench observations

- vsftpd was active after Noctua startup; new camera MP4 files arrived automatically. Full FFmpeg decode of the 16:47:46 clip returned exit status 0.
- An initial stationary glasses-case test produced a 22.016 s clip that ended while the subject remained visible; removal did not trigger a new clip in that trial.
- After increasing general motion sensitivity, the operator observed motion indication on small movements, disappearance after approximately six seconds of stillness, and renewed detection on removal. Separate arrival and departure clips measured 40.832 s and 38.272 s.
- With FTP Postpone set to one minute, the two relevant final trials measured 97.024 s (17:48:00) and 75.977 s (17:50:29). Both exceeded 60 s. The 26.048 s clip is excluded from this test series.

## Decision

Retain native camera motion-triggered acquisition and one-minute FTP Postpone for the current bench configuration. Defer custom stationary-presence detection. The exact relationship between last motion and clip end is not yet measured; continuous coverage of stationary wildlife is not guaranteed.

## Reproduction

Use `sudo ls -lht /srv/shadefeed/umbra/incoming` to identify received clips. After transfer completion, measure duration with `sudo ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1 "$FILE"`. Check full decode with `sudo ffmpeg -v error -xerror -i "$FILE" -f null -` and inspect the exit status. Preserve original test files outside the incoming directory.

## Remaining work

Qualify real wildlife, repeated triggers, day/night behavior, interrupted transfers and endurance. Next implementation priority: completed-transfer detection, integrity checks, metadata extraction, indexing and preparation for MegaDetector and dashboard integration.
