import {
  type Cell,
  decodeFrame,
  decodeGrid,
  type EditKind,
  encodeEdit,
  type Grid,
  parseServerText,
  ProtocolError,
} from "./protocol";
import { paintScene } from "./render";
import { brush, cellAt, chunkCells, lineCells, MAX_BRUSH_RADIUS } from "./tools";

/** Largest side, in CSS pixels, that the grid is scaled to on screen. */
const DISPLAY_PX = 512;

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

let grid: Grid | undefined;
let image: ImageData | undefined;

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
const socket = new WebSocket(url);
socket.binaryType = "arraybuffer";

socket.addEventListener("open", () => {
  setStatus("connected");
});
socket.addEventListener("message", (event: MessageEvent<unknown>) => {
  try {
    handlePayload(event.data);
  } catch (error) {
    setStatus(error instanceof ProtocolError ? `protocol error (${error.code})` : "error");
    socket.close();
  }
});
socket.addEventListener("close", () => {
  setStatus("disconnected");
});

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

/**
 * Routes one WebSocket payload: text messages update the grid, binary frames are painted.
 *
 * @throws {ProtocolError} If the payload does not follow the protocol.
 */
function handlePayload(data: unknown): void {
  if (typeof data === "string") {
    const message = parseServerText(data);
    if (message.t === "grid") {
      setGrid(decodeGrid(message));
    } else if (message.t === "error") {
      setStatus(`server error: ${message.code}`);
    }
    return;
  }
  if (data instanceof ArrayBuffer) {
    const frame = decodeFrame(data);
    if (grid === undefined || image === undefined) return;
    paintScene(image, {
      width: grid.width,
      height: grid.height,
      cells: grid.cells,
      field: grid.field,
      agents: frame.agents,
    });
    context.putImageData(image, 0, 0);
    setStatus(`tick ${frame.tick}, ${frame.agents.length / 2} agents, exited ${frame.exited}`);
    return;
  }
  throw new ProtocolError("bad_message", "unexpected payload type");
}

function setGrid(next: Grid): void {
  grid = next;
  canvas.width = next.width;
  canvas.height = next.height;
  const scale = Math.max(1, Math.floor(DISPLAY_PX / Math.max(next.width, next.height)));
  canvas.style.width = `${next.width * scale}px`;
  canvas.style.height = `${next.height * scale}px`;
  image = new ImageData(next.width, next.height);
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
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(encodeEdit(pendingKind, chunk));
    }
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
