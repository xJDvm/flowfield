# flowfield — design

## 1. Problem

`flowfield` is a crowd-flow simulator built on a **cellular automaton with a static floor field**
(Burstedde, Klauck, Schadschneider, Zittartz 2001; Kirchner et al. 2003). A Python backend advances
the simulation deterministically from a seed and streams it over a WebSocket; a TypeScript canvas
client draws it live and lets the user paint walls, exits and spawn areas, then watch the crowd
flow, queue and clog at bottlenecks.

Why it is interesting to a senior reviewer:

- **Bit-exact determinism.** Same seed + same edit log ⇒ same state digest at every tick, on any
  platform. No floats in the update rule, no reliance on `random` internals or hash-set ordering;
  verified with property-based tests.
- **Parallel update with conflict resolution.** All agents choose a target simultaneously; conflicts
  are resolved with a seeded draw and a friction parameter μ, which reproduces real phenomena
  (arching and clogging at narrow exits, "faster-is-slower").
- **Backpressure done right.** Each connection has a bounded outbound queue. Frames are full
  snapshots, so the server drops stale frames for a slow client without ever losing simulation
  state; control messages are never dropped, and a client that cannot keep up even with those is
  disconnected.
- **Hostile-input hygiene.** Validated messages with hard size limits, origin check, connection
  cap, loopback bind by default.

## 2. Scope

### Night 1 (MVP)
- Grid model (empty / wall / exit), seeded PCG32 RNG, multi-source chamfer distance field.
- Agent update: parallel, integer-weighted choice over the Moore neighbourhood, conflict
  resolution with friction, absorption at exits.
- Edits (wall, erase, exit, spawn) applied at tick boundaries and recorded in an edit log.
- State digest (BLAKE2b-64) per tick.
- FastAPI app: `/healthz`, `/ws` session protocol (JSON control in, binary frames out), bounded
  queue with frame dropping.
- Vite + TypeScript canvas client: tools, play/pause/step/reset, seed, ticks per second, field
  heatmap, live stats (tick, agents, exited, flow, dropped frames, digest).
- Tests: unit, hypothesis properties, WebSocket integration, Playwright e2e; benchmark script.
- README with screenshot and GIF captured by Playwright; CI.

### Later nights
- Dynamic floor field (pheromone-like trails with diffusion/decay, still integer).
- Congestion metrics: density heatmap, per-exit flow (agents/tick), fundamental diagram.
- Replay / time-travel from the edit log (re-simulate to tick N; keyframes every K ticks).
- Scenario presets (corridor, bottleneck, two-door room) and shareable scenario files.
- Docker compose.

## 3. Architecture

```
web (Vite, TS, canvas)                      backend (Python 3.11, FastAPI)
┌──────────────────────────┐   JSON ctrl   ┌──────────────────────────────────────┐
│ tools.ts  (stroke → cells)│ ───────────▶ │ server.py  /ws  Session              │
│ protocol.ts (encode/decode)│              │   ├─ protocol.py  validate messages   │
│ render.ts (ImageData)     │ ◀─────────── │   ├─ queue.py     OutboundQueue        │
│ main.ts   (UI, stats)     │ binary frame │   └─ tick task ─▶ sim.py Simulation    │
└──────────────────────────┘              │        grid.py · field.py · rng.py    │
                                            └──────────────────────────────────────┘
```

One simulation per WebSocket session (no shared mutable state between clients). The tick task is
the only writer to the simulation; incoming edits are queued and applied at the next tick boundary.

### 3.1 Backend modules (`backend/src/flowfield/`)

