/**
 * Wire protocol of the `/ws` endpoint, version 1 (docs/DESIGN.md §3.5).
 *
 * Server frames are little-endian binary and are read with {@link decodeFrame}. Text messages
 * are read with {@link parseServerText}, and the terrain they carry with {@link decodeGrid}.
 * Client messages are produced by the `encode*` functions, which apply the server's bounds so
 * that an invalid request fails on the client before it is sent.
 */

/** Protocol version carried by the `welcome` message and by every binary frame header. */
export const PROTOCOL_VERSION = 1;

/** Size of a binary frame header in bytes: magic, version, flags, counters, count and digest. */
export const FRAME_HEADER_SIZE = 28;

/** Frame flag bit 0: the session is playing. */
export const FLAG_PLAYING = 0x01;

/** Cell kind of an empty, walkable cell. */
export const CELL_EMPTY = 0;
/** Cell kind of a wall. */
export const CELL_WALL = 1;
/** Cell kind of an exit. */
export const CELL_EXIT = 2;

/** Floor-field value of a wall or of a cell that cannot reach any exit. */
export const FIELD_UNREACHABLE = 0xffff;

/** Bounds of client requests, mirroring the server schema. */
export const LIMITS = {
  side: { min: 16, max: 256 },
  agents: { min: 0, max: 10_000 },
  seed: { min: 0, max: 0xffff_ffff },
  mu: { min: 0, max: 0.9 },
  ks: { min: 0, max: 10 },
  speed: { min: 1, max: 60 },
  editCells: { max: 4096 },
} as const;

const MAGIC_BYTE = 0x46; // "F"

/** Reasons a server message is rejected by the client. */
export type ProtocolErrorCode =
  | "truncated"
  | "bad_magic"
  | "bad_version"
  | "bad_length"
  | "bad_message"
  | "bad_grid";

/** A server message or frame does not follow the protocol. */
export class ProtocolError extends Error {
  /** Machine-readable reason for the rejection. */
  readonly code: ProtocolErrorCode;

  /**
   * @param code Machine-readable reason for the rejection.
   * @param detail Short human-readable explanation.
   */
  constructor(code: ProtocolErrorCode, detail: string) {
    super(`${code}: ${detail}`);
    this.name = "ProtocolError";
    this.code = code;
  }
}

/** A decoded binary frame: the state of the simulation at one tick. */
export interface Frame {
  /** Whether the session is playing (flag bit 0). */
  readonly playing: boolean;
  /** Simulation tick of the snapshot. */
  readonly tick: number;
  /** Agents that have reached an exit so far. */
  readonly exited: number;
  /** Agents removed by edits so far. */
  readonly removed: number;
  /** BLAKE2b-64 state digest as 16 lowercase hexadecimal characters. */
  readonly digest: string;
  /** Agent positions interleaved as `x0, y0, x1, y1, ...` in agent-id order. */
  readonly agents: Uint16Array;
}

/** The `welcome` message that opens a session. */
export interface WelcomeMessage {
  readonly t: "welcome";
  readonly v: number;
  readonly width: number;
  readonly height: number;
  readonly seed: number;
  readonly tick: number;
  readonly limits: Readonly<Record<string, number>>;
}

/** The `grid` message with the terrain and floor field, both base64 encoded. */
export interface GridMessage {
  readonly t: "grid";
  readonly width: number;
  readonly height: number;
  /** Base64 of the row-major cell bytes. */
  readonly cells: string;
  /** Base64 of the row-major floor field as little-endian `u16` values. */
  readonly field: string;
}

/** The `error` message sent for a rejected client message. */
export interface ErrorMessage {
  readonly t: "error";
  readonly code: string;
  readonly detail: string;
}

/** Any text message sent by the server. */
export type ServerMessage = WelcomeMessage | GridMessage | ErrorMessage;

/** Terrain and floor field decoded from a {@link GridMessage}. */
export interface Grid {
  readonly width: number;
  readonly height: number;
  /** Row-major cell kinds. */
  readonly cells: Uint8Array;
  /** Row-major floor field values. */
  readonly field: Uint16Array;
}

/** Kind of an edit tool. */
export type EditKind = "wall" | "erase" | "exit" | "spawn";

/** A grid cell as `[x, y]`. */
export type Cell = readonly [x: number, y: number];

/** A playback command. */
export type ControlAction = "play" | "pause" | "step";

