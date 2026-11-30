import { describe, expect, it } from "vitest";

import { type Cell, LIMITS } from "../src/protocol";
import { brush, cellAt, chunkCells, lineCells, MAX_BRUSH_RADIUS } from "../src/tools";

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

/** A random integer in `[0, bound)` drawn from `next`. */
function below(next: () => number, bound: number): number {
  return next() % bound;
}

describe("lineCells", () => {
  it("returns a single cell for a point", () => {
    expect(lineCells([5, 7], [5, 7])).toEqual([[5, 7]]);
    expect(lineCells([0, 0], [0, 0])).toEqual([[0, 0]]);
  });

  it("walks a horizontal line in both directions, endpoints included", () => {
    expect(lineCells([2, 4], [6, 4])).toEqual([
      [2, 4],
      [3, 4],
      [4, 4],
      [5, 4],
      [6, 4],
    ]);
    expect(lineCells([6, 4], [2, 4])).toEqual([
      [6, 4],
      [5, 4],
      [4, 4],
      [3, 4],
      [2, 4],
    ]);
  });

  it("walks a vertical line in both directions, endpoints included", () => {
    expect(lineCells([3, 1], [3, 4])).toEqual([
      [3, 1],
      [3, 2],
      [3, 3],
      [3, 4],
    ]);
    expect(lineCells([3, 4], [3, 1])).toEqual([
      [3, 4],
      [3, 3],
      [3, 2],
      [3, 1],
    ]);
  });

  it("walks an exact diagonal in every quadrant", () => {
    expect(lineCells([1, 1], [4, 4])).toEqual([
      [1, 1],
      [2, 2],
      [3, 3],
      [4, 4],
    ]);
    expect(lineCells([4, 1], [1, 4])).toEqual([
      [4, 1],
      [3, 2],
      [2, 3],
      [1, 4],
    ]);
  });

  it("walks a shallow line, stepping x every cell and y at most once", () => {
    expect(lineCells([0, 0], [6, 2])).toEqual([
      [0, 0],
      [1, 0],
      [2, 1],
      [3, 1],
      [4, 1],
      [5, 2],
      [6, 2],
    ]);
    expect(lineCells([0, 0], [6, 2])).toHaveLength(7);
  });

  it("walks a steep line, stepping y every cell and x at most once", () => {
    expect(lineCells([0, 0], [2, 6])).toEqual([
      [0, 0],
      [0, 1],
      [1, 2],
      [1, 3],
      [1, 4],
      [2, 5],
      [2, 6],
    ]);
    expect(lineCells([2, 6], [0, 0])).toHaveLength(7);
  });

  it("handles a line that touches the far grid corner", () => {
    const cells = lineCells([0, 0], [255, 255]);
    expect(cells).toHaveLength(256);
    expect(cells[255]).toEqual([255, 255]);
  });

  it("produces connected cells whose count is the Chebyshev length plus one (fuzz)", () => {
    const next = xorshift(0x9e3779b9);
    for (let trial = 0; trial < 2000; trial++) {
      const a: Cell = [below(next, 256), below(next, 256)];
      const b: Cell = [below(next, 256), below(next, 256)];
      const cells = lineCells(a, b);
      const steps = Math.max(Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]));

      expect(cells).toHaveLength(steps + 1);
      expect(cells[0]).toEqual(a);
      expect(cells[cells.length - 1]).toEqual(b);
      for (let i = 1; i < cells.length; i++) {
        const prev = cells[i - 1];
        const cur = cells[i];
        if (prev === undefined || cur === undefined) throw new Error("hole in line");
        expect(Math.abs(cur[0] - prev[0])).toBeLessThanOrEqual(1);
        expect(Math.abs(cur[1] - prev[1])).toBeLessThanOrEqual(1);
        expect(cur).not.toEqual(prev);
      }
    }
  });

  it("rejects coordinates outside the protocol range", () => {
    expect(() => lineCells([-1, 0], [0, 0])).toThrow(RangeError);
    expect(() => lineCells([0, 0], [0, LIMITS.side.max])).toThrow(RangeError);
    expect(() => lineCells([0.5, 0], [0, 0])).toThrow(RangeError);
    expect(() => lineCells([Number.NaN, 0], [0, 0])).toThrow(RangeError);
  });
});

