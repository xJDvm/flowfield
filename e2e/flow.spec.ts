import { expect, type Locator, type Page, test } from "@playwright/test";

/** Seed used by the determinism check. */
const SEED = 7;
/** Number of `step` presses in each run of the determinism check. */
const STEPS = 50;
/** Time allowed for the simulation to start and for agents to reach the exit. */
const EXIT_TIMEOUT_MS = 10_000;

/** Cell of the simulation grid as `[x, y]`, with the origin at the top left. */
type CellPoint = readonly [x: number, y: number];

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
 * Draws the scene used by every test: a vertical wall across the middle with gaps at both ends,
 * a spawn area on the left and an exit on the right, so agents must walk around the wall.
 */
async function drawScene(page: Page): Promise<void> {
  const { width, height } = await gridSize(page);
  const wallX = Math.floor(width / 2);
  const middleY = Math.floor(height / 2);
  await stroke(page, "tool-wall", [
    [wallX, Math.floor(height * 0.2)],
    [wallX, Math.floor(height * 0.8)],
  ]);
  await stroke(page, "tool-spawn", [
    [Math.floor(width * 0.2), middleY - 2],
    [Math.floor(width * 0.2), middleY + 2],
  ]);
  await stroke(page, "tool-exit", [[Math.floor(width * 0.85), middleY]]);
}

/** Reads a numeric statistic from its readout. */
async function readCount(readout: Locator): Promise<number> {
  return Number(await readout.textContent());
}

test("agents leave through the exit after drawing a wall and an exit and pressing play", async ({
  page,
}) => {
  await openSession(page);
  await drawScene(page);

  const tick = page.getByTestId("stat-tick");
  const exited = page.getByTestId("stat-exited");
  const startTick = await readCount(tick);

  await page.getByTestId("play").click();

  await expect.poll(() => readCount(tick), { timeout: EXIT_TIMEOUT_MS }).toBeGreaterThan(startTick);
  await expect.poll(() => readCount(exited), { timeout: EXIT_TIMEOUT_MS }).toBeGreaterThan(0);
});

test("reset with seed 7 and 50 steps twice gives the same digest", async ({ page }) => {
  await openSession(page);
  await page.getByTestId("seed").fill(String(SEED));

  const tick = page.getByTestId("stat-tick");
  const digest = page.getByTestId("stat-digest");
  const digests: string[] = [];
  for (let run = 0; run < 2; run += 1) {
    await page.getByTestId("reset").click();
    await expect(tick).toHaveText("0");
    await drawScene(page);
    for (let step = 1; step <= STEPS; step += 1) {
      await page.getByTestId("step").click();
      await expect(tick).toHaveText(String(step));
    }
    digests.push((await digest.textContent()) ?? "");
  }

  expect(digests[0]).toMatch(/^[0-9a-f]{16}$/);
  expect(digests[1]).toBe(digests[0]);
});
