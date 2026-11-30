import { describe, expect, it } from "vitest";

import {
  EMPTY_STREAM_STATS,
  FLOW_WINDOW_TICKS,
  flowInWindow,
  observeFrame,
  RECONNECT_MAX_MS,
  reconnectDelay,
  type StreamStats,
} from "../src/stats";

/** Feeds frames with the given ticks and cumulative exit counts, in order. */
function observeAll(
  frames: readonly { tick: number; exited: number }[],
  start: StreamStats = EMPTY_STREAM_STATS,
): StreamStats {
  return frames.reduce(observeFrame, start);
}

/** Deterministic xorshift32 generator returning values in `[0, 1)`, so properties are repeatable. */
function generator(seed: number): () => number {
  let state = seed >>> 0 || 1;
  return () => {
    state ^= state << 13;
    state >>>= 0;
    state ^= state >>> 17;
    state ^= state << 5;
    state >>>= 0;
    return state / 2 ** 32;
  };
}

describe("reconnectDelay", () => {
  it("starts at 0.5 s, doubles and is capped at 8 s", () => {
    expect([0, 1, 2, 3, 4, 5].map(reconnectDelay)).toEqual([500, 1000, 2000, 4000, 8000, 8000]);
  });

  it("never decreases and never exceeds the cap, even for very large attempts", () => {
    let previous = 0;
    for (let attempt = 0; attempt <= 2000; attempt++) {
      const delay = reconnectDelay(attempt);
      expect(delay).toBeGreaterThanOrEqual(previous);
      expect(delay).toBeLessThanOrEqual(RECONNECT_MAX_MS);
      previous = delay;
    }
    expect(reconnectDelay(Number.MAX_SAFE_INTEGER)).toBe(RECONNECT_MAX_MS);
  });

  it("rejects negative, fractional and unsafe attempt numbers", () => {
    for (const attempt of [-1, 0.5, Number.NaN, Number.POSITIVE_INFINITY, 2 ** 53]) {
      expect(() => reconnectDelay(attempt)).toThrow(RangeError);
    }
  });
});

describe("observeFrame", () => {
  it("counts no drops for consecutive ticks", () => {
    const stats = observeAll([
      { tick: 1, exited: 0 },
      { tick: 2, exited: 0 },
      { tick: 3, exited: 1 },
    ]);
    expect(stats.dropped).toBe(0);
    expect(stats.samples.map((sample) => sample.tick)).toEqual([1, 2, 3]);
  });

  it("counts the ticks skipped between two frames as dropped", () => {
    const stats = observeAll([
      { tick: 1, exited: 0 },
      { tick: 4, exited: 0 },
      { tick: 100, exited: 0 },
    ]);
    expect(stats.dropped).toBe(2 + 95);
  });

  it("ignores a repeated tick without changing the statistics", () => {
    const stats = observeAll([{ tick: 5, exited: 2 }]);
    expect(observeFrame(stats, { tick: 5, exited: 2 })).toBe(stats);
  });

  it("starts a new history when the tick goes back, keeping the drop count", () => {
    const before = observeAll([
      { tick: 1, exited: 0 },
      { tick: 4, exited: 3 },
    ]);
    const after = observeFrame(before, { tick: 0, exited: 0 });
    expect(after.samples).toEqual([{ tick: 0, exited: 0 }]);
    expect(after.dropped).toBe(before.dropped);
  });

  it("does not modify the statistics it is given", () => {
    const before = observeAll([{ tick: 1, exited: 0 }]);
    const snapshot = JSON.stringify(before);
    observeFrame(before, { tick: 9, exited: 4 });
    expect(JSON.stringify(before)).toBe(snapshot);
  });

  it("keeps the history bounded by the flow window over long runs", () => {
    let stats = EMPTY_STREAM_STATS;
    for (let tick = 1; tick <= 5000; tick++) {
      stats = observeFrame(stats, { tick, exited: tick });
      expect(stats.samples.length).toBeLessThanOrEqual(FLOW_WINDOW_TICKS + 1);
    }
  });
});

describe("flowInWindow", () => {
  it("is zero before any frame", () => {
    expect(flowInWindow(EMPTY_STREAM_STATS)).toBe(0);
  });

  it("is zero for a single frame", () => {
    expect(flowInWindow(observeAll([{ tick: 7, exited: 3 }]))).toBe(0);
  });

  it("counts every exit since the first frame while the history is shorter than the window", () => {
    const frames = Array.from({ length: 10 }, (_, index) => ({ tick: index + 1, exited: index }));
    expect(flowInWindow(observeAll(frames))).toBe(9);
  });

  it("equals the exits of the last 60 ticks for every tick of a random run", () => {
    const random = generator(0x9e3779b9);
    const exitsPerTick: number[] = [];
    let exited = 0;
    for (let tick = 1; tick <= 400; tick++) {
      exited += Math.floor(random() * 4);
      exitsPerTick.push(exited);
    }

    let stats = EMPTY_STREAM_STATS;
    for (let tick = 1; tick <= 400; tick++) {
      stats = observeFrame(stats, { tick, exited: exitsPerTick[tick - 1] ?? 0 });
      if (tick > FLOW_WINDOW_TICKS) {
        const expected = (exitsPerTick[tick - 1] ?? 0) - (exitsPerTick[tick - 1 - FLOW_WINDOW_TICKS] ?? 0);
        expect(flowInWindow(stats)).toBe(expected);
      }
    }
  });

  it("is never negative when exit counts are non-decreasing and frames are dropped", () => {
    const random = generator(42);
    let stats = EMPTY_STREAM_STATS;
    let tick = 0;
    let exited = 0;
    for (let step = 0; step < 500; step++) {
      tick += 1 + Math.floor(random() * 5);
      exited += Math.floor(random() * 3);
      stats = observeFrame(stats, { tick, exited });
      expect(flowInWindow(stats)).toBeGreaterThanOrEqual(0);
    }
  });

  it("restarts from zero after the simulation is reset", () => {
    const running = observeAll([
      { tick: 1, exited: 0 },
      { tick: 90, exited: 40 },
    ]);
    expect(flowInWindow(running)).toBe(40);
    expect(flowInWindow(observeFrame(running, { tick: 0, exited: 0 }))).toBe(0);
  });
});
