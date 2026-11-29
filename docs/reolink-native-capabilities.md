# Reolink Native Capabilities Assessment — 2026-11-28

## Objective
Prefer native camera capabilities over custom Raspberry Pi processing when they meet the wildlife observation requirements. Umbra (RLC-811A) remains the acquisition device; Noctua remains the station controller. This is an assessment plan, not a validated architecture.

## Bench observations
The operator observed a motion indicator during a pen test; it disappeared after approximately 3–4 seconds of immobility. This is not evidence of animal recognition or reliable presence tracking. A software video buffer was explored; its implementation and repository status have not been audited. Automatic event-triggered recording was not yet validated on 28 November. Initial native recording and FTPS delivery passed on 29 November; event timing and detection performance remain open.

## Update — 2026-11-29
Initial native MP4 delivery, explicit FTPS authentication and encrypted passive transfer, 4K decode and audible playback passed. See [bench validation](umbra-ftps-validation-2026-11-29.md). The broader checklist remains open where endurance, recovery or timing are not established.

## Assessment checklist
- [ ] Identify hardware revision and firmware; inventory HTTP(S), CGI API and ONVIF support.
- [ ] Use read-only GetDevInfo, GetAbility, GetMdState and GetAiState where supported; inspect event subscriptions and polling behavior.
- [ ] Inspect native motion and animal detection, sensitivity, zones, object size and delay settings.
- [ ] Measure native pre-recording and available post-recording durations, including FTP Postpone if supported.
- [ ] Test repeated detections, stationary subjects, retrigger behavior, gaps and clip boundaries. Target configurable multi-minute recording with no intentional retrigger dead time.
- [ ] Test local FTP delivery to Noctua, including authentication, file completion, duplicates, outages and recovery. Keep FTP isolated on the local network; do not expose it to the Internet.
- [ ] Assess microSD recording and retrieval as an optional fallback.
- [ ] Validate native file resolution, audio, duration, timestamps, full decoding and visual continuity; compare with existing RTSP captures.
- [ ] Verify offline operation, time synchronization, remote configuration, IR controls and health information.
- [ ] Evaluate animal detection using representative wildlife footage or controlled field observations; do not assume pet detection generalizes to wildlife.
- [ ] Measure resource and power impact before selecting the final recording architecture.

## Decision gate
If native recording and transfer satisfy requirements, delegate event detection, buffering, recording and encoding to Umbra. Noctua handles file ingestion, metadata, storage, monitoring, secure remote access and live RTSP. If native functions fail acceptance tests, retain the existing RTSP/FFmpeg path and implement only missing capabilities. AI-based presence tracking is deferred, not abandoned.

Preserve existing code, measurements and unresolved timestamp caveats. No sensitive locations or credentials may be committed.

## References for investigation
- https://support.reolink.com/c/rlc-811a/
- https://support.reolink.com/articles/900000621363-Introduction-to-FTP-Postpone/
- https://github.com/starkillerOG/reolink_aio

Feature availability and exact settings must be verified on the installed firmware. The original 28 November assessment was a plan; the linked 29 November record documents subsequent hardware tests.
