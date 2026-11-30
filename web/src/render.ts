import { CELL_EXIT, CELL_WALL, FIELD_UNREACHABLE } from "./protocol";

/** An RGB colour, each channel an integer in `[0, 255]`. */
export type Rgb = readonly [red: number, green: number, blue: number];

/** An RGBA pixel buffer, such as the one of an `ImageData`. */
export interface PixelTarget {
  readonly width: number;
  readonly height: number;
  /** RGBA bytes, row-major, four per pixel. */
  readonly data: Uint8ClampedArray;
}

/** A grid snapshot to paint: terrain, floor field and agent positions. */
export interface Scene {
  readonly width: number;
  readonly height: number;
  /** Row-major cell kinds, `width × height` values. */
  readonly cells: Uint8Array;
  /** Row-major floor field values, `width × height` values. */
  readonly field: Uint16Array;
  /** Agent positions interleaved as `x0, y0, x1, y1, ...`. */
  readonly agents: Uint16Array;
}

const RAMP_LOW: Rgb = [68, 1, 84];
const RAMP_MID: Rgb = [33, 145, 140];
const RAMP_HIGH: Rgb = [253, 231, 37];
const WALL_COLOUR: Rgb = [40, 44, 52];
const EXIT_COLOUR: Rgb = [80, 200, 120];
const UNREACHABLE_COLOUR: Rgb = [16, 18, 22];
const EMPTY_COLOUR: Rgb = [30, 35, 42];
const AGENT_COLOUR: Rgb = [255, 90, 90];

/** Display options of {@link paintScene}. */
export interface PaintOptions {
  /**
   * Whether reachable empty cells are coloured by their floor field (`true`) or all share one
   * flat colour (`false`).
   */
  readonly heatmap: boolean;
}

const DEFAULT_PAINT: PaintOptions = { heatmap: true };

/**
 * Maps a normalised value to the heatmap colour ramp, a piecewise-linear path through three
 * stops. Values below 0 are treated as 0, values above 1 as 1, and NaN as 0.
 *
 * @param t Position on the ramp, `0` for the coolest colour and `1` for the hottest.
 * @returns The colour at `t`.
 */
export function rampColor(t: number): Rgb {
  const u = Number.isNaN(t) ? 0 : Math.min(1, Math.max(0, t));
  return u < 0.5 ? mix(RAMP_LOW, RAMP_MID, u * 2) : mix(RAMP_MID, RAMP_HIGH, u * 2 - 1);
}

/**
 * Paints a scene into `image` at one pixel per cell.
 *
 * Walls and exits have fixed colours, unreachable cells are dark, and reachable empty cells are
 * coloured by their floor field normalised by the largest reachable value, or by one flat colour
 * when the heatmap is off. Agents are drawn on top; agent positions outside the grid are ignored.
 *
 * @param image Target of the same size as the scene; its pixels are overwritten.
 * @param scene The snapshot to paint.
 * @param options Display options; the heatmap is on by default.
 * @throws {RangeError} If `image` or a scene array does not match `width × height`.
 */
export function paintScene(
  image: PixelTarget,
  scene: Scene,
  options: PaintOptions = DEFAULT_PAINT,
): void {
  const { width, height } = scene;
  const cellCount = width * height;
  if (image.width !== width || image.height !== height) {
    throw new RangeError("image size does not match the scene");
  }
  if (scene.cells.length !== cellCount || scene.field.length !== cellCount) {
    throw new RangeError("scene arrays do not match the scene size");
  }

  let largest = 0;
  for (const value of scene.field) {
    if (value !== FIELD_UNREACHABLE && value > largest) largest = value;
  }

  const pixels = image.data;
  for (let index = 0; index < cellCount; index++) {
    const colour = cellColour(
      scene.cells[index] ?? 0,
      scene.field[index] ?? 0,
      largest,
      options.heatmap,
    );
    writePixel(pixels, index, colour);
  }
  for (let agent = 0; agent + 1 < scene.agents.length; agent += 2) {
    const x = scene.agents[agent] ?? 0;
    const y = scene.agents[agent + 1] ?? 0;
    if (x < width && y < height) writePixel(pixels, y * width + x, AGENT_COLOUR);
  }
}

function cellColour(cell: number, field: number, largest: number, heatmap: boolean): Rgb {
  if (cell === CELL_WALL) return WALL_COLOUR;
  if (cell === CELL_EXIT) return EXIT_COLOUR;
  if (field === FIELD_UNREACHABLE) return UNREACHABLE_COLOUR;
  if (!heatmap) return EMPTY_COLOUR;
  return rampColor(largest === 0 ? 0 : field / largest);
}

function writePixel(pixels: Uint8ClampedArray, index: number, [red, green, blue]: Rgb): void {
  const offset = index * 4;
  pixels[offset] = red;
  pixels[offset + 1] = green;
  pixels[offset + 2] = blue;
  pixels[offset + 3] = 255;
}

function mix(from: Rgb, to: Rgb, fraction: number): Rgb {
  return [
    Math.round(from[0] + (to[0] - from[0]) * fraction),
    Math.round(from[1] + (to[1] - from[1]) * fraction),
    Math.round(from[2] + (to[2] - from[2]) * fraction),
  ];
}
