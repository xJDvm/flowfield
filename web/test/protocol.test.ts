import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  decodeFrame,
  decodeGrid,
  encodeControl,
  encodeEdit,
  encodeReset,
  encodeSpeed,
  FLAG_PLAYING,
  FRAME_HEADER_SIZE,
  type GridMessage,
  parseServerText,
  ProtocolError,
} from "../src/protocol";

const FIXTURE_URL = new URL("./fixtures/frame.bin", import.meta.url);

/** Deterministic xorshift32 generator so that every fuzz run sees the same inputs. */
function xorshift(seed: number): () => number {
  let x = seed | 0 || 1;
  return () => {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    return x >>> 0;
  };
}

/** Returns the code of the error thrown by `action`, or `undefined` if it does not throw. */
function thrownCode(action: () => unknown): unknown {
  try {
    action();
  } catch (error) {
    return error instanceof ProtocolError ? error.code : error;
  }
  return undefined;
}

/** Builds a version-1 frame the way the backend encoder lays it out. */
function buildFrame(options: {
  playing: boolean;
  tick: number;
  exited: number;
  removed: number;
  digest: Uint8Array;
  agents: readonly number[];
}): ArrayBuffer {
  const buf = new ArrayBuffer(FRAME_HEADER_SIZE + options.agents.length * 2);
  const view = new DataView(buf);
  view.setUint8(0, 0x46);
  view.setUint8(1, 0x46);
  view.setUint8(2, 1);
  view.setUint8(3, options.playing ? FLAG_PLAYING : 0);
  view.setUint32(4, options.tick, true);
  view.setUint32(8, options.exited, true);
  view.setUint32(12, options.removed, true);
  view.setUint32(16, options.agents.length / 2, true);
  new Uint8Array(buf, 20, 8).set(options.digest);
  options.agents.forEach((value, i) => {
    view.setUint16(FRAME_HEADER_SIZE + i * 2, value, true);
  });
  return buf;
}

function toBase64(bytes: readonly number[]): string {
  return btoa(String.fromCharCode(...bytes));
}

describe("decodeFrame", () => {
  it("decodes the backend fixture produced with seed 7", () => {
    const fixture = Uint8Array.from(readFileSync(FIXTURE_URL));
    expect(fixture.byteLength).toBe(48);

    const frame = decodeFrame(fixture.buffer);

    expect(frame.playing).toBe(true);
    expect(frame.tick).toBe(0);
    expect(frame.exited).toBe(0);
    expect(frame.removed).toBe(0);
    expect(frame.digest).toBe("6593052331182232");
    expect(frame.agents).toEqual(Uint16Array.from([4, 10, 12, 6, 11, 1, 8, 11, 10, 11]));
  });

  it("rejects a fixture truncated by one byte", () => {
    const fixture = Uint8Array.from(readFileSync(FIXTURE_URL));
    expect(thrownCode(() => decodeFrame(fixture.buffer.slice(0, 47)))).toBe("truncated");
  });

  it("rejects a payload shorter than the header", () => {
    expect(thrownCode(() => decodeFrame(new ArrayBuffer(0)))).toBe("truncated");
    expect(thrownCode(() => decodeFrame(new ArrayBuffer(FRAME_HEADER_SIZE - 1)))).toBe(
      "truncated",
    );
  });

  it("rejects a wrong magic", () => {
    const fixture = Uint8Array.from(readFileSync(FIXTURE_URL));
    for (const index of [0, 1]) {
      const copy = fixture.slice();
      copy[index] = 0x00;
      expect(thrownCode(() => decodeFrame(copy.buffer))).toBe("bad_magic");
    }
  });

  it("rejects an unsupported version", () => {
    const fixture = Uint8Array.from(readFileSync(FIXTURE_URL));
    fixture[2] = 2;
    expect(thrownCode(() => decodeFrame(fixture.buffer))).toBe("bad_version");
  });

  it("rejects trailing bytes after the agent list", () => {
    const fixture = Uint8Array.from(readFileSync(FIXTURE_URL));
    const longer = new Uint8Array(fixture.length + 1);
    longer.set(fixture);
    expect(thrownCode(() => decodeFrame(longer.buffer))).toBe("bad_length");
  });

  it("decodes a frame with no agents", () => {
    const frame = decodeFrame(
      buildFrame({
        playing: false,
        tick: 9,
        exited: 1,
        removed: 2,
        digest: new Uint8Array(8),
        agents: [],
      }),
    );
    expect(frame.playing).toBe(false);
    expect(frame.tick).toBe(9);
    expect(frame.exited).toBe(1);
    expect(frame.removed).toBe(2);
    expect(frame.agents).toEqual(new Uint16Array(0));
  });

  it("round-trips random well-formed frames", () => {
    const next = xorshift(0xc0ffee);
    for (let iteration = 0; iteration < 300; iteration++) {
      const count = next() % 64;
      const agents = Array.from({ length: count * 2 }, () => next() & 0xffff);
      const digest = Uint8Array.from({ length: 8 }, () => next() & 0xff);
      const tick = next();
      const exited = next();
      const removed = next();
      const playing = (next() & 1) === 1;

      const frame = decodeFrame(
        buildFrame({ playing, tick, exited, removed, digest, agents }),
      );

      expect(frame.playing).toBe(playing);
      expect(frame.tick).toBe(tick);
      expect(frame.exited).toBe(exited);
      expect(frame.removed).toBe(removed);
      expect(frame.digest).toBe(
        Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join(""),
      );
      expect(frame.agents).toEqual(Uint16Array.from(agents));
    }
  });

  it("only ever throws ProtocolError on arbitrary bytes", () => {
    const next = xorshift(7);
    for (let iteration = 0; iteration < 2000; iteration++) {
      const length = next() % 80;
      const bytes = Uint8Array.from({ length }, () => next() & 0xff);
      if (length >= 2 && iteration % 2 === 0) {
        bytes[0] = 0x46;
        bytes[1] = 0x46;
      }
      try {
        const frame = decodeFrame(bytes.buffer);
        expect(frame.agents.length % 2).toBe(0);
      } catch (error) {
        expect(error).toBeInstanceOf(ProtocolError);
      }
    }
  });
});

