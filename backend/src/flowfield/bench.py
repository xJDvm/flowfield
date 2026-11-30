"""Tick throughput benchmark, run as ``python -m flowfield.bench``.

The same seeded simulation is run ``repeat`` times. The report gives the median wall-clock cost
of one tick and the equivalent ticks per second. Only :meth:`Simulation.step` is timed; building
the simulation and computing the digest are excluded. Every repetition must end with the same
state digest, which doubles as a determinism check: a mismatch makes the command exit with 1.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections.abc import Sequence

from flowfield.sim import Params, Simulation

__all__ = ["main"]

_NS_PER_US = 1_000
_US_PER_S = 1_000_000


def main(argv: Sequence[str] | None = None) -> int:
    """Run the benchmark with the command-line arguments in ``argv`` and print the report.

    Args:
        argv: Arguments without the program name. ``None`` reads ``sys.argv``.

    Returns:
        ``0`` if all repetitions produced the same digest, ``1`` otherwise. Invalid arguments
        make :mod:`argparse` exit with status 2.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        params = Params(
            width=args.width,
            height=args.height,
            seed=args.seed,
            agents=args.agents,
        )
    except ValueError as exc:
        parser.error(str(exc))

    timings: list[float] = []
    digests: list[bytes] = []
    for _ in range(args.repeat):
        us_per_tick, digest = _run_once(params, args.ticks)
        timings.append(us_per_tick)
        digests.append(digest)

    for index, digest in enumerate(digests[1:], start=2):
        if digest != digests[0]:
            print(
                f"determinism check failed: repeat {index} digest {digest.hex()} "
                f"!= repeat 1 digest {digests[0].hex()}",
                file=sys.stderr,
            )
            return 1

    median_us = statistics.median(timings)
    ticks_per_s = _US_PER_S / median_us if median_us > 0 else float("inf")
    print(
        f"{args.width}x{args.height} grid, {args.agents} agents, {args.ticks} ticks, "
        f"seed {args.seed}, {args.repeat} repeats"
    )
    print(f"median {median_us:.2f} us/tick, {ticks_per_s:.0f} ticks/s")
    print(f"digest {digests[0].hex()}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Return the parser for the benchmark options and their defaults."""
    parser = argparse.ArgumentParser(
        prog="python -m flowfield.bench",
        description="Measure tick throughput and check determinism of a seeded simulation.",
    )
    parser.add_argument("--width", type=int, default=256, help="grid width (default: 256)")
    parser.add_argument("--height", type=int, default=256, help="grid height (default: 256)")
    parser.add_argument("--agents", type=int, default=10_000, help="agents (default: 10000)")
    parser.add_argument("--ticks", type=_positive_int, default=200, help="ticks (default: 200)")
    parser.add_argument("--seed", type=int, default=7, help="RNG seed (default: 7)")
    parser.add_argument("--repeat", type=_positive_int, default=5, help="repetitions (default: 5)")
    return parser


def _positive_int(text: str) -> int:
    """Parse a decimal integer that is at least 1."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def _run_once(params: Params, ticks: int) -> tuple[float, bytes]:
    """Advance a fresh simulation by ``ticks`` ticks.

    Returns:
        The wall-clock microseconds per tick and the final state digest.
    """
    sim = Simulation(params)
    start = time.perf_counter_ns()
    for _ in range(ticks):
        sim.step()
    elapsed_ns = time.perf_counter_ns() - start
    return elapsed_ns / (ticks * _NS_PER_US), sim.digest()


if __name__ == "__main__":
    raise SystemExit(main())
