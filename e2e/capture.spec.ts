import { mkdirSync, statSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, type Locator, type Page, test } from "@playwright/test";
import gifenc from "gifenc";

/**
 * Generates the README assets: `docs/screenshot.png` and `docs/demo.gif`.
 *
 * Skipped unless `CAPTURE=1` is set, so that the regular e2e run does not rewrite the files.
 */

/*
 * gifenc is loaded through its default (CommonJS) export: the named exports are not detectable
 * when Playwright loads this file as an ES module.
 */
const { GIFEncoder, applyPalette, quantize } = gifenc;

/** Output directory of the assets, relative to this file. */
const DOCS_DIR = fileURLToPath(new URL("../docs/", import.meta.url));
/** Number of frames in the GIF. */
const FRAME_COUNT = 60;
/** Simulation ticks between two consecutive GIF frames. */
const TICKS_PER_FRAME = 2;
/** Frame delay in milliseconds; with the default 20 ticks per second this plays in real time. */
const FRAME_DELAY_MS = 100;
/** Integer factor by which each grid cell is enlarged in the GIF (64 x 64 cells become 512 x 512). */
const GIF_SCALE = 8;
/** Upper bound for the GIF size, in bytes. */
const GIF_MAX_BYTES = 3 * 1024 * 1024;
/** Time allowed for the simulation to advance while the frames are recorded. */
const CAPTURE_TIMEOUT_MS = 10_000;
/** Overall time budget of the capture test. */
const CAPTURE_TEST_TIMEOUT_MS = 240_000;

/** Cell of the simulation grid as `[x, y]`, with the origin at the top left. */
type CellPoint = readonly [x: number, y: number];

/** RGBA pixels of the grid canvas. */
interface Pixels {
  readonly width: number;
  readonly height: number;
  readonly data: number[];
}

/** Opens the app and waits until the backend has sent a grid, which enables editing. */
async function openSession(page: Page): Promise<void> {
  await page.goto("/");
  await expect(page.getByTestId("reset")).toBeEnabled();
}

/** Reads the size of the simulation grid from the canvas, which the client sizes to it. */
async function gridSize(page: Page): Promise<{ width: number; height: number }> {
  return page.getByTestId("grid").evaluate((canvas: HTMLCanvasElement) => ({
    width: canvas.width,
    height: canvas.height,
  }));
}

/**
 * Selects a tool and drags the pointer through the given cells. The client paints the straight
 * line between consecutive pointer positions, so the points only need to be the stroke's corners.
 */
async function stroke(page: Page, tool: string, cells: readonly CellPoint[]): Promise<void> {
  const canvas = page.getByTestId("grid");
  const box = await canvas.boundingBox();
  if (box === null) throw new Error("the grid canvas is not rendered");
  const { width, height } = await gridSize(page);
  const points = cells.map(([x, y]) => ({
    x: box.x + ((x + 0.5) * box.width) / width,
    y: box.y + ((y + 0.5) * box.height) / height,
  }));
  const [start, ...rest] = points;
  if (start === undefined) return;

  await page.getByTestId(tool).click();
  await page.mouse.move(start.x, start.y);
  await page.mouse.down();
  for (const point of rest) {
    await page.mouse.move(point.x, point.y, { steps: 8 });
  }
  await page.mouse.up();
}

/**
 * Draws a room split by a vertical wall with a narrow door, an exit beyond the door and a spawn
 * area in the left room, so the crowd has to queue through the door.
 */
async function drawRoom(page: Page): Promise<void> {
  const { width, height } = await gridSize(page);
  const divider = Math.floor(width / 2);
  const doorTop = Math.floor(height * 0.47);
  const doorBottom = doorTop + 3;

  await stroke(page, "tool-wall", [
    [0, 0],
    [width - 1, 0],
    [width - 1, height - 1],
    [0, height - 1],
    [0, 0],
  ]);
  await stroke(page, "tool-wall", [
    [divider, 0],
    [divider, doorTop - 1],
  ]);
  await stroke(page, "tool-wall", [
    [divider, doorBottom + 1],
    [divider, height - 1],
  ]);
  await stroke(page, "tool-exit", [
    [width - 10, doorTop],
    [width - 10, doorBottom],
  ]);
  for (const x of [7, 10, 13, 16]) {
    await stroke(page, "tool-spawn", [
      [x, 14],
      [x, height - 15],
    ]);
  }
}

/** Reads a numeric statistic from its readout. */
async function readCount(readout: Locator): Promise<number> {
  return Number(await readout.textContent());
}

/** Copies the RGBA pixels of the grid canvas into Node. */
async function readPixels(canvas: Locator): Promise<Pixels> {
  return canvas.evaluate((element: HTMLCanvasElement) => {
    const context = element.getContext("2d");
    if (context === null) throw new Error("the grid canvas has no 2D context");
    const image = context.getImageData(0, 0, element.width, element.height);
    return { width: element.width, height: element.height, data: Array.from(image.data) };
  });
}

/** Enlarges an RGBA image by an integer factor using nearest-neighbour sampling. */
function upscale(pixels: Pixels, factor: number): Uint8Array {
  const { width, height, data } = pixels;
  const outWidth = width * factor;
  const out = new Uint8Array(outWidth * height * factor * 4);
  for (let y = 0; y < height * factor; y += 1) {
    for (let x = 0; x < outWidth; x += 1) {
      const source = (Math.floor(y / factor) * width + Math.floor(x / factor)) * 4;
      const target = (y * outWidth + x) * 4;
      for (let channel = 0; channel < 4; channel += 1) {
        out[target + channel] = data[source + channel] ?? 0;
      }
    }
  }
  return out;
}

test.describe("README capture", () => {
  test.skip(process.env.CAPTURE !== "1", "set CAPTURE=1 to regenerate docs/ assets");
  test.setTimeout(CAPTURE_TEST_TIMEOUT_MS);
  test.use({ deviceScaleFactor: 2 });

  test("writes the screenshot and the demo GIF", async ({ page }) => {
    mkdirSync(DOCS_DIR, { recursive: true });
    await openSession(page);
    await drawRoom(page);

    const tick = page.getByTestId("stat-tick");
    const canvas = page.getByTestId("grid");
    const startTick = await readCount(tick);

    await page.getByTestId("play").click();

    const frames: Pixels[] = [];
    for (let index = 1; index <= FRAME_COUNT; index += 1) {
      const target = startTick + index * TICKS_PER_FRAME;
      await expect
        .poll(() => readCount(tick), { timeout: CAPTURE_TIMEOUT_MS })
        .toBeGreaterThanOrEqual(target);
      frames.push(await readPixels(canvas));
    }

    const gif = GIFEncoder();
    for (const frame of frames) {
      const rgba = upscale(frame, GIF_SCALE);
      const width = frame.width * GIF_SCALE;
      const height = frame.height * GIF_SCALE;
      const palette = quantize(rgba, 256);
      const indexed = applyPalette(rgba, palette);
      gif.writeFrame(indexed, width, height, { palette, delay: FRAME_DELAY_MS });
    }
    gif.finish();
    const gifPath = `${DOCS_DIR}demo.gif`;
    writeFileSync(gifPath, gif.bytes());
    expect(statSync(gifPath).size).toBeLessThanOrEqual(GIF_MAX_BYTES);

    await expect
      .poll(() => readCount(page.getByTestId("stat-exited")), { timeout: CAPTURE_TIMEOUT_MS })
      .toBeGreaterThan(0);
    await page.screenshot({ path: `${DOCS_DIR}screenshot.png` });
  });
});