describe("parseServerText", () => {
  it("accepts a welcome message", () => {
    const message = parseServerText(
      JSON.stringify({
        t: "welcome",
        v: 1,
        width: 16,
        height: 32,
        seed: 7,
        tick: 0,
        limits: { max_message_bytes: 65536, max_edit_cells: 4096 },
      }),
    );
    expect(message).toMatchObject({ t: "welcome", width: 16, height: 32, seed: 7, tick: 0 });
  });

  it("accepts grid and error messages", () => {
    expect(
      parseServerText(JSON.stringify({ t: "grid", width: 16, height: 16, cells: "", field: "" })),
    ).toEqual({ t: "grid", width: 16, height: 16, cells: "", field: "" });
    expect(
      parseServerText(JSON.stringify({ t: "error", code: "bad_message", detail: "no" })),
    ).toEqual({ t: "error", code: "bad_message", detail: "no" });
  });

  it("rejects malformed messages with bad_message", () => {
    const rejected = [
      "not json",
      "[]",
      "null",
      JSON.stringify({ t: "unknown" }),
      JSON.stringify({ v: 1 }),
      JSON.stringify({ t: "welcome", v: 2, width: 16, height: 16, seed: 1, tick: 0, limits: {} }),
      JSON.stringify({ t: "welcome", v: 1, width: 15, height: 16, seed: 1, tick: 0, limits: {} }),
      JSON.stringify({ t: "welcome", v: 1, width: 16, height: 16, seed: -1, tick: 0, limits: {} }),
      JSON.stringify({ t: "welcome", v: 1, width: 16, height: 16, seed: 1, tick: 0, limits: [] }),
      JSON.stringify({
        t: "welcome",
        v: 1,
        width: 16,
        height: 16,
        seed: 1,
        tick: 0,
        limits: { a: "x" },
      }),
      JSON.stringify({ t: "grid", width: 16, height: 16, cells: "", field: 3 }),
      JSON.stringify({ t: "grid", width: 300, height: 16, cells: "", field: "" }),
      JSON.stringify({ t: "error", code: 1, detail: "no" }),
    ];
    for (const text of rejected) {
      expect(thrownCode(() => parseServerText(text)), text).toBe("bad_message");
    }
  });

  it("only ever throws ProtocolError on arbitrary text", () => {
    const alphabet = '{}[]",:0123456789.-truewlcomegdiesn \\';
    const next = xorshift(99);
    for (let iteration = 0; iteration < 2000; iteration++) {
      const length = next() % 120;
      let text = "";
      for (let i = 0; i < length; i++) {
        text += alphabet.charAt(next() % alphabet.length);
      }
      try {
        parseServerText(text);
      } catch (error) {
        expect(error).toBeInstanceOf(ProtocolError);
      }
    }
  });
});

