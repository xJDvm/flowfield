# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2026-11-30

### Added

- Deterministic simulation core with a PCG32 generator, integer transition weights and id-ordered agent updates.
- Grid model with empty, wall and exit cells, and a static floor field computed with chamfer distances.
- Parallel agent update with seeded conflict resolution and friction parameter μ.
- Binary frame protocol (28-byte header followed by agent positions) and validated JSON control messages.
- Bounded outbound queue per session that replaces stale frames and counts dropped frames; control messages are never dropped.
- WebSocket server with one simulation per session, edit queuing applied at tick boundaries, session and rate limits, and origin allow-list.
- Canvas web client with frame decoding, wall, erase, exit and spawn tools, playback controls, field heatmap and live stats.
- Property-based and WebSocket integration tests for determinism, conservation, exclusion, locality, field correctness and edit timing.
- End-to-end Playwright tests for editing and playback.
- Tick throughput benchmark command.

### Known limitations

- No authentication; the server is intended for loopback use only.
- Reset has no rate limit of its own and is subject only to the general message rate limit.
- Invalid `speed` values (empty or NaN) are not caught by a try/catch yet.
- `npm install` requires `--legacy-peer-deps` when the peer dependency tree is not satisfied; the lockfile is the reference.
- The integer weight table is capped at 2^25 for `k_s` above about 2.08, so the cap changes the transition weights for larger values.

[Unreleased]: https://github.com/xJDvm/flowfield/compare/v0.1.0...HEAD
