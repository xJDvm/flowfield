/**
 * Client-side statistics derived from the frames received on the session (docs/DESIGN.md §3.7),
 * and the reconnection schedule. Everything here is a pure function of its inputs.
 */

/** Number of ticks covered by the flow figure of the stats panel. */
export const FLOW_WINDOW_TICKS = 60;

/** Delay before the first reconnection attempt, in milliseconds. */
export const RECONNECT_BASE_MS = 500;

/** Largest delay between two reconnection attempts, in milliseconds. */
export const RECONNECT_MAX_MS = 8000;

/** The tick and cumulative exit count of one frame. */
export interface FrameSample {
  /** Simulation tick of the frame. */
  readonly tick: number;
  /** Agents that had reached an exit by that tick. */
  readonly exited: number;
}

/** What the client has observed of one session's frames. */
export interface StreamStats {
  /**
   * Retained samples in increasing tick order: every sample of the flow window plus the newest
   * sample at or before its start, which serves as the baseline of the flow.
   */
  readonly samples: readonly FrameSample[];
  /**
   * Ticks whose frame never arrived, counted from the gaps in the tick sequence. The wire format
   * carries no drop counter, so this is the client's own view of the server's frame drops.
   */
  readonly dropped: number;
}

/** Statistics of a session that has delivered no frame yet. */
export const EMPTY_STREAM_STATS: StreamStats = { samples: [], dropped: 0 };

/**
 * Records one frame in the statistics.
 *
 * A frame whose tick is smaller than the last recorded tick starts a new history, as happens
 * after a reset; its `dropped` count is kept. A frame with the same tick as the last one is
 * ignored. A larger tick adds to `dropped` the number of ticks skipped before it.
 *
 * @param stats The statistics so far.
 * @param frame The frame just received.
 * @returns The updated statistics; `stats` itself is not modified.
 */
export function observeFrame(stats: StreamStats, frame: FrameSample): StreamStats {
  const last = stats.samples.at(-1);
  if (last === undefined || frame.tick < last.tick) {
    return { samples: [frame], dropped: stats.dropped };
  }
  if (frame.tick === last.tick) return stats;
  return {
    samples: trimToWindow([...stats.samples, frame]),
    dropped: stats.dropped + (frame.tick - last.tick - 1),
  };
}

/**
 * Counts the agents that reached an exit over the last {@link FLOW_WINDOW_TICKS} ticks.
 *
 * The count is the exit total of the newest sample minus that of the baseline. It is exact when
 * every tick of the window was received. If the history is shorter than the window, or frames
 * were dropped, it covers the ticks between the oldest retained sample and the newest one.
 *
 * @param stats The statistics to read.
 * @returns The number of exits in the window; `0` when no frame has been recorded.
 */
export function flowInWindow(stats: StreamStats): number {
  const first = stats.samples[0];
  const last = stats.samples.at(-1);
  if (first === undefined || last === undefined) return 0;
  return last.exited - first.exited;
}

/**
 * Delay before reconnection attempt number `attempt`, with exponential backoff.
 *
 * The delay is {@link RECONNECT_BASE_MS} for attempt 0, doubles with each attempt, and is capped
 * at {@link RECONNECT_MAX_MS}.
 *
 * @param attempt Number of failed attempts so far, a non-negative safe integer.
 * @returns The delay in milliseconds.
 * @throws {RangeError} If `attempt` is not a non-negative safe integer.
 */
export function reconnectDelay(attempt: number): number {
  if (!Number.isSafeInteger(attempt) || attempt < 0) {
    throw new RangeError("attempt must be a non-negative integer");
  }
  return Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * 2 ** attempt);
}

/**
 * Drops the samples older than the baseline of the window ending at the newest tick.
 *
 * The baseline is the newest sample at or before `newest − FLOW_WINDOW_TICKS`; when there is
 * none, nothing is dropped. The input is sorted by tick, so the scan keeps the last match.
 */
function trimToWindow(samples: readonly FrameSample[]): readonly FrameSample[] {
  const newest = samples.at(-1)?.tick ?? 0;
  const cutoff = newest - FLOW_WINDOW_TICKS;
  let baseline = 0;
  samples.forEach((sample, index) => {
    if (sample.tick <= cutoff) baseline = index;
  });
  return baseline === 0 ? samples : samples.slice(baseline);
}