describe("decodeGrid", () => {
  it("decodes cells and little-endian field values", () => {
    const msg: GridMessage = {
      t: "grid",
      width: 2,
      height: 2,
      cells: toBase64([0, 1, 2, 0]),
      field: toBase64([0x34, 0x12, 0xff, 0xff, 0x00, 0x00, 0x01, 0x00]),
    };
    const grid = decodeGrid(msg);
    expect(grid.width).toBe(2);
    expect(grid.height).toBe(2);
    expect(grid.cells).toEqual(Uint8Array.from([0, 1, 2, 0]));
    expect(grid.field).toEqual(Uint16Array.from([0x1234, 0xffff, 0, 1]));
  });

  it("rejects a cell payload of the wrong size", () => {
    const msg: GridMessage = {
      t: "grid",
      width: 2,
      height: 2,
      cells: toBase64([0, 0, 0]),
      field: toBase64([0, 0, 0, 0, 0, 0, 0, 0]),
    };
    expect(thrownCode(() => decodeGrid(msg))).toBe("bad_grid");
  });

  it("rejects a field payload of the wrong size", () => {
    const msg: GridMessage = {
      t: "grid",
      width: 2,
      height: 1,
      cells: toBase64([0, 0]),
      field: toBase64([0, 0, 0]),
    };
    expect(thrownCode(() => decodeGrid(msg))).toBe("bad_grid");
  });

  it("rejects payloads that are not base64", () => {
    const msg: GridMessage = { t: "grid", width: 1, height: 1, cells: "@@@", field: "AA==" };
    expect(thrownCode(() => decodeGrid(msg))).toBe("bad_grid");
  });
});

describe("encoders", () => {
  it("encodes an edit with its cells", () => {
    expect(JSON.parse(encodeEdit("wall", [[1, 2], [255, 0]]))).toEqual({
      t: "edit",
      kind: "wall",
      cells: [
        [1, 2],
        [255, 0],
      ],
    });
  });

  it("accepts an empty edit and an edit at the cell limit", () => {
    expect(JSON.parse(encodeEdit("erase", []))).toEqual({ t: "edit", kind: "erase", cells: [] });
    const full = Array.from({ length: 4096 }, (_, i): [number, number] => [i % 256, 0]);
    const wire = JSON.parse(encodeEdit("spawn", full)) as { cells: unknown[] };
    expect(wire.cells).toHaveLength(4096);
  });

  it("rejects an edit above the cell limit or with coordinates outside [0, 255]", () => {
    const tooMany = Array.from({ length: 4097 }, (): [number, number] => [0, 0]);
    expect(thrownCode(() => encodeEdit("wall", tooMany))).toBeInstanceOf(RangeError);
    expect(() => encodeEdit("exit", [[256, 0]])).toThrow(RangeError);
    expect(() => encodeEdit("exit", [[0, -1]])).toThrow(RangeError);
    expect(() => encodeEdit("exit", [[1.5, 0]])).toThrow(RangeError);
  });

  it("encodes control and speed messages", () => {
    expect(JSON.parse(encodeControl("step"))).toEqual({ t: "control", action: "step" });
    expect(JSON.parse(encodeSpeed(60))).toEqual({ t: "speed", tps: 60 });
    expect(JSON.parse(encodeSpeed(1))).toEqual({ t: "speed", tps: 1 });
  });

  it("rejects speeds outside [1, 60] and non-integers", () => {
    for (const tps of [0, 61, 1.5, Number.NaN]) {
      expect(() => encodeSpeed(tps), String(tps)).toThrow(RangeError);
    }
  });

  it("encodes a reset with the bounds of the server", () => {
    const params = { seed: 0xffff_ffff, width: 16, height: 16, agents: 256, mu: 0.9, ks: 0 };
    expect(JSON.parse(encodeReset(params))).toEqual({ t: "reset", ...params });
  });

  it("rejects reset parameters outside the server bounds", () => {
    const base = { seed: 7, width: 16, height: 16, agents: 10, mu: 0.3, ks: 2 };
    const invalid = [
      { ...base, seed: 2 ** 32 },
      { ...base, seed: -1 },
      { ...base, width: 15 },
      { ...base, height: 257 },
      { ...base, agents: 257 },
      { ...base, agents: 10_001 },
      { ...base, mu: 0.9000001 },
      { ...base, mu: Number.NaN },
      { ...base, ks: 10.5 },
      { ...base, ks: Number.POSITIVE_INFINITY },
    ];
    for (const params of invalid) {
      expect(() => encodeReset(params), JSON.stringify(params)).toThrow(RangeError);
    }
  });
});
