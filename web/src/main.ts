import { decodeFrame, decodeGrid, type Grid, parseServerText, ProtocolError } from "./protocol";
import { paintScene } from "./render";

/** Largest side, in CSS pixels, that the grid is scaled to on screen. */
const DISPLAY_PX = 512;

const canvas = requireElement("grid", HTMLCanvasElement);
const statusText = requireElement("status", HTMLElement);
const context = requireContext(canvas);
context.imageSmoothingEnabled = false;

let grid: Grid | undefined;
let image: ImageData | undefined;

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