| Module | Public interface |
|---|---|
| `rng.py` | `class Pcg32(seed: int, stream: int = 54)`: `next_u32() -> int`, `below(n: int) -> int` (unbiased, Lemire/rejection), `state() -> tuple[int, int]` |
| `grid.py` | `class Cell(IntEnum)`: `EMPTY=0, WALL=1, EXIT=2`. `class Grid(width, height)`: `get(x, y)`, `set(x, y, cell)`, `in_bounds(x, y)`, `cells: bytearray` (row-major), `index(x, y)`, `to_bytes()`. |
| `field.py` | `UNREACHABLE = 0xFFFF`; `compute_field(grid: Grid) -> array('H')`: multi-source Dijkstra-on-grid from all exits, orthogonal cost 2, diagonal cost 3, no diagonal corner cutting through walls; walls and unreachable cells = `UNREACHABLE`, saturating at `0xFFFE`. |
| `sim.py` | `@dataclass(frozen) Params(width, height, seed, agents, k_s, mu)`; `class Simulation(params)`: `step() -> None`, `apply(edit: Edit) -> None` (queued until next `step`), `positions() -> list[tuple[int,int]]` (agent-id order), `tick`, `exited`, `spawned`, `field`, `grid`, `digest() -> bytes` (8 bytes). `Edit(kind: Literal["wall","erase","exit","spawn"], cells: tuple[tuple[int,int], ...])`. |
| `protocol.py` | `parse_client_message(raw: str) -> ClientMessage` (raises `ProtocolError(code, detail)`), `encode_frame(sim) -> bytes`, `welcome(sim, limits) -> dict`, `grid_message(sim) -> dict`. |
| `queue.py` | `class OutboundQueue(frame_capacity: int, control_capacity: int)`: `offer_frame(b: bytes) -> bool` (False ⇒ an older frame was dropped), `offer_control(msg: str) -> None` (raises `SlowConsumer` when full), `async get() -> str | bytes` (control first, then newest frame), `dropped: int`. |
| `config.py` | `Settings.from_env()`: `FLOWFIELD_HOST` (default `127.0.0.1`), `FLOWFIELD_PORT` (8765), `FLOWFIELD_ALLOWED_ORIGINS` (default `http://127.0.0.1:5173,http://localhost:5173`), limits below. |
| `server.py` | `create_app(settings: Settings) -> FastAPI`; routes `GET /healthz`, `WS /ws`. |
| `__main__.py` | `python -m flowfield` → uvicorn with `ws_max_size=65536`, `timeout_keep_alive=5`. |
| `bench.py` | `python -m flowfield.bench --width 128 --height 128 --agents 4000 --ticks 500 --seed 1` → ticks/s, µs/tick (median of 5). |

### 3.2 Update rule (one tick)

1. Apply queued edits in arrival order; if any edit touched walls/exits, recompute the field.
   Placing a wall or exit on an occupied cell removes that agent and counts it in `removed`
   (so conservation still holds). Spawn places agents on empty, unoccupied, non-exit cells.
2. For each agent in id order, build candidates: the 8 Moore neighbours plus staying put.
   A neighbour is admissible if in bounds, not a wall, not occupied at tick start, reachable,
   and (for diagonals) both orthogonal corner cells are not walls.
   Weight: `W[Δ]` where `Δ = field[target] − field[current]` ∈ [−3, 3], from a precomputed integer
   table `W[Δ] = round(2^16 · exp(−k_s · Δ))` built once per `k_s` (the only float use, at setup,
   on a fixed set of seven inputs; the table is part of the digest). Staying uses `Δ = 0`.
   Draw with `rng.below(sum)` → cumulative pick. Agents on unreachable cells stay.
3. Conflict resolution: group agents by chosen target (dict keyed by cell index, then processed in
   ascending cell index). With probability μ (as integer `mu_ppm` / 1 000 000) nobody moves;
   otherwise the winner is `rng.below(len(contenders))` over contenders sorted by id.
4. Move winners. An agent whose new cell is an exit is removed and `exited += 1`.
5. `tick += 1`.

RNG draws happen in a fixed order (agents by id, then conflicts by cell index), so the result is a
pure function of `(params, edit log)`.

### 3.3 Invariants (asserted in tests, documented in README)

- I1 **Determinism**: two simulations with equal params and equal edit log have equal `digest()` at
  every tick.
