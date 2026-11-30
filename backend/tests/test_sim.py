"""Unit tests for the agent update rule in :mod:`flowfield.sim`."""

from __future__ import annotations

import math

import pytest

from flowfield.field import UNREACHABLE
from flowfield.grid import Cell
from flowfield.sim import Edit, Params, Simulation

# Fixed seed for the single-tick scenarios. With it, the outcome of the first draw is known
# and the tests assert the exact result rather than a statistical one.
FIXED_SEED = 0


def _run(params: Params, ticks: int) -> list[bytes]:
    """Return the digest after each of ``ticks`` steps of a simulation with no edits."""
    sim = Simulation(params)
    digests = []
    for _ in range(ticks):
        sim.step()
        digests.append(sim.digest())
    return digests


def _exit_between_two_agents(seed: int, mu: float = 0.0) -> Simulation:
    """Corridor ``. E .`` with one agent on each side of the exit, stepped once.

    Both agents prefer the exit cell by a wide margin, so they contend for it in one tick.
    Exactly one of them is absorbed and the other stays where it was.
    """
    sim = Simulation(Params(width=3, height=1, seed=seed, agents=0, mu=mu))
    sim.apply(Edit("exit", ((1, 0),)))
    sim.apply(Edit("spawn", ((0, 0), (2, 0))))
    sim.step()
    return sim


def test_two_agents_contending_for_one_cell_leave_exactly_one_moving() -> None:
    sim = _exit_between_two_agents(FIXED_SEED)
    assert sim.exited == 1
    assert len(sim.positions()) == 1
    assert sim.positions()[0] in {(0, 0), (2, 0)}


def test_conflict_winner_varies_with_the_seed() -> None:
    survivors = {_exit_between_two_agents(seed).positions()[0] for seed in range(50)}
    assert survivors == {(0, 0), (2, 0)}


def test_friction_one_in_ten_reduces_movement_under_conflict() -> None:
    free = sum(_exit_between_two_agents(seed).exited for seed in range(200))
    frictional = sum(_exit_between_two_agents(seed, mu=0.9).exited for seed in range(200))
    assert frictional * 2 < free


def test_agent_next_to_exit_is_absorbed() -> None:
    sim = Simulation(Params(width=2, height=1, seed=FIXED_SEED, agents=0))
    sim.apply(Edit("exit", ((0, 0),)))
    sim.apply(Edit("spawn", ((1, 0),)))
    sim.step()
    assert sim.exited == 1
    assert sim.positions() == []


def test_edit_has_no_effect_until_step() -> None:
    sim = Simulation(Params(width=3, height=3, seed=FIXED_SEED, agents=0))
    sim.apply(Edit("exit", ((0, 0),)))
    sim.apply(Edit("spawn", ((1, 1),)))
    assert sim.grid.get(0, 0) is Cell.EMPTY
    assert sim.field[sim.grid.index(2, 2)] == UNREACHABLE
    assert sim.positions() == []
    assert sim.spawned == 0
    assert sim.tick == 0

    sim.step()
    assert sim.grid.get(0, 0) is Cell.EXIT
    assert sim.field[sim.grid.index(1, 0)] == 2
    assert len(sim.positions()) + sim.exited == 1
    assert sim.spawned == 1
    assert sim.tick == 1


def test_wall_placed_on_agent_removes_it() -> None:
    # With no exit anywhere every cell is unreachable, so the agent stays put and the wall
    # lands on it.
    sim = Simulation(Params(width=3, height=3, seed=FIXED_SEED, agents=0))
    sim.apply(Edit("spawn", ((1, 1),)))
    sim.step()
    assert sim.positions() == [(1, 1)]

    sim.apply(Edit("wall", ((1, 1),)))
    sim.step()
    assert sim.removed == 1
    assert sim.positions() == []
    assert sim.grid.get(1, 1) is Cell.WALL


def test_digest_depends_on_the_seed() -> None:
    first = _run(Params(width=16, height=16, seed=1, agents=10), 5)
    second = _run(Params(width=16, height=16, seed=2, agents=10), 5)
    assert first != second


def test_same_seed_gives_the_same_digest_at_every_tick() -> None:
    params = Params(width=16, height=16, seed=7, agents=20)
    assert _run(params, 30) == _run(params, 30)


def test_spawn_skips_occupied_cells_walls_and_duplicates() -> None:
    sim = Simulation(Params(width=3, height=1, seed=FIXED_SEED, agents=0))
    sim.apply(Edit("wall", ((2, 0),)))
    sim.apply(Edit("spawn", ((0, 0), (0, 0), (2, 0))))
    sim.step()
    assert sim.spawned == 1
    assert sim.positions() == [(0, 0)]


def test_spawn_stops_when_agent_ids_are_exhausted() -> None:
    sim = Simulation(Params(width=3, height=1, seed=FIXED_SEED, agents=0))
    # Reach into the id counter, since exhausting 2**32 spawns is not practical in a test.
    sim._next_id = (1 << 32) - 1
    sim.apply(Edit("spawn", ((0, 0), (1, 0))))
    sim.step()
    assert sim.spawned == 1
    assert sim.positions() == [(0, 0)]


def test_full_grid_places_an_agent_on_every_cell() -> None:
    sim = Simulation(Params(width=4, height=3, seed=FIXED_SEED, agents=12))
    positions = sim.positions()
    assert len(positions) == len(set(positions)) == 12
    assert set(positions) == {(x, y) for y in range(3) for x in range(4)}


def test_initial_agents_are_counted_as_neither_spawned_nor_removed() -> None:
    sim = Simulation(Params(width=8, height=8, seed=3, agents=5))
    sim.step()
    assert sim.spawned == 0
    assert sim.removed == 0
    assert sim.exited == 0


def test_strong_gradient_runs_without_overflow() -> None:
    sim = Simulation(Params(width=16, height=16, seed=5, agents=40, k_s=10.0))
    sim.apply(Edit("exit", ((0, 0),)))
    for _ in range(50):
        sim.step()
    assert len(sim.positions()) + sim.exited + sim.removed == 40 + sim.spawned


def test_edit_outside_the_grid_is_rejected_when_applied() -> None:
    sim = Simulation(Params(width=3, height=3, seed=FIXED_SEED, agents=0))
    with pytest.raises(ValueError, match="outside 3x3"):
        sim.apply(Edit("wall", ((3, 0),)))


def test_unknown_edit_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown edit kind"):
        Edit("paint", ((0, 0),))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width": 0, "height": 4, "seed": 0, "agents": 0},
        {"width": 4, "height": 257, "seed": 0, "agents": 0},
        {"width": 4, "height": 4, "seed": -1, "agents": 0},
        {"width": 4, "height": 4, "seed": 1 << 64, "agents": 0},
        {"width": 4, "height": 4, "seed": 0, "agents": 17},
        {"width": 4, "height": 4, "seed": 0, "agents": -1},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "k_s": -0.1},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "k_s": 10.5},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "k_s": math.nan},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "mu": 1.01},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "mu": -0.5},
        {"width": 4, "height": 4, "seed": 0, "agents": 0, "mu": math.inf},
    ],
)
def test_invalid_params_are_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        Params(**kwargs)  # type: ignore[arg-type]


def test_mu_ppm_rounds_to_the_nearest_millionth() -> None:
    assert Params(width=1, height=1, seed=0, agents=0, mu=0.9).mu_ppm == 900_000
    assert Params(width=1, height=1, seed=0, agents=0, mu=0.1234566).mu_ppm == 123_457
    assert Params(width=1, height=1, seed=0, agents=0, mu=0.1234564).mu_ppm == 123_456
