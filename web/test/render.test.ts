import { describe, expect, it } from "vitest";

import { CELL_EMPTY, CELL_EXIT, CELL_WALL, FIELD_UNREACHABLE } from "../src/protocol";
import { type PixelTarget, paintScene, rampColor, type Scene } from "../src/render";

const WALL = [40, 44, 52, 255];
const EXIT = [80, 200, 120, 255];
const UNREACHABLE = [16, 18, 22, 255];
const AGENT = [255, 90, 90, 255];

function pixelOf(target: PixelTarget, x: number, y: number): number[] {
  const offset = (y * target.width + x) * 4;
  return Array.from(target.data.subarray(offset, offset + 4));
}

function blankTarget(width: number, height: number): PixelTarget {
  return { width, height, data: new Uint8ClampedArray(width * height * 4).fill(9) };
}

describe("rampColor", () => {
  it("returns the cool and hot ends and the middle stop at the extremes", () => {
    expect(rampColor(0)).toEqual([68, 1, 84]);
    expect(rampColor(0.5)).toEqual([33, 145, 140]);
    expect(rampColor(1)).toEqual([253, 231, 37]);
  });

  it("clamps values outside [0, 1] and treats NaN as the cool end", () => {
    expect(rampColor(-1)).toEqual(rampColor(0));
    expect(rampColor(Number.NEGATIVE_INFINITY)).toEqual(rampColor(0));
    expect(rampColor(2)).toEqual(rampColor(1));
    expect(rampColor(Number.POSITIVE_INFINITY)).toEqual(rampColor(1));
    expect(rampColor(Number.NaN)).toEqual(rampColor(0));
  });

  it("always returns integer channels in [0, 255]", () => {
    for (let step = 0; step <= 1000; step++) {
      const colour = rampColor(step / 1000);
      for (const channel of colour) {
        expect(Number.isInteger(channel)).toBe(true);
        expect(channel).toBeGreaterThanOrEqual(0);
        expect(channel).toBeLessThanOrEqual(255);
      }
    }
  });
});

describe("paintScene", () => {
  // 3 × 2 grid: a wall, an exit, an empty cell on a field of 4, an unreachable empty cell,
  // and an empty cell at the largest field value 8.
  const scene: Scene = {
    width: 3,
    height: 2,
    cells: Uint8Array.from([CELL_WALL, CELL_EMPTY, CELL_EXIT, CELL_EMPTY, CELL_EMPTY, CELL_EMPTY]),
    field: Uint16Array.from([FIELD_UNREACHABLE, 4, 0, FIELD_UNREACHABLE, 2, 8]),
    agents: Uint16Array.from([0, 1, 1, 0, 2, 0]),
  };

  it("paints each cell at one pixel with its colour", () => {
    const target = blankTarget(3, 2);
    paintScene(target, { ...scene, agents: new Uint16Array(0) });

    expect(pixelOf(target, 0, 0)).toEqual(WALL);
    expect(pixelOf(target, 2, 0)).toEqual(EXIT);
    expect(pixelOf(target, 0, 1)).toEqual(UNREACHABLE);
    expect(pixelOf(target, 1, 0)).toEqual([...rampColor(0.5), 255]);
    expect(pixelOf(target, 2, 1)).toEqual([...rampColor(1), 255]);
    expect(pixelOf(target, 1, 1)).toEqual([...rampColor(0.25), 255]);
  });

  it("draws agents on top and ignores positions outside the grid", () => {
    const target = blankTarget(3, 2);
    paintScene(target, { ...scene, agents: Uint16Array.from([2, 0, 3, 1, 0, 9]) });

    expect(pixelOf(target, 2, 0)).toEqual(AGENT);
    expect(pixelOf(target, 0, 1)).toEqual(UNREACHABLE);
  });

  it("paints every cell as the zero end of the ramp when no reachable value is above zero", () => {
    const target = blankTarget(2, 1);
    paintScene(target, {
      width: 2,
      height: 1,
      cells: Uint8Array.from([CELL_EMPTY, CELL_EMPTY]),
      field: Uint16Array.from([0, 0]),
      agents: new Uint16Array(0),
    });
    expect(pixelOf(target, 0, 0)).toEqual([...rampColor(0), 255]);
    expect(pixelOf(target, 1, 0)).toEqual([...rampColor(0), 255]);
  });

  it("colours reachable empty cells with one flat colour when the heatmap is off", () => {
    const target = blankTarget(3, 2);
    paintScene(target, { ...scene, agents: new Uint16Array(0) }, { heatmap: false });

    const flat = [30, 35, 42, 255];
    expect(pixelOf(target, 1, 0)).toEqual(flat);
    expect(pixelOf(target, 2, 1)).toEqual(flat);
    expect(pixelOf(target, 1, 1)).toEqual(flat);
    expect(pixelOf(target, 0, 0)).toEqual(WALL);
    expect(pixelOf(target, 2, 0)).toEqual(EXIT);
    expect(pixelOf(target, 0, 1)).toEqual(UNREACHABLE);
  });

  it("keeps agents visible when the heatmap is off", () => {
    const target = blankTarget(3, 2);
    paintScene(target, { ...scene, agents: Uint16Array.from([1, 0]) }, { heatmap: false });
    expect(pixelOf(target, 1, 0)).toEqual(AGENT);
  });

  it("rejects an image whose size differs from the scene", () => {
    expect(() => { paintScene(blankTarget(2, 2), scene); }).toThrow(RangeError);
  });

  it("rejects scene arrays whose length differs from the scene size", () => {
    const short: Scene = { ...scene, cells: Uint8Array.from([CELL_EMPTY]) };
    expect(() => { paintScene(blankTarget(3, 2), short); }).toThrow(RangeError);
  });
});