- I2 **Conservation**: `len(agents) + exited + removed == initial + spawned`.
- I3 **Exclusion**: no two agents share a cell; no agent is on a wall or an exit after a tick.
- I4 **Locality**: every agent moves at most one cell (Chebyshev distance ≤ 1) per tick.
- I5 **Field**: for every reachable non-exit cell, some admissible neighbour has a strictly smaller
  value; exits have value 0; walls are `UNREACHABLE`.
- I6 **Edit timing**: edits never take effect mid-tick.

### 3.4 Data structures
- `Grid.cells`: `bytearray(width*height)`; `occupancy`: `array('i')` with agent id or −1.
- Agents: parallel `array('H')` for x and y plus `array('I')` ids, compacted on removal while
  preserving id order.
- Field: `array('H')`; recomputed with a bucket queue (costs are small integers) in O(W·H).
- Digest: BLAKE2b(digest_size=8) over `tick, exited, removed, spawned, rng state, grid bytes,
  agent arrays` serialised little-endian.

### 3.5 WebSocket protocol (`/ws`, version 1)

Client → server (text JSON, max 64 KiB, max 4096 cells per edit, unknown fields rejected):

```jsonc
{"t": "edit", "kind": "wall" | "erase" | "exit" | "spawn", "cells": [[x, y], ...]}
{"t": "control", "action": "play" | "pause" | "step"}
{"t": "speed", "tps": 1..60}
{"t": "reset", "seed": 0..2^32-1, "width": 16..256, "height": 16..256, "agents": 0..10000, "mu": 0..0.9, "ks": 0..10}
```

Server → client:
- `welcome` (text): `{"t":"welcome","v":1,"width","height","seed","tick","limits":{...}}`, followed
  by a `grid` message.
- `grid` (text): `{"t":"grid","width","height","cells": base64(bytes), "field": base64(u16 LE)}` —
  sent after reset and after any tick whose edits changed walls/exits.
- frame (binary, little-endian): `magic "FF"` (2 B) · `version u8 = 1` · `flags u8` (bit0 = playing) ·
  `tick u32` · `exited u32` · `removed u32` · `count u32` · `digest 8 B` · `count × (x u16, y u16)`.
  Header = 28 bytes.
- `error` (text): `{"t":"error","code": "bad_message" | "too_large" | "rate_limited", "detail": str}`.
  Three protocol errors in a session ⇒ close 1008.

Limits: max 16 concurrent sessions (extra connections closed with 1013), origin must be in the
allow-list (otherwise close 1008 before accept), at most 60 client messages per second per session
(token bucket), idle session without any message for 10 minutes is closed, send timeout 5 s.

### 3.6 Backpressure
`OutboundQueue(frame_capacity=2, control_capacity=32)`. The tick task calls `offer_frame` every
tick; if the slot is full the oldest frame is replaced (latest wins) and `dropped` increments,
reported to the client in stats. Control messages (`welcome`, `grid`, `error`) are never dropped;
if 32 are pending the session closes with 1013. A single sender task drains the queue. The
simulation never waits on the network.

### 3.7 Web client (`web/src/`)
- `protocol.ts`: `decodeFrame(buf: ArrayBuffer): Frame` (validates magic/version/length), message
  encoders, `decodeGrid(msg)`.
- `tools.ts`: `lineCells(a, b)` (Bresenham), `brush(cells, radius, w, h)` (clamped, deduped).
- `render.ts`: draws grid + field heatmap into an `ImageData` (one pixel per cell, scaled with
  `imageSmoothingEnabled = false`), agents on top; colour ramp function `rampColor(t)` is pure.
- `main.ts`: UI wiring, reconnect with backoff, stats panel (tick, agents, exited, flow over last
  60 ticks, dropped frames, digest hex). `data-testid` on canvas, buttons and stats.

## 4. Testing

- **Unit (pytest)**: PCG32 reference vectors; `below` bounds; grid bounds; field on hand-made maps
  (corridor, room with door, unreachable pocket, diagonal corner cutting blocked); conflict
  resolution with two agents and a fixed seed; exit absorption; edit timing.
