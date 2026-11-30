"""Tests for the PCG32 generator."""

from collections.abc import Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from flowfield.rng import Pcg32

U64 = st.integers(min_value=0, max_value=2**64 - 1)

# Reference output of the pcg32-demo program (pcg32_srandom(42, 54)).
PCG32_DEMO_SEED = 42
PCG32_DEMO_STREAM = 54
PCG32_DEMO_OUTPUTS = [
    0xA15C02B7,
    0x7B47F409,
    0xBA1D3330,
    0x83D2F293,
    0xBFA4784B,
    0xCBED606E,
]


class _ScriptedPcg32(Pcg32):
    """Generator whose raw 32-bit outputs are supplied by the test."""

    def __init__(self, outputs: list[int]) -> None:
        # The base initialisation is skipped so that only the scripted outputs are consumed.
        self._outputs: Iterator[int] = iter(outputs)

    def next_u32(self) -> int:
        return next(self._outputs)


def test_reference_vector_pcg32_demo() -> None:
    rng = Pcg32(PCG32_DEMO_SEED, PCG32_DEMO_STREAM)
    assert [rng.next_u32() for _ in PCG32_DEMO_OUTPUTS] == PCG32_DEMO_OUTPUTS


def test_default_stream_is_54() -> None:
    rng = Pcg32(PCG32_DEMO_SEED)
    assert [rng.next_u32() for _ in PCG32_DEMO_OUTPUTS] == PCG32_DEMO_OUTPUTS


def test_state_reports_state_and_odd_increment() -> None:
    rng = Pcg32(PCG32_DEMO_SEED, PCG32_DEMO_STREAM)
    state, inc = rng.state()
    assert inc == (PCG32_DEMO_STREAM << 1) | 1
    assert 0 <= state < 2**64
    rng.next_u32()
    assert rng.state()[0] != state


def test_state_is_unchanged_by_reading_it() -> None:
    rng = Pcg32(PCG32_DEMO_SEED)
    assert rng.state() == rng.state()


@pytest.mark.parametrize("bad", [-1, 2**64])
def test_seed_out_of_range_is_rejected(bad: int) -> None:
    with pytest.raises(ValueError):
        Pcg32(bad)


@pytest.mark.parametrize("bad", [-1, 2**64])
def test_stream_out_of_range_is_rejected(bad: int) -> None:
    with pytest.raises(ValueError):
        Pcg32(0, bad)


@pytest.mark.parametrize("edge", [0, 2**64 - 1])
def test_seed_and_stream_extremes_are_accepted(edge: int) -> None:
    rng = Pcg32(edge, edge)
    assert 0 <= rng.next_u32() < 2**32


@pytest.mark.parametrize("bad", [0, -1, 2**32 + 1])
def test_below_rejects_n_out_of_range(bad: int) -> None:
    with pytest.raises(ValueError):
        Pcg32(1).below(bad)


def test_below_one_always_returns_zero() -> None:
    rng = Pcg32(7)
    assert all(rng.below(1) == 0 for _ in range(100))


def test_below_accepts_upper_limit() -> None:
    rng = Pcg32(7)
    assert 0 <= rng.below(2**32) < 2**32


def test_below_rejects_leftover_band() -> None:
    # For n = 3 the threshold is 1: a raw draw of 0 scales to a low word of 0 and must be
    # rejected, so the next draw decides the result.
    rng = _ScriptedPcg32([0, 2**31])
    assert rng.below(3) == 1


def test_below_accepts_draw_outside_leftover_band() -> None:
    rng = _ScriptedPcg32([2**32 - 1])
    assert rng.below(3) == 2


@given(seed=U64, stream=U64, n=st.integers(min_value=1, max_value=2**32))
def test_below_is_within_bounds(seed: int, stream: int, n: int) -> None:
    rng = Pcg32(seed, stream)
    for _ in range(20):
        assert 0 <= rng.below(n) < n


@given(seed=U64, stream=U64)
def test_same_seed_and_stream_give_same_sequence(seed: int, stream: int) -> None:
    first = Pcg32(seed, stream)
    second = Pcg32(seed, stream)
    assert [first.next_u32() for _ in range(50)] == [second.next_u32() for _ in range(50)]


@given(seed=U64, stream=U64)
def test_same_seed_gives_same_below_sequence(seed: int, stream: int) -> None:
    first = Pcg32(seed, stream)
    second = Pcg32(seed, stream)
    assert [first.below(37) for _ in range(50)] == [second.below(37) for _ in range(50)]


@given(seed=U64, stream=U64)
def test_outputs_are_32_bit(seed: int, stream: int) -> None:
    rng = Pcg32(seed, stream)
    assert all(0 <= value <= 2**32 - 1 for value in (rng.next_u32() for _ in range(50)))