/** Parameters of a `reset` request. */
export interface ResetParams {
  readonly seed: number;
  readonly width: number;
  readonly height: number;
  readonly agents: number;
  readonly mu: number;
  readonly ks: number;
}

/**
 * Decodes one binary frame, checking its magic, version and exact length.
 *
 * @param buf The complete WebSocket payload.
 * @returns The decoded frame.
 * @throws {ProtocolError} `truncated` if the payload is shorter than its header or agent list,
 *   `bad_length` if it has bytes beyond the agent list, `bad_magic` or `bad_version` if the
 *   header does not match version 1.
 */
export function decodeFrame(buf: ArrayBuffer): Frame {
  if (buf.byteLength < FRAME_HEADER_SIZE) {
    throw new ProtocolError("truncated", "frame is shorter than its header");
  }
  const view = new DataView(buf);
  if (view.getUint8(0) !== MAGIC_BYTE || view.getUint8(1) !== MAGIC_BYTE) {
    throw new ProtocolError("bad_magic", "frame does not start with FF");
  }
  const version = view.getUint8(2);
  if (version !== PROTOCOL_VERSION) {
    throw new ProtocolError("bad_version", `unsupported frame version ${version}`);
  }
  const count = view.getUint32(16, true);
  const expectedLength = FRAME_HEADER_SIZE + count * 4;
  if (buf.byteLength < expectedLength) {
    throw new ProtocolError("truncated", "frame is shorter than its agent list");
  }
  if (buf.byteLength > expectedLength) {
    throw new ProtocolError("bad_length", "frame has bytes beyond its agent list");
  }

  const agents = new Uint16Array(count * 2);
  for (let i = 0; i < agents.length; i++) {
    agents[i] = view.getUint16(FRAME_HEADER_SIZE + i * 2, true);
  }
  return {
    playing: (view.getUint8(3) & FLAG_PLAYING) !== 0,
    tick: view.getUint32(4, true),
    exited: view.getUint32(8, true),
    removed: view.getUint32(12, true),
    digest: hexOf(new Uint8Array(buf, 20, 8)),
    agents,
  };
}

/**
 * Parses a text message sent by the server and checks its fields.
 *
 * @param text The text of the WebSocket message.
 * @returns The validated message.
 * @throws {ProtocolError} `bad_message` if the text is not JSON, is not an object, has an
 *   unknown `t`, or has a field of the wrong type or out of range.
 */
export function parseServerText(text: string): ServerMessage {
  const data: unknown = parseJson(text);
  if (!isRecord(data)) {
    throw new ProtocolError("bad_message", "message must be a JSON object");
  }
  switch (data.t) {
    case "welcome":
      return parseWelcome(data);
    case "grid":
      return parseGridMessage(data);
    case "error":
      return parseErrorMessage(data);
    default:
      throw new ProtocolError("bad_message", "unknown message type");
  }
}

/**
 * Decodes the base64 payloads of a `grid` message.
 *
 * @param msg The validated grid message.
 * @returns The terrain and the floor field, with the field as little-endian `u16` values.
 * @throws {ProtocolError} `bad_grid` if a payload is not valid base64 or does not contain
 *   exactly `width × height` cells and field values.
 */
export function decodeGrid(msg: GridMessage): Grid {
  const cellCount = msg.width * msg.height;
  const cells = base64Bytes(msg.cells);
  const fieldBytes = base64Bytes(msg.field);
  if (cells.length !== cellCount) {
    throw new ProtocolError("bad_grid", "cell payload does not match the grid size");
  }
  if (fieldBytes.length !== cellCount * 2) {
    throw new ProtocolError("bad_grid", "field payload does not match the grid size");
  }
  const field = new Uint16Array(cellCount);
  for (let i = 0; i < cellCount; i++) {
    field[i] = (fieldBytes[i * 2] ?? 0) | ((fieldBytes[i * 2 + 1] ?? 0) << 8);
  }
  return { width: msg.width, height: msg.height, cells, field };
}

/**
 * Encodes an `edit` request.
 *
 * @throws {RangeError} If there are more than `LIMITS.editCells.max` cells, or a coordinate is
 *   not an integer in `[0, 255]`, the range of every grid the server accepts.
 */
