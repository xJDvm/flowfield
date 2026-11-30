# flowfield

A deterministic crowd-flow simulator: a cellular automaton with a static floor field, served over a WebSocket and drawn live in the browser.

<!-- CI badge: to be added with the GitHub Actions workflow (portfolio item 18). -->

![flowfield screenshot](docs/screenshot.png)

![Demo: agents queue through a narrow door toward the exit](docs/demo.gif)

## Why it is hard

- **Bit-exact determinism.** The same seed and the same edit log produce the same state digest at every tick. The update rule uses no floats, no `random` module and no hash-set ordering. Agents are processed in id order and conflicts in cell-index order, so the result is a pure function of the parameters and the edits.
- **Parallel update with conflicts.** All agents choose a target at once. Conflicts are resolved with a seeded draw and a friction parameter μ, which produces clogging at narrow exits.
- **Backpressure without losing state.** Every connection has a bounded outbound queue. Frames are full snapshots, so a slow client only misses stale frames. Control messages are never dropped, and a client that cannot keep up with them is disconnected.
- **Invariants checked, not assumed.** Conservation of agents, exclusion, locality of moves, field correctness and edit timing are asserted by property-based tests.

## Architecture

```mermaid
flowchart LR
    subgraph Browser["Web client (Vite, TypeScript, canvas)"]
        UI["main.ts: UI, stats"]
        Tools["tools.ts: stroke to cells"]
        Proto["protocol.ts: encode / decode"]
        Render["render.ts: ImageData"]
        UI --> Tools
        UI --> Proto
        UI --> Render
    end

    Proto -- "JSON control (text)" --> WS
    WS -- "welcome, grid, error (text)" --> Proto
    WS -- "frames (binary)" --> Proto

    subgraph Backend["Backend (Python, FastAPI)"]
        WS["/ws session"]
        Validate["protocol.py: validate"]
        Queue["queue.py: OutboundQueue"]
        Tick["tick task"]
        Sim["sim.py: Simulation"]
        WS --> Validate
        WS --> Queue
        Validate -- "edits, control" --> Tick
        Tick --> Sim
        Sim --> Queue
    end
```

One simulation per WebSocket session. The tick task is the only writer to the simulation; edits are queued and applied at the next tick boundary. The simulation never waits on the network.

## Quick start

