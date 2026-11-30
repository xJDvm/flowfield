"""Tests for the tick throughput benchmark CLI."""

from __future__ import annotations

import contextlib
import io

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flowfield import bench
from flowfield.bench import main
from flowfield.sim import Params, Simulation

SMALL_ARGS = [
    "--width",
    "16",
    "--height",
    "16",
    "--agents",
    "20",
    "--ticks",
    "5",
    "--repeat",
    "2",
    "--seed",
    "7",
]


def _direct_digest(seed: int, agents: int, ticks: int) -> str:
    """Return the hex digest of a 16x16 simulation advanced ``ticks`` times without the CLI."""
    sim = Simulation(Params(width=16, height=16, seed=seed, agents=agents))
    for _ in range(ticks):
        sim.step()
    return sim.digest().hex()


def test_small_run_succeeds_and_reports_digest(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(SMALL_ARGS) == 0
    out = capsys.readouterr().out
    assert "us/tick" in out
    assert "ticks/s" in out
    assert f"digest {_direct_digest(seed=7, agents=20, ticks=5)}" in out


def test_repeated_runs_print_the_same_digest(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(SMALL_ARGS) == 0
    first = capsys.readouterr().out.splitlines()[-1]
    assert main(SMALL_ARGS) == 0
    second = capsys.readouterr().out.splitlines()[-1]
    assert first == second
    assert first.startswith("digest ")


def test_zero_agents_and_single_repeat_succeed(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(["--width", "1", "--height", "1", "--agents", "0", "--ticks", "1", "--repeat", "1"])
        == 0
    )
    assert "us/tick" in capsys.readouterr().out


def test_digest_mismatch_between_repeats_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    digests = iter([b"\x00" * 8, b"\x01" * 8])
    monkeypatch.setattr(bench, "_run_once", lambda params, ticks: (1.0, next(digests)))
    assert main(SMALL_ARGS) == 1
    captured = capsys.readouterr()
    assert "determinism check failed" in captured.err
    assert "us/tick" not in captured.out


@pytest.mark.parametrize(
    "args",
    [
        ["--width", "0"],
        ["--height", "257"],
        ["--agents", "-1"],
        ["--agents", "257", "--width", "16", "--height", "16"],
        ["--seed", "-1"],
        ["--seed", str(2**64)],
        ["--ticks", "0"],
        ["--repeat", "0"],
        ["--ticks", "many"],
    ],
)
def test_invalid_arguments_exit_2(args: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(args)
    assert excinfo.value.code == 2
    assert capsys.readouterr().err


@settings(max_examples=20, deadline=None)
@given(seed=st.integers(min_value=0, max_value=2**64 - 1))
def test_every_valid_seed_runs_and_reports_direct_digest(seed: int) -> None:
    args = ["--width", "8", "--height", "8", "--agents", "4", "--ticks", "3", "--repeat", "2"]
    args += ["--seed", str(seed)]
    sim = Simulation(Params(width=8, height=8, seed=seed, agents=4))
    for _ in range(3):
        sim.step()
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert main(args) == 0
    assert f"digest {sim.digest().hex()}" in buffer.getvalue()