- **Properties (hypothesis)**: random sizes, walls, exits, agents, seeds and timed edit scripts:
  I1 (two instances + replay of the edit log), I2, I3, I4 each tick, I5 on random grids;
  `parse_client_message` never raises anything but `ProtocolError` on arbitrary text/JSON.
- **Integration**: FastAPI `TestClient` WebSocket: welcome → grid → frames; edits reflected in the
  next grid; bad messages → `error` then close after three; oversize message rejected; forbidden
  origin closed; session cap; `OutboundQueue` unit tests with a stalled consumer (frames dropped,
  controls preserved, `SlowConsumer` raised).
- **Web (vitest)**: frame decoding (round-trip against a fixture produced by the Python encoder,
  truncated/bad magic rejected), Bresenham, brush clamping, colour ramp.
- **e2e (Playwright)**: draw a wall and an exit, play, tick advances and `exited` grows; reset with
  seed 7 twice and step 50 times ⇒ identical digest text.
- **Benchmark**: `python -m flowfield.bench`. Numbers go into the README only if measured that
  night, with machine description.

## 5. Commit plan
1. `docs: add design document`
2. `chore: scaffold uv backend and npm workspace`
3. `feat(rng): add PCG32 generator with reference vectors`
4. `feat(grid): add grid model with cell kinds`
5. `feat(field): compute static floor field with chamfer distances`
6. `feat(sim): advance agents with parallel update and conflict resolution`
7. `test(sim): add property tests for determinism and agent conservation`
8. `feat(protocol): define binary frames and validated client messages`
9. `feat(server): add bounded outbound queue that drops stale frames`
10. `feat(server): serve simulation sessions over WebSocket`
11. `test(server): cover WebSocket sessions, limits and backpressure`
12. `feat(bench): add tick throughput benchmark`
13. `feat(web): add canvas client with frame decoding`
14. `feat(web): add wall, exit and spawn editing tools`
15. `feat(web): add playback controls, field heatmap and live stats`
16. `test(e2e): drive editing and playback with Playwright`
17. `docs: add README with screenshot, GIF and limitations`
18. `ci: add GitHub Actions for backend, web and e2e`
19. `chore: add CHANGELOG for v0.1.0`

## 6. Risks

| Risk | Mitigation |
|---|---|
| Non-determinism (floats, set/dict order, RNG internals) | Own PCG32; integer weights; explicit iteration orders; digest property tests. |
| CPU-bound tick blocks the event loop | Caps 256×256 and 10 000 agents; ≤60 tps; tick duration measured and reported; frames skipped if a tick overruns. |
| Memory/CPU abuse via messages | 64 KiB message cap, 4096 cells per edit, token-bucket rate limit, strict schema, session cap. |
| Cross-site WebSocket hijacking | Origin allow-list checked before `accept()`. |
| Slow consumer exhausting memory | Bounded queue, latest-frame-wins, controls capped, send timeout. |
| Exposure on the network | Bind `127.0.0.1` by default; no auth (documented limitation). |

## 7. Dependencies (pinned; all published ≥ 14 days before 2026-11-30)

Backend runtime: `fastapi==0.163.1`, `uvicorn==0.54.0`, `websockets==17.4` (uvicorn WebSocket
implementation). The simulation core uses only the standard library.
Backend dev: `pytest==9.2.0`, `hypothesis==6.170.15`, `httpx==0.28.1` (TestClient), `ruff==0.17.5`,
`mypy==2.4.1`, `pip-audit==2.10.1`.

Web dev (no runtime dependencies; vanilla TypeScript): `vite@8.3.8`, `typescript@5.9.3`
(typescript-eslint supports `<6.1`), `vitest@5.1.0`, `eslint@9.39.5`, `@eslint/js@9.39.5`,
`typescript-eslint@8.73.0`, `globals@17.14.0`, `@playwright/test@1.65.1`,
`concurrently@10.0.7`, `@types/node@22.20.5`, `gifenc@1.0.3` (tiny, zero-dependency GIF encoder,
used only by the capture script).