export function encodeEdit(kind: EditKind, cells: readonly Cell[]): string {
  if (cells.length > LIMITS.editCells.max) {
    throw new RangeError(`an edit may list at most ${LIMITS.editCells.max} cells`);
  }
  const wire = cells.map(([x, y]): [number, number] => {
    assertInt(x, 0, LIMITS.side.max - 1, "cell x");
    assertInt(y, 0, LIMITS.side.max - 1, "cell y");
    return [x, y];
  });
  return JSON.stringify({ t: "edit", kind, cells: wire });
}

/** Encodes a `control` request. */
export function encodeControl(action: ControlAction): string {
  return JSON.stringify({ t: "control", action });
}

/**
 * Encodes a `speed` request.
 *
 * @throws {RangeError} If `tps` is not an integer in `[1, 60]`.
 */
export function encodeSpeed(tps: number): string {
  assertInt(tps, LIMITS.speed.min, LIMITS.speed.max, "tps");
  return JSON.stringify({ t: "speed", tps });
}

/**
 * Encodes a `reset` request.
 *
 * @throws {RangeError} If a parameter is outside its range, or if there are more agents than
 *   cells.
 */
export function encodeReset(params: ResetParams): string {
  assertInt(params.seed, LIMITS.seed.min, LIMITS.seed.max, "seed");
  assertInt(params.width, LIMITS.side.min, LIMITS.side.max, "width");
  assertInt(params.height, LIMITS.side.min, LIMITS.side.max, "height");
  assertInt(params.agents, LIMITS.agents.min, LIMITS.agents.max, "agents");
  if (params.agents > params.width * params.height) {
    throw new RangeError("agents exceeds the number of cells");
  }
  assertReal(params.mu, LIMITS.mu.min, LIMITS.mu.max, "mu");
  assertReal(params.ks, LIMITS.ks.min, LIMITS.ks.max, "ks");
  return JSON.stringify({
    t: "reset",
    seed: params.seed,
    width: params.width,
    height: params.height,
    agents: params.agents,
    mu: params.mu,
    ks: params.ks,
  });
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    throw new ProtocolError("bad_message", "message is not valid JSON");
  }
}

function parseWelcome(data: Record<string, unknown>): WelcomeMessage {
  const limits = data.limits;
  if (
    data.v !== PROTOCOL_VERSION ||
    !isSide(data.width) ||
    !isSide(data.height) ||
    !isNonNegativeInteger(data.seed) ||
    !isNonNegativeInteger(data.tick) ||
    !isRecord(limits) ||
    !Object.values(limits).every((value) => typeof value === "number")
  ) {
    throw new ProtocolError("bad_message", "welcome has a missing or invalid field");
  }
  return {
    t: "welcome",
    v: PROTOCOL_VERSION,
    width: data.width,
    height: data.height,
    seed: data.seed,
    tick: data.tick,
    limits: limits as Record<string, number>,
  };
}

function parseGridMessage(data: Record<string, unknown>): GridMessage {
  const cells = data.cells;
  const field = data.field;
  if (
    !isSide(data.width) ||
    !isSide(data.height) ||
    typeof cells !== "string" ||
    typeof field !== "string"
  ) {
    throw new ProtocolError("bad_message", "grid has a missing or invalid field");
  }
  return { t: "grid", width: data.width, height: data.height, cells, field };
}

function parseErrorMessage(data: Record<string, unknown>): ErrorMessage {
  const code = data.code;
  const detail = data.detail;
  if (typeof code !== "string" || typeof detail !== "string") {
    throw new ProtocolError("bad_message", "error has a missing or invalid field");
  }
  return { t: "error", code, detail };
}

function base64Bytes(payload: string): Uint8Array {
  try {
    return Uint8Array.from(atob(payload), (char) => char.charCodeAt(0));
  } catch {
    throw new ProtocolError("bad_grid", "payload is not valid base64");
  }
}

function hexOf(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isSide(value: unknown): value is number {
  return (
    isNonNegativeInteger(value) && value >= LIMITS.side.min && value <= LIMITS.side.max
  );
}

function assertInt(value: number, min: number, max: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    throw new RangeError(`${name} must be an integer in [${min}, ${max}]`);
  }
}

function assertReal(value: number, min: number, max: number, name: string): void {
  if (!Number.isFinite(value) || value < min || value > max) {
    throw new RangeError(`${name} must be a finite number in [${min}, ${max}]`);
  }
}
