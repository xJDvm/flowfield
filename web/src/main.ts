import {
  type Cell,
  decodeFrame,
  decodeGrid,
  type EditKind,
  encodeControl,
  encodeEdit,
  encodeReset,
  encodeSpeed,
  type Frame,
  type Grid,
  parseServerText,
  ProtocolError,
} from "./protocol";
import { paintScene } from "./render";
import {
  EMPTY_STREAM_STATS,
  flowInWindow,
  observeFrame,
  reconnectDelay,
  type StreamStats,
} from "./stats";
import { brush, cellAt, chunkCells, lineCells, MAX_BRUSH_RADIUS } from "./tools";

/** Largest side, in CSS pixels, that the grid is scaled to on screen. */
const DISPLAY_PX = 512;

/**
 * Parameters sent with every `reset` besides the seed and the current grid size: no agents, so
 * that the user places spawn areas, and the server's default field sensitivity and friction.
 */
const RESET_DEFAULTS = { agents: 0, mu: 0, ks: 2 } as const;

const canvas = requireElement("grid", HTMLCanvasElement);
const statusText = requireElement("status", HTMLElement);
const context = requireContext(canvas);
context.imageSmoothingEnabled = false;

const brushSize = requireElement("brush-size", HTMLInputElement);
brushSize.min = "0";
brushSize.max = String(MAX_BRUSH_RADIUS);
const toolButtons: readonly (readonly [EditKind, HTMLButtonElement])[] = [
  ["wall", requireElement("tool-wall", HTMLButtonElement)],
  ["erase", requireElement("tool-erase", HTMLButtonElement)],
  ["exit", requireElement("tool-exit", HTMLButtonElement)],
  ["spawn", requireElement("tool-spawn", HTMLButtonElement)],
];

const playButton = requireElement("play", HTMLButtonElement);
const pauseButton = requireElement("pause", HTMLButtonElement);
const stepButton = requireElement("step", HTMLButtonElement);
const resetButton = requireElement("reset", HTMLButtonElement);
const seedInput = requireElement("seed", HTMLInputElement);
const speedInput = requireElement("speed", HTMLInputElement);
const speedValue = requireElement("speed-value", HTMLElement);
const heatmapToggle = requireElement("heatmap", HTMLInputElement);
const readouts = {
  tick: requireElement("stat-tick", HTMLElement),
  agents: requireElement("stat-agents", HTMLElement),
  exited: requireElement("stat-exited", HTMLElement),
  flow: requireElement("stat-flow", HTMLElement),
  dropped: requireElement("stat-dropped", HTMLElement),
  digest: requireElement("stat-digest", HTMLElement),
};

let grid: Grid | undefined;
let image: ImageData | undefined;
/** Most recent frame of the session, repainted when the terrain or the heatmap changes. */
let lastFrame: Frame | undefined;
let stats: StreamStats = EMPTY_STREAM_STATS;
/** Whether the session reported itself as playing in its latest frame. */
let playing = false;
/** Whether the WebSocket is open and the session can receive requests. */
let connected = false;
/** Failed connection attempts since the last welcome, which sets the reconnection delay. */
let failedAttempts = 0;
let socket: WebSocket | undefined;

/** Tool that the next stroke uses. */
let tool: EditKind = "wall";
/** Whether a stroke with the primary button is in progress. */
let drawing = false;
/** Cell of the last pointer position inside the grid during the current stroke. */
let lastCell: Cell | undefined;
/** Cells waiting to be sent as `edit` messages, all with `pendingKind`. */
let pending: Cell[] = [];
let pendingKind: EditKind = "wall";
let flushScheduled = false;

const url = new URL("/ws", location.href);
url.protocol = location.protocol === "https:" ? "wss:" : "ws:";

for (const [kind, button] of toolButtons) {
  button.addEventListener("click", () => {
    selectTool(kind);
  });
}

