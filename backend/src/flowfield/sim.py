"""Agent dynamics: parallel update, conflict resolution and absorption at exits.

Each tick follows the rule in ``docs/DESIGN.md`` §3.2. Every decision uses integer arithmetic
and draws from :class:`~flowfield.rng.Pcg32` in a fixed order, so the state after any tick is
a pure function of the parameters and the edit log. Floating point is used only once, when
the weight table and the friction threshold are derived from :class:`Params`.
"""

from __future__ import annotations

import hashlib
import math
import struct
import sys
from array import array
from dataclasses import dataclass
from typing import Literal

from flowfield.field import UNREACHABLE, compute_field
from flowfield.grid import MAX_SIDE, MIN_SIDE, Cell, Grid
from flowfield.rng import Pcg32

__all__ = ["Edit", "EditKind", "Params", "Simulation"]

EditKind = Literal["wall", "erase", "exit", "spawn"]

MAX_K_S = 10.0
"""Largest accepted sensitivity to the field gradient."""

MU_SCALE = 1_000_000
"""Denominator of the friction probability ``mu_ppm``."""

_EDIT_KINDS: tuple[str, ...] = ("wall", "erase", "exit", "spawn")
_TERRAIN: dict[str, Cell] = {"wall": Cell.WALL, "erase": Cell.EMPTY, "exit": Cell.EXIT}

_MAX_DELTA = 3
"""Largest absolute field difference between two adjacent admissible cells."""

_WEIGHT_ONE = 1 << 16
"""Weight of a step with ``Δ = 0`` when ``k_s = 0``; the scale of the weight table."""

_WEIGHT_CAP = 1 << 25
"""Upper bound on a single weight.

Nine weights of at most this size sum to less than ``2**32``, the largest bound accepted by
:meth:`Pcg32.below`. The cap only binds for ``k_s`` above about 2.08, where the largest
largest weight, ``W[-3] = 2**16 * exp(3 * k_s)``, would exceed it.
"""

_MAX_AGENT_ID = (1 << 32) - 1
"""Largest agent id; ids are stored as unsigned 32-bit integers and never reused."""

_MOORE: tuple[tuple[int, int], ...] = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (-1, 0),
    (1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
)
"""The eight Moore offsets in a fixed reading order, which fixes the weighted pick."""


@dataclass(frozen=True)
class Edit:
    """A change to the grid or to the agents, applied at the start of the next tick.

    Attributes:
        kind: ``"wall"`` or ``"exit"`` sets the cells, ``"erase"`` empties them, and
            ``"spawn"`` adds one agent to each listed cell that is empty and unoccupied.
        cells: Target ``(x, y)`` coordinates. Bounds are checked by :meth:`Simulation.apply`.

    Raises:
        ValueError: If ``kind`` is not one of the four edit kinds.
    """

    kind: EditKind
    cells: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        if self.kind not in _EDIT_KINDS:
            raise ValueError(f"unknown edit kind {self.kind!r}")


@dataclass(frozen=True)
class Params:
    """Immutable configuration of a simulation.

    Attributes:
        width: Grid width, in ``[MIN_SIDE, MAX_SIDE]``.
        height: Grid height, in ``[MIN_SIDE, MAX_SIDE]``.
        seed: RNG seed, in ``[0, 2**64)``.
        agents: Initial number of agents, in ``[0, width * height]``.
        k_s: Sensitivity to the field gradient, in ``[0, MAX_K_S]``. Larger values make agents
            follow the gradient more strictly.
        mu: Probability that a conflict stalls every contender, in ``[0, 1]``.

    Raises:
        ValueError: If any field is outside its range or is not finite.
    """

    width: int
    height: int
    seed: int
    agents: int
    k_s: float = 2.0
    mu: float = 0.0

    def __post_init__(self) -> None:
        for name, side in (("width", self.width), ("height", self.height)):
            if not MIN_SIDE <= side <= MAX_SIDE:
                raise ValueError(f"{name} must be in [{MIN_SIDE}, {MAX_SIDE}], got {side}")
        if not 0 <= self.seed < 1 << 64:
            raise ValueError(f"seed must be in [0, 2**64), got {self.seed}")
        if not 0 <= self.agents <= self.width * self.height:
            raise ValueError(
                f"agents must be in [0, {self.width * self.height}], got {self.agents}"
            )
        if not (math.isfinite(self.k_s) and 0 <= self.k_s <= MAX_K_S):
            raise ValueError(f"k_s must be a finite number in [0, {MAX_K_S}], got {self.k_s}")
        if not (math.isfinite(self.mu) and 0 <= self.mu <= 1):
            raise ValueError(f"mu must be a finite number in [0, 1], got {self.mu}")

    @property
    def mu_ppm(self) -> int:
        """Friction probability in millionths, rounded to the nearest integer."""
        return round(self.mu * MU_SCALE)