describe("brush", () => {
  it("returns the input cells unchanged for radius 0", () => {
    expect(brush([[3, 4], [5, 6]], 0, 16, 16)).toEqual([
      [3, 4],
      [5, 6],
    ]);
  });

  it("drops cells outside the grid instead of moving them to the border", () => {
    expect(brush([[-1, 0], [16, 3], [2, -5], [15, 15]], 0, 16, 16)).toEqual([[15, 15]]);
  });

  it("crops a disc at each edge of the grid", () => {
    const top = brush([[0, 0]], 2, 16, 16);
    expect(top.every(([x, y]) => x >= 0 && y >= 0)).toBe(true);
    expect(top).toEqual([
      [0, 0],
      [1, 0],
      [2, 0],
      [0, 1],
      [1, 1],
      [0, 2],
    ]);

    const corner = brush([[15, 15]], 1, 16, 16);
    expect(corner).toEqual([
      [15, 14],
      [14, 15],
      [15, 15],
    ]);
  });

  it("returns nothing when every covered cell is outside the grid", () => {
    expect(brush([[-10, -10]], 2, 16, 16)).toEqual([]);
    expect(brush([], 3, 16, 16)).toEqual([]);
  });

  it("deduplicates cells shared by neighbouring input cells, keeping first occurrence", () => {
    const covered = brush(
      [
        [4, 4],
        [5, 4],
      ],
      1,
      16,
      16,
    );
    const keys = covered.map(([x, y]) => `${x},${y}`);
    expect(new Set(keys).size).toBe(keys.length);
    // Two plus-shaped discs of five cells that share (4, 4) and (5, 4).
    expect(covered).toHaveLength(8);
    expect(covered.slice(0, 5)).toEqual([
      [4, 3],
      [3, 4],
      [4, 4],
      [5, 4],
      [4, 5],
    ]);
  });

  it("covers a disc whose cell count matches the lattice points within the radius", () => {
    expect(brush([[8, 8]], 1, 16, 16)).toHaveLength(5);
    expect(brush([[8, 8]], 2, 16, 16)).toHaveLength(13);
    expect(brush([[8, 8]], 3, 16, 16)).toHaveLength(29);
  });

  it("keeps every output cell inside the grid with no duplicates (fuzz)", () => {
    const next = xorshift(0x2545f491);
    for (let trial = 0; trial < 500; trial++) {
      const width = LIMITS.side.min + below(next, LIMITS.side.max - LIMITS.side.min + 1);
      const height = LIMITS.side.min + below(next, LIMITS.side.max - LIMITS.side.min + 1);
      const radius = below(next, MAX_BRUSH_RADIUS + 1);
      const input: Cell[] = [];
      for (let i = below(next, 20); i > 0; i--) {
        input.push([below(next, LIMITS.side.max) - 8, below(next, LIMITS.side.max) - 8]);
      }
      const covered = brush(input, radius, width, height);
      const keys = new Set<number>();
      for (const [x, y] of covered) {
        expect(x).toBeGreaterThanOrEqual(0);
        expect(y).toBeGreaterThanOrEqual(0);
        expect(x).toBeLessThan(width);
        expect(y).toBeLessThan(height);
        keys.add(y * width + x);
      }
      expect(keys.size).toBe(covered.length);
    }
  });

  it("rejects an out-of-range radius or grid size", () => {
    expect(() => brush([[0, 0]], -1, 16, 16)).toThrow(RangeError);
    expect(() => brush([[0, 0]], MAX_BRUSH_RADIUS + 1, 16, 16)).toThrow(RangeError);
    expect(() => brush([[0, 0]], 1.5, 16, 16)).toThrow(RangeError);
    expect(() => brush([[0, 0]], 1, 15, 16)).toThrow(RangeError);
    expect(() => brush([[0, 0]], 1, 16, 257)).toThrow(RangeError);
  });
});

describe("cellAt", () => {
  it("maps the display to cells with one cell per 32 CSS pixels on a 16-cell grid", () => {
    expect(cellAt(0, 0, 512, 512, 16, 16)).toEqual([0, 0]);
    expect(cellAt(31.9, 31.9, 512, 512, 16, 16)).toEqual([0, 0]);
    expect(cellAt(32, 32, 512, 512, 16, 16)).toEqual([1, 1]);
    expect(cellAt(511.5, 511.5, 512, 512, 16, 16)).toEqual([15, 15]);
  });

  it("maps non-square grids on non-square displays", () => {
    expect(cellAt(100, 30, 200, 60, 20, 10)).toEqual([10, 5]);
  });

  it("returns undefined outside the drawing area", () => {
    expect(cellAt(-0.1, 0, 512, 512, 16, 16)).toBeUndefined();
    expect(cellAt(0, -1, 512, 512, 16, 16)).toBeUndefined();
    expect(cellAt(512, 0, 512, 512, 16, 16)).toBeUndefined();
    expect(cellAt(0, 512, 512, 512, 16, 16)).toBeUndefined();
  });

  it("returns undefined for non-finite positions", () => {
    expect(cellAt(Number.NaN, 0, 512, 512, 16, 16)).toBeUndefined();
    expect(cellAt(0, Number.POSITIVE_INFINITY, 512, 512, 16, 16)).toBeUndefined();
  });
});

describe("chunkCells", () => {
  it("returns no groups for no cells", () => {
    expect(chunkCells([])).toEqual([]);
  });

  it("keeps a list within the limit in one group", () => {
    const cells: Cell[] = [
      [1, 1],
      [2, 2],
    ];
    expect(chunkCells(cells)).toEqual([cells]);
  });

  it("splits a list above the limit into groups of at most 4096 cells, in order", () => {
    const cells: Cell[] = [];
    for (let i = 0; i < 4096 * 2 + 1; i++) cells.push([i % 256, Math.floor(i / 256) % 256]);
    const groups = chunkCells(cells);
    expect(groups.map((group) => group.length)).toEqual([4096, 4096, 1]);
    expect(groups.flat()).toEqual(cells);
  });

  it("splits by a custom size and rejects invalid sizes", () => {
    expect(
      chunkCells(
        [
          [0, 0],
          [1, 0],
          [2, 0],
        ],
        2,
      ),
    ).toEqual([[[0, 0], [1, 0]], [[2, 0]]]);
    expect(() => chunkCells([], 0)).toThrow(RangeError);
    expect(() => chunkCells([], 1.5)).toThrow(RangeError);
  });
});