canvas.addEventListener("pointerdown", (event: PointerEvent) => {
  if (grid === undefined || event.button !== 0) return;
  flushPending();
  drawing = true;
  canvas.setPointerCapture(event.pointerId);
  paintTo(grid, cellUnderPointer(grid, event));
});
canvas.addEventListener("pointermove", (event: PointerEvent) => {
  if (!drawing || grid === undefined) return;
  paintTo(grid, cellUnderPointer(grid, event));
});
const endStroke = (): void => {
  drawing = false;
  lastCell = undefined;
  flushPending();
};
canvas.addEventListener("pointerup", endStroke);
canvas.addEventListener("pointercancel", endStroke);

playButton.addEventListener("click", () => {
  send(encodeControl("play"));
});
pauseButton.addEventListener("click", () => {
  send(encodeControl("pause"));
});
stepButton.addEventListener("click", () => {
  send(encodeControl("step"));
});
resetButton.addEventListener("click", () => {
  if (grid === undefined) return;
  try {
    send(
      encodeReset({
        seed: seedInput.valueAsNumber,
        width: grid.width,
        height: grid.height,
        ...RESET_DEFAULTS,
      }),
    );
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    setStatus(`invalid reset: ${error.message}`);
  }
});
speedInput.addEventListener("input", () => {
  speedValue.textContent = `${speedInput.value} tps`;
});
speedInput.addEventListener("change", () => {
  send(encodeSpeed(speedInput.valueAsNumber));
});
heatmapToggle.addEventListener("change", () => {
  if (lastFrame !== undefined) paint(lastFrame);
});

speedValue.textContent = `${speedInput.value} tps`;
updateControls();
connect();

/** Opens a session, and on failure schedules the next attempt with exponential backoff. */
function connect(): void {
  const next = new WebSocket(url);
  next.binaryType = "arraybuffer";
  socket = next;

  next.addEventListener("open", () => {
    connected = true;
    setStatus("connected");
    send(encodeSpeed(speedInput.valueAsNumber));
    updateControls();
  });
  next.addEventListener("message", (event: MessageEvent<unknown>) => {
    try {
      handlePayload(event.data);
    } catch (error) {
      setStatus(error instanceof ProtocolError ? `protocol error (${error.code})` : "error");
      next.close();
    }
  });
  next.addEventListener("close", () => {
    connected = false;
    playing = false;
    updateControls();
    scheduleReconnect();
  });
}

function scheduleReconnect(): void {
  const delay = reconnectDelay(failedAttempts);
  failedAttempts += 1;
  setStatus(`disconnected, retrying in ${(delay / 1000).toFixed(1)} s`);
  window.setTimeout(connect, delay);
}

/**
 * Routes one WebSocket payload: text messages update the session and the grid, binary frames
 * update the canvas and the statistics.
 *
 * @throws {ProtocolError} If the payload does not follow the protocol.
 */
function handlePayload(data: unknown): void {
  if (typeof data === "string") {
    const message = parseServerText(data);
    if (message.t === "welcome") {
      failedAttempts = 0;
      stats = EMPTY_STREAM_STATS;
      lastFrame = undefined;
      playing = false;
      seedInput.value = String(message.seed);
      updateControls();
    } else if (message.t === "grid") {
      setGrid(decodeGrid(message));
      if (lastFrame !== undefined) paint(lastFrame);
    } else {
      setStatus(`server error: ${message.code}`);
    }
    return;
  }
  if (data instanceof ArrayBuffer) {
    handleFrame(decodeFrame(data));
    return;
  }
  throw new ProtocolError("bad_message", "unexpected payload type");
}

function handleFrame(frame: Frame): void {
  stats = observeFrame(stats, frame);
  lastFrame = frame;
  playing = frame.playing;
  paint(frame);
  readouts.tick.textContent = String(frame.tick);
  readouts.agents.textContent = String(frame.agents.length / 2);
  readouts.exited.textContent = String(frame.exited);
  readouts.flow.textContent = String(flowInWindow(stats));
  readouts.dropped.textContent = String(stats.dropped);
  readouts.digest.textContent = frame.digest;
  updateControls();
}

