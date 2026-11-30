"""Property tests for :mod:`flowfield.sim`: determinism, conservation, exclusion, locality, timing.

Each property is checked on random scenarios: grid sizes, walls and exits, agent counts, seeds,
sensitivities and friction, and a schedule of edits attached to each tick. The invariant
numbers refer to ``docs/DESIGN.md`` §3.3.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hypothesis import given, settings
from hypothesis import strategies as st

from flowfield.grid import Cell
from flowfield.sim import Edit, EditKind, Params, Simulation

_PROPERTY = settings(max_examples=100, deadline=None)

_EDIT_KINDS: tuple[EditKind, ...] = ("wall", "erase", "exit", "spawn")
_TERRAIN_RESULT: dict[str, Cell] = {"wall": Cell.WALL, "exit": Cell.EXIT, "erase": Cell.EMPTY}
_MAX_AGENTS = 300
_MAX_TICKS = 20
_MAX_EDITS_PER_TICK = 4
_MAX_CELLS_PER_EDIT = 12


@dataclass(frozen=True)
class Scenario:
    """A simulation configuration and the edit log that drives it.

    Attributes:
        params: The simulation parameters.
        schedule: ``schedule[t]`` holds the edits applied just before tick ``t`` is stepped,
            in arrival order. Its length is the number of ticks to run.
    """

    params: Params
    schedule: tuple[tuple[Edit, ...], ...]


@st.composite
def scenarios(draw: st.DrawFn) -> Scenario:
    """Draw a valid scenario with grids of 16 to 48 cells per side and up to 300 agents."""
    width = draw(st.integers(16, 48))
    height = draw(st.integers(16, 48))
    params = Params(
        width=width,
        height=height,
        seed=draw(st.integers(0, 2**32 - 1)),
        agents=draw(st.integers(0, min(_MAX_AGENTS, width * height))),
        k_s=draw(st.floats(0.0, 10.0)),
        mu=draw(st.floats(0.0, 1.0)),
    )
    cell = st.tuples(st.integers(0, width - 1), st.integers(0, height - 1))
    edit = st.builds(
        Edit,
        st.sampled_from(_EDIT_KINDS),
        st.lists(cell, max_size=_MAX_CELLS_PER_EDIT).map(tuple),
    )
    tick_edits = st.lists(edit, max_size=_MAX_EDITS_PER_TICK).map(tuple)
    schedule = draw(st.lists(tick_edits, min_size=1, max_size=_MAX_TICKS).map(tuple))
    return Scenario(params=params, schedule=schedule)


def _simulate(scenario: Scenario) -> Iterator[Simulation]:
    """Run ``scenario`` and yield the simulation after each tick.

    The same object is yielded every time, so callers must read it before advancing.
    """
    sim = Simulation(scenario.params)
    for edits in scenario.schedule:
        for edit in edits:
            sim.apply(edit)
        sim.step()
        yield sim


def _digests(scenario: Scenario) -> list[bytes]:
    """Return the digest after each tick of ``scenario``."""
    return [sim.digest() for sim in _simulate(scenario)]


def _agents_by_id(sim: Simulation) -> dict[int, tuple[int, int]]:
    """Map each live agent id to its position.

    The public API reports positions in id order only, so the ids come from the private array
    that holds them. Tests read it to track individual agents across ticks.
    """
    return dict(zip(sim._ids, sim.positions(), strict=True))


def _assert_exclusive(sim: Simulation) -> None:
    """Check invariant I3: no shared cell, and no agent on a wall or an exit."""
    positions = sim.positions()
    assert len(set(positions)) == len(positions)
    for x, y in positions:
        assert sim.grid.get(x, y) not in (Cell.WALL, Cell.EXIT)


def _expected_terrain(edits: Sequence[Edit]) -> dict[tuple[int, int], Cell]:
    """Return the final kind of every cell that the terrain edits in ``edits`` set."""
    expected: dict[tuple[int, int], Cell] = {}
    for edit in edits:
        if edit.kind in _TERRAIN_RESULT:
            for cell in edit.cells:
                expected[cell] = _TERRAIN_RESULT[edit.kind]
    return expected


@_PROPERTY
@given(scenarios())
def test_same_params_and_log_give_equal_digests_at_every_tick(scenario: Scenario) -> None:
    """I1: two instances fed the same parameters and edits stay bit-identical."""
    first = Simulation(scenario.params)
    second = Simulation(scenario.params)
    assert first.digest() == second.digest()
    for edits in scenario.schedule:
        for edit in edits:
            first.apply(edit)
            second.apply(edit)
        first.step()
        second.step()
        assert first.digest() == second.digest()


@_PROPERTY
@given(scenarios())
def test_replaying_the_log_reproduces_the_digest_sequence(scenario: Scenario) -> None:
    """I1: a fresh run over the same log yields the same digest after every tick."""
    assert _digests(scenario) == _digests(scenario)


@_PROPERTY
@given(scenarios())
def test_agents_are_conserved_at_every_tick(scenario: Scenario) -> None:
    """I2: live + exited + removed equals the initial agents plus the spawned ones."""
    initial = scenario.params.agents
    for sim in _simulate(scenario):
        assert len(sim.positions()) + sim.exited + sim.removed == initial + sim.spawned


@_PROPERTY
@given(scenarios())
def test_no_cell_holds_two_agents_and_no_agent_is_on_terrain(scenario: Scenario) -> None:
    """I3: after construction and after every tick, agents are on distinct, passable cells."""
    _assert_exclusive(Simulation(scenario.params))
    for sim in _simulate(scenario):
        _assert_exclusive(sim)


@_PROPERTY
@given(scenarios())
def test_each_agent_moves_at_most_one_cell_per_tick(scenario: Scenario) -> None:
    """I4: an agent that survives a tick has moved to a cell at Chebyshev distance <= 1."""
    previous = _agents_by_id(Simulation(scenario.params))
    for sim in _simulate(scenario):
        current = _agents_by_id(sim)
        for agent_id in current.keys() & previous.keys():
            px, py = previous[agent_id]
            cx, cy = current[agent_id]
            assert max(abs(cx - px), abs(cy - py)) <= 1
        previous = current


@_PROPERTY
@given(scenarios())
def test_edits_take_effect_only_at_the_next_step(scenario: Scenario) -> None:
    """I6: applying edits leaves the state untouched; their effect appears after the step."""
    sim = Simulation(scenario.params)
    for edits in scenario.schedule:
        digest_before = sim.digest()
        grid_before = sim.grid.to_bytes()
        tick_before = sim.tick
        spawned_before = sim.spawned
        for edit in edits:
            sim.apply(edit)
        assert sim.digest() == digest_before
        assert sim.grid.to_bytes() == grid_before
        assert sim.tick == tick_before
        assert sim.spawned == spawned_before

        sim.step()
        assert sim.tick == tick_before + 1
        for (x, y), cell in _expected_terrain(edits).items():
            assert sim.grid.get(x, y) is cell
