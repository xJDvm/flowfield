import { type Cell, LIMITS } from "./protocol";

/** Largest brush radius, in cells, offered by the toolbar and accepted by {@link brush}. */
export const MAX_BRUSH_RADIUS = 8;

/**
 * Lists the cells of the straight line from `a` to `b` using Bresenham's algorithm.
 *
 * Both endpoints are included and the cells are ordered from `a` to `b`. Consecutive cells are
 * adjacent in the 8-neighbourhood, and a line with equal endpoints yields that single cell.
 *
 * @param a First endpoint, as integer cell coordinates in `[0, 255]`.
 * @param b Second endpoint, as integer cell coordinates in `[0, 255]`.
 * @returns `max(|dx|, |dy|) + 1` cells from `a` to `b`.
 * @throws {RangeError} If a coordinate is not an integer in `[0, 255]`.
 */
export function lineCells(a: Cell, b: Cell): Cell[] {
  assertCell(a);
  assertCell(b);
  const [x1, y1] = b;
  const dx = Math.abs(x1 - a[0]);
  const dy = -Math.abs(y1 - a[1]);
  const sx = a[0] < x1 ? 1 : -1;
  const sy = a[1] < y1 ? 1 : -1;

  const cells: Cell[] = [];
  let x = a[0];
  let y = a[1];
  let error = dx + dy;
  for (;;) {
    cells.push([x, y]);
    if (x === x1 && y === y1) return cells;
    const doubled = 2 * error;
    if (doubled >= dy) {
      error += dy;
      x += sx;
    }
    if (doubled <= dx) {
      error += dx;
      y += sy;
    }
  }
}

/**
 * Expands cells with a disc-shaped brush, keeping only the cells inside a `width × height` grid.
 *
 * Each input cell contributes every cell whose offset `(dx, dy)` satisfies `dx² + dy² ≤ radius²`.
 * Cells outside the grid are dropped rather than moved to its border, so strokes along an edge
 * do not pile up there. The result has no duplicates and keeps the order of first occurrence.
 *
 * @param cells Cells the stroke passes through.
 * @param radius Brush radius in cells, an integer in `[0, MAX_BRUSH_RADIUS]`; `0` is one cell.
 * @param width Grid width, an integer in `[16, 256]`.
 * @param height Grid height, an integer in `[16, 256]`.
 * @returns The distinct in-grid cells covered by the brush, in first-occurrence order.
 * @throws {RangeError} If `radius`, `width` or `height` is out of range.
 */
export function brush(
  cells: readonly Cell[],
  radius: number,
  width: number,
  height: number,
): Cell[] {
  assertInt(radius, 0, MAX_BRUSH_RADIUS, "radius");
  assertInt(width, LIMITS.side.min, LIMITS.side.max, "width");
  assertInt(height, LIMITS.side.min, LIMITS.side.max, "height");
  const offsets = discOffsets(radius);

  const seen = new Set<number>();
  const covered: Cell[] = [];
  for (const [cx, cy] of cells) {
    for (const [dx, dy] of offsets) {
      const x = cx + dx;
      const y = cy + dy;
      if (x < 0 || y < 0 || x >= width || y >= height) continue;
      const key = y * width + x;
      if (seen.has(key)) continue;
      seen.add(key);
      covered.push([x, y]);
    }
  }
  return covered;
}

/**
 * Maps a pointer position to the grid cell it covers.
 *
 * The position is relative to the top-left corner of the canvas drawing area, in CSS pixels, and
 * the displayed size is the CSS size of that area. The grid is scaled to the display with no
 * smoothing, so each cell covers an equal rectangle of the display.
 *
 * @param px Horizontal position in CSS pixels.
 * @param py Vertical position in CSS pixels.
 * @param displayWidth CSS width of the drawing area.
 * @param displayHeight CSS height of the drawing area.
 * @param width Grid width in cells.
 * @param height Grid height in cells.
 * @returns The cell under the position, or `undefined` if it lies outside the drawing area or any
 *   argument is not finite.
 */
export function cellAt(
  px: number,
  py: number,
  displayWidth: number,
  displayHeight: number,
  width: number,
  height: number,
): Cell | undefined {
  if (!(px >= 0 && py >= 0 && px < displayWidth && py < displayHeight)) return undefined;
  const x = Math.min(width - 1, Math.floor((px * width) / displayWidth));
  const y = Math.min(height - 1, Math.floor((py * height) / displayHeight));
  return [x, y];
}

/**
 * Splits cells into consecutive groups that each fit in one `edit` message.
 *
 * @param cells The cells to send, in order.
 * @param maxSize Largest group size, a positive integer; defaults to the server's limit.
 * @returns Non-empty groups in order that together contain every cell exactly once.
 * @throws {RangeError} If `maxSize` is not a positive safe integer.
 */
export function chunkCells(cells: readonly Cell[], maxSize: number = LIMITS.editCells.max): Cell[][] {
  assertInt(maxSize, 1, Number.MAX_SAFE_INTEGER, "maxSize");
  const groups: Cell[][] = [];
  for (let start = 0; start < cells.length; start += maxSize) {
    groups.push(cells.slice(start, start + maxSize));
  }
  return groups;
}

/** Offsets of the disc of the given radius, in row-major order. */
function discOffsets(radius: number): Cell[] {
  const offsets: Cell[] = [];
  for (let dy = -radius; dy <= radius; dy++) {
    for (let dx = -radius; dx <= radius; dx++) {
      if (dx * dx + dy * dy <= radius * radius) offsets.push([dx, dy]);
    }
  }
  return offsets;
}

function assertCell(cell: Cell): void {
  assertInt(cell[0], 0, LIMITS.side.max - 1, "cell x");
  assertInt(cell[1], 0, LIMITS.side.max - 1, "cell y");
}

function assertInt(value: number, min: number, max: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    throw new RangeError(`${name} must be an integer in [${min}, ${max}]`);
  }
}