/** Paints a frame over the current grid; does nothing until a grid has been received. */
function paint(frame: Frame): void {
  if (grid === undefined || image === undefined) return;
  paintScene(
    image,
    {
      width: grid.width,
      height: grid.height,
      cells: grid.cells,
      field: grid.field,
      agents: frame.agents,
    },
    { heatmap: heatmapToggle.checked },
  );
  context.putImageData(image, 0, 0);
}

function setGrid(next: Grid): void {
  grid = next;
  canvas.width = next.width;
  canvas.height = next.height;
  const scale = Math.max(1, Math.floor(DISPLAY_PX / Math.max(next.width, next.height)));
  canvas.style.width = `${next.width * scale}px`;
  image = new ImageData(next.width, next.height);
  updateControls();
}

/** Enables each playback control only when the request it sends can be accepted now. */
function updateControls(): void {
  playButton.disabled = !connected || playing;
  pauseButton.disabled = !connected || !playing;
  stepButton.disabled = !connected || playing;
  resetButton.disabled = !connected || grid === undefined;
  seedInput.disabled = !connected;
  speedInput.disabled = !connected;
}

/** Sends a request if the session is open; requests are dropped while disconnected. */
function send(payload: string): void {
  if (connected) socket?.send(payload);
}

function selectTool(kind: EditKind): void {
  tool = kind;
  for (const [candidate, button] of toolButtons) {
    button.setAttribute("aria-pressed", String(candidate === kind));
  }
}

/**
 * Extends the current stroke to `cell`, queueing the brushed cells of the line from the previous
 * position. Positions outside the grid are skipped, so a stroke that leaves and re-enters the
 * canvas continues from its last in-grid cell.
 */
function paintTo(current: Grid, cell: Cell | undefined): void {
  if (cell === undefined) return;
  const cells = lineCells(lastCell ?? cell, cell);
  lastCell = cell;
  queueEdit(brush(cells, Number(brushSize.value), current.width, current.height));
}

/** Adds cells to the pending edit, sending it on the next animation frame. */
function queueEdit(cells: readonly Cell[]): void {
  if (pendingKind !== tool) flushPending();
  pendingKind = tool;
  for (const cell of cells) pending.push(cell);
  if (!flushScheduled) {
    flushScheduled = true;
    requestAnimationFrame(() => {
      flushScheduled = false;
      flushPending();
    });
  }
}

/** Sends the pending cells as `edit` messages of at most the protocol's cell limit each. */
function flushPending(): void {
  if (pending.length === 0) return;
  const cells = pending;
  pending = [];
  for (const chunk of chunkCells(cells)) {
    send(encodeEdit(pendingKind, chunk));
  }
}

/** Maps a pointer event to the grid cell under it, using the canvas's displayed size. */
function cellUnderPointer(current: Grid, event: PointerEvent): Cell | undefined {
  const rect = canvas.getBoundingClientRect();
  return cellAt(
    event.clientX - rect.left - canvas.clientLeft,
    event.clientY - rect.top - canvas.clientTop,
    canvas.clientWidth,
    canvas.clientHeight,
    current.width,
    current.height,
  );
}

function requireContext(target: HTMLCanvasElement): CanvasRenderingContext2D {
  const context = target.getContext("2d");
  if (context === null) {
    throw new Error("2D canvas context is not available");
  }
  return context;
}

function setStatus(text: string): void {
  statusText.textContent = text;
}

function requireElement<T extends HTMLElement>(testId: string, type: new () => T): T {
  const element = document.querySelector(`[data-testid="${testId}"]`);
  if (!(element instanceof type)) {
    throw new Error(`missing element with data-testid "${testId}"`);
  }
  return element;
}