Requirements: Node.js 22 or newer, Python 3.11 or newer, and [uv](https://docs.astral.sh/uv/).

```bash
npm ci
(cd backend && uv sync)
npm run dev
```

Open <http://127.0.0.1:5173>. `npm run dev` starts the backend on `127.0.0.1:8765` and the Vite dev server on `127.0.0.1:5173`, which proxies `/ws` to the backend.

If `npm ci` fails because of the peer dependency tree, run `npm install --legacy-peer-deps` instead. The lockfile is the reference.

## Usage

1. Pick a tool: **Wall**, **Erase**, **Exit** or **Spawn**. Drag on the grid to paint. The brush size slider widens the stroke.
2. Press **Play**, or **Step** to advance one tick at a time. **Speed** sets the ticks per second (1 to 60).
3. Set a **Seed** and press **Reset** to start a new simulation with that seed. Reset clears the terrain and the agents.
4. The stats show the tick, agents, exited agents, flow over the last 60 ticks, dropped frames and the state digest. The heatmap toggle shows the floor field.

Simulation parameters can also be sent by hand. A WebSocket client connects to `ws://127.0.0.1:5173/ws` (through the dev proxy) or `ws://127.0.0.1:8765/ws` (directly):

```json
{"t": "reset", "seed": 7, "width": 64, "height": 64, "agents": 0, "mu": 0, "ks": 2}
{"t": "edit", "kind": "wall", "cells": [[32, 0], [32, 1], [32, 2]]}
{"t": "control", "action": "step"}
```

## Tests

```bash
cd backend && uv run pytest -q   # unit, property-based and WebSocket integration tests
npm test                         # web unit tests (vitest)
npm run e2e                      # Playwright end-to-end tests (needs a Chromium build)
```

The Playwright tests use the Chromium that Playwright installs (`npx playwright install chromium`). A local binary can be used instead by setting `PW_CHROMIUM` to its path.

The README assets are produced by a capture test that is skipped unless `CAPTURE=1` is set:

```bash
CAPTURE=1 npm run e2e -- e2e/capture.spec.ts   # rewrites docs/screenshot.png and docs/demo.gif
```

## Invariants

The invariants are asserted in the tests. The full statement is in [docs/DESIGN.md](docs/DESIGN.md) §3.3.

- **I1 Determinism:** equal parameters and edit logs give equal digests at every tick.
- **I2 Conservation:** `agents + exited + removed == initial + spawned`.
- **I3 Exclusion:** no two agents share a cell, and no agent stands on a wall or an exit after a tick.
- **I4 Locality:** each agent moves at most one cell (Chebyshev distance) per tick.
- **I5 Field:** every reachable non-exit cell has an admissible neighbour with a strictly smaller value; exits are 0 and walls are unreachable.
- **I6 Edit timing:** edits never take effect in the middle of a tick.

## Protocol and limits

The `/ws` endpoint speaks protocol version 1. Client messages are JSON text (`edit`, `control`, `speed`, `reset`). The server sends a `welcome` and a `grid` message, then binary frames with a 28-byte header followed by the agent positions. The full format is in [docs/DESIGN.md](docs/DESIGN.md) §3.5.

| Limit | Value |
|---|---|
| Client message size | 64 KiB |
| Cells per edit | 4096 |
| Pending edit cells per session | 65536 |
| Client messages per second | 60 (token bucket) |
| Concurrent sessions | 16 |
| Grid side | 16 to 256 cells |
| Agents | 0 to 10 000 |
| Idle timeout | 10 minutes |

Three protocol errors in one session close the connection with code 1008. Origins outside the allow-list are rejected before the connection is accepted.

## Backpressure

Each session has an `OutboundQueue` with one frame slot and 32 control slots. Each tick offers a new frame. If the slot is still occupied, the older frame is replaced and a dropped-frame counter increases, which the client shows in the stats. Control messages are never dropped; if 32 of them are pending, the session is closed with code 1013.

## Benchmark

The benchmark script measures tick throughput:

```bash
cd backend && uv run python -m flowfield.bench
```

No numbers are published in this README. Results depend on the machine, so measure them on yours.

## Design decisions and trade-offs

- **Own PCG32 generator** instead of `random`, so the sequence is fixed across Python versions.
- **Integer weights for the update rule.** The transition weights `round(2^16 · exp(-k_s · Δ))` are computed once per `k_s`, and that table is part of the digest. Floats appear only at setup.
- **Snapshot frames with latest-wins dropping.** A slow client sees fewer frames but never a corrupted or out-of-order state. The trade-off is that frame rate is not guaranteed.
- **Bounded everything.** Message size, edit size, pending cells, sessions and rates are capped. The caps make the server easy to reason about but limit what a user can build.
- **Loopback by default.** The server binds to `127.0.0.1` because it has no authentication.
- **Pure Python simulation core** with only the standard library. It keeps the core easy to read and test. The caps bound the cost of a tick on the event loop.

## Limitations

- **No authentication.** Do not expose the server beyond loopback. `FLOWFIELD_HOST` changes the bind address, and it does so without any access control.
- **One simulation per connection.** Sessions do not share state, so there is no multi-user view.
- **Pure Python, capped size.** The simulation runs on the event loop thread. It is limited to 256 × 256 cells and 10 000 agents.
- **No dynamic floor field yet.** The field is static and is recomputed only when walls or exits change.
- **Reset has no rate limit of its own.** It is limited only by the general message rate. Worst case, a reset of a 256 × 256 grid with 10 000 agents costs about 19 ms of server time.
- **Dropped-frame count is inferred on the client.** The client counts gaps in tick numbers, so it is an estimate rather than an exact server count.
- **Invalid `speed` values are not handled.** An empty or NaN value in the speed field is not caught by a try/catch yet. This is a known gap.

## License

MIT. Copyright (c) 2026 Juan Diego Valdés M. See [LICENSE](LICENSE).