class Simulation:
    """A seeded crowd simulation on a grid with a static floor field.

    Agents are placed at construction. Edits passed to :meth:`apply` are queued and take
    effect at the start of the next :meth:`step`, never in the middle of a tick.

    The arrays holding agent state are kept in agent-id order; removing an agent compacts them
    without changing the relative order of the others.

    Args:
        params: The simulation configuration.
    """

    def __init__(self, params: Params) -> None:
        self._params = params
        self._grid = Grid(params.width, params.height)
        self._field: array[int] = compute_field(self._grid)
        self._rng = Pcg32(params.seed)
        self._weights = _weight_table(params.k_s)
        self._mu_ppm = params.mu_ppm
        self._tick = 0
        self._exited = 0
        self._removed = 0
        self._spawned = 0
        self._next_id = 0
        self._xs: array[int] = array("H")
        self._ys: array[int] = array("H")
        self._ids: array[int] = array("I")
        self._occupancy: array[int] = array("i", [-1]) * (params.width * params.height)
        self._pending: list[Edit] = []
        self._place_initial_agents()

    @property
    def tick(self) -> int:
        """Number of completed ticks."""
        return self._tick

    @property
    def exited(self) -> int:
        """Number of agents absorbed by exits so far."""
        return self._exited

    @property
    def removed(self) -> int:
        """Number of agents deleted because an edit placed a wall or exit on them."""
        return self._removed

    @property
    def spawned(self) -> int:
        """Number of agents added by spawn edits. Initial agents are not counted."""
        return self._spawned

    @property
    def field(self) -> array[int]:
        """Row-major floor field of the current grid. Treat it as read-only."""
        return self._field

    @property
    def grid(self) -> Grid:
        """The current grid. Modify it only through :meth:`apply`."""
        return self._grid

    def apply(self, edit: Edit) -> None:
        """Queue ``edit`` for the next :meth:`step`.

        Raises:
            ValueError: If a cell of ``edit`` lies outside the grid.
        """
        for x, y in edit.cells:
            if not self._grid.in_bounds(x, y):
                raise ValueError(
                    f"cell ({x}, {y}) is outside {self._grid.width}x{self._grid.height}"
                )
        self._pending.append(edit)

    def step(self) -> None:
        """Apply queued edits, then advance every agent by at most one cell."""
        if self._pending:
            self._apply_pending()
        self._move_agents()
        self._tick += 1

    def positions(self) -> list[tuple[int, int]]:
        """Return the ``(x, y)`` position of every agent, in agent-id order."""
        return [(x, y) for x, y in zip(self._xs, self._ys, strict=True)]

    def digest(self) -> bytes:
        """Return an 8-byte BLAKE2b digest of the simulation state.

        The hashed input is little-endian and in this order: ``tick``, ``exited``, ``removed``
        and ``spawned`` as u64; the RNG state and increment as u64; the seven weights as u32;
        width, height and agent count as u32; the grid bytes; then the agent x (u16), y (u16)
        and id (u32) arrays. The field is omitted because it is a function of the grid.
        """
        hasher = hashlib.blake2b(digest_size=8)
        state, inc = self._rng.state()
        hasher.update(
            struct.pack("<4Q2Q", self._tick, self._exited, self._removed, self._spawned, state, inc)
        )
        hasher.update(struct.pack("<7I", *self._weights))
        hasher.update(struct.pack("<3I", self._grid.width, self._grid.height, len(self._ids)))
        hasher.update(self._grid.to_bytes())
        hasher.update(_little_endian(self._xs))
        hasher.update(_little_endian(self._ys))
        hasher.update(_little_endian(self._ids))
        return hasher.digest()

    def _place_initial_agents(self) -> None:
        """Place the initial agents on distinct cells with a partial Fisher-Yates shuffle."""
        cell_count = self._grid.width * self._grid.height
        order: array[int] = array("I", range(cell_count))
        for i in range(self._params.agents):
            j = i + self._rng.below(cell_count - i)
            order[i], order[j] = order[j], order[i]
            index = order[i]
            self._add_agent(index % self._grid.width, index // self._grid.width)

    def _add_agent(self, x: int, y: int) -> None:
        """Append an agent at ``(x, y)`` with the next free id. The cell must be free."""
        self._occupancy[self._grid.index(x, y)] = len(self._ids)
        self._xs.append(x)
        self._ys.append(y)
        self._ids.append(self._next_id)
        self._next_id += 1

    def _apply_pending(self) -> None:
        """Apply queued edits in arrival order, then recompute the field once if needed."""
        pending, self._pending = self._pending, []
        field_dirty = False
        for edit in pending:
            if edit.kind == "spawn":
                self._spawn(edit.cells)
            else:
                field_dirty = self._set_terrain(edit) or field_dirty
        if field_dirty:
            self._field = compute_field(self._grid)

    def _set_terrain(self, edit: Edit) -> bool:
        """Apply a wall, exit or erase edit, removing agents on newly blocked cells.

        Returns:
            Whether any cell changed kind, which makes the floor field stale.
        """
        kind = _TERRAIN[edit.kind]
        cells = self._grid.cells
        victims: set[int] = set()
        changed = False
        for x, y in edit.cells:
            index = self._grid.index(x, y)
            if cells[index] == kind:
                continue
            cells[index] = int(kind)
            changed = True
            if kind is not Cell.EMPTY and self._occupancy[index] != -1:
                victims.add(self._occupancy[index])
        if victims:
            self._remove_agents(victims)
            self._removed += len(victims)
        return changed

    def _spawn(self, cells: tuple[tuple[int, int], ...]) -> None:
        """Add an agent on each listed cell that is empty and unoccupied.

        Spawning stops silently once agent ids are exhausted, so the id space is never
        exceeded.
        """
        grid_cells = self._grid.cells
        for x, y in cells:
            if self._next_id > _MAX_AGENT_ID:
                return
            index = self._grid.index(x, y)
            if grid_cells[index] != Cell.EMPTY or self._occupancy[index] != -1:
                continue
            self._add_agent(x, y)
            self._spawned += 1

    def _move_agents(self) -> None:
        """Choose targets for all agents from the tick-start state, then resolve conflicts."""
        targets: dict[int, list[int]] = {}
        for agent in range(len(self._ids)):
            current = self._cell(agent)
            target = self._choose_target(agent, current)
            if target != current:
                targets.setdefault(target, []).append(agent)

        moves = self._resolve_conflicts(targets)
        self._clear_occupancy()
        width = self._grid.width
        for agent, target in moves:
            self._xs[agent] = target % width
            self._ys[agent] = target // width
        self._index_occupancy()

        cells = self._grid.cells
        absorbed = {agent for agent, target in moves if cells[target] == Cell.EXIT}
        if absorbed:
            self._exited += len(absorbed)
            self._remove_agents(absorbed)

    def _choose_target(self, agent: int, current: int) -> int:
        """Return the cell that ``agent`` picks for this tick, which is ``current`` to stay.

        Staying has ``Δ = 0``. A neighbour is a candidate when it is in bounds, not a wall,
        not occupied at the start of the tick, reachable, and not a diagonal past a wall.
        """
        here = self._field[current]
        if here == UNREACHABLE:
            return current

        width, height = self._grid.width, self._grid.height
        cells = self._grid.cells
        x, y = self._xs[agent], self._ys[agent]
        candidates = [(current, self._weight(0))]
        total = candidates[0][1]
        for dx, dy in _MOORE:
            tx, ty = x + dx, y + dy
            if not (0 <= tx < width and 0 <= ty < height):
                continue
            target = ty * width + tx
            if cells[target] == Cell.WALL or self._occupancy[target] != -1:
                continue
            if (
                dx
                and dy
                and (cells[y * width + tx] == Cell.WALL or cells[ty * width + x] == Cell.WALL)
            ):
                continue
            there = self._field[target]
            if there == UNREACHABLE:
                continue
            weight = self._weight(there - here)
            candidates.append((target, weight))
            total += weight

        pick = self._rng.below(total)
        for target, weight in candidates:
            if pick < weight:
                return target
            pick -= weight
        return current

    def _resolve_conflicts(self, targets: dict[int, list[int]]) -> list[tuple[int, int]]:
        """Return ``(agent, target)`` pairs for the agents that move.

        Targets are processed in ascending cell index. A target with one contender is not a
        conflict and is granted directly. Otherwise, with probability ``mu``, nobody moves;
        if not, a uniformly chosen contender wins.
        """
        moves: list[tuple[int, int]] = []
        for target in sorted(targets):
            contenders = targets[target]
            if len(contenders) == 1:
                moves.append((contenders[0], target))
                continue
            if self._rng.below(MU_SCALE) < self._mu_ppm:
                continue
            winner = contenders[self._rng.below(len(contenders))]
            moves.append((winner, target))
        return moves

    def _weight(self, delta: int) -> int:
        """Return the integer weight ``W[delta]`` for a field difference in ``[-3, 3]``."""
        return self._weights[delta + _MAX_DELTA]

    def _cell(self, agent: int) -> int:
        """Return the row-major cell index of ``agent``."""
        return self._ys[agent] * self._grid.width + self._xs[agent]

    def _clear_occupancy(self) -> None:
        """Mark the cells of all current agents as free."""
        for agent in range(len(self._ids)):
            self._occupancy[self._cell(agent)] = -1

    def _index_occupancy(self) -> None:
        """Record the agent position at each occupied cell."""
        for agent in range(len(self._ids)):
            self._occupancy[self._cell(agent)] = agent

    def _remove_agents(self, drop: set[int]) -> None:
        """Remove the agents at positions ``drop``, keeping the others in id order."""
        self._clear_occupancy()
        keep = [agent for agent in range(len(self._ids)) if agent not in drop]
        self._xs = array("H", [self._xs[agent] for agent in keep])
        self._ys = array("H", [self._ys[agent] for agent in keep])
        self._ids = array("I", [self._ids[agent] for agent in keep])
        self._index_occupancy()


def _weight_table(k_s: float) -> tuple[int, ...]:
    """Return ``W[Δ]`` for ``Δ`` in ``[-3, 3]`` as ``round(2**16 * exp(-k_s * Δ))``.

    The table is built once per simulation from seven fixed inputs. Each entry is capped at
    :data:`_WEIGHT_CAP`.
    """
    return tuple(
        min(round(_WEIGHT_ONE * math.exp(-k_s * delta)), _WEIGHT_CAP)
        for delta in range(-_MAX_DELTA, _MAX_DELTA + 1)
    )


def _little_endian(values: array[int]) -> bytes:
    """Return the bytes of ``values`` in little-endian order regardless of the host."""
    copy: array[int] = array(values.typecode, values)
    if sys.byteorder == "big":
        copy.byteswap()
    return copy.tobytes()
