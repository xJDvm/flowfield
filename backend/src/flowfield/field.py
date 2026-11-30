"""Static floor field: integer travel cost from every cell to the nearest exit.

The field is a multi-source Dijkstra search on the grid, started from all exits at once.
Orthogonal steps cost 2 and diagonal steps cost 3, and a diagonal step is forbidden when
either of the two orthogonal cells it passes between is a wall (no corner cutting).
Costs are small integers, so the priority queue is a ring of four buckets indexed by
``distance % 4``: every step costs at most 3, so the frontier never spans more than four
distinct distances.
"""

from __future__ import annotations

from array import array

from flowfield.grid import Cell, Grid

UNREACHABLE = 0xFFFF
"""Field value of walls and of cells without an admissible route to an exit."""

_DISTANCE_LIMIT = 0xFFFE
"""First distance that cannot be stored.

Cells whose cheapest route costs this much or more are reported as :data:`UNREACHABLE`
instead of being clamped, so every stored value is exact and each reachable non-exit cell
still has a neighbour with a strictly smaller value.
"""

_RING = 4
"""Number of buckets in the priority queue; one more than the largest step cost."""

_WALL = int(Cell.WALL)
_EXIT = int(Cell.EXIT)

# (dx, dy, cost) for the eight Moore neighbours.
_STEPS: tuple[tuple[int, int, int], ...] = (
    (1, 0, 2),
    (-1, 0, 2),
    (0, 1, 2),
    (0, -1, 2),
    (1, 1, 3),
    (1, -1, 3),
    (-1, 1, 3),
    (-1, -1, 3),
)


def compute_field(grid: Grid) -> array[int]:
    """Return the static floor field of ``grid``, row-major, one ``'H'`` value per cell.

    Exits have value 0, walls and cells with no admissible route to an exit have
    :data:`UNREACHABLE`, and every other cell holds its exact chamfer cost to the nearest
    exit, saturating into :data:`UNREACHABLE` at ``_DISTANCE_LIMIT`` and above.
    """
    width = grid.width
    cells = grid.cells
    total = width * grid.height
    dist = [_DISTANCE_LIMIT] * total

    ring: list[list[int]] = [[] for _ in range(_RING)]
    pending = 0
    for index, kind in enumerate(cells):
        if kind == _EXIT:
            dist[index] = 0
            ring[0].append(index)
            pending += 1

    distance = 0
    while pending:
        bucket = ring[distance % _RING]
        while bucket:
            index = bucket.pop()
            pending -= 1
            if dist[index] != distance:
                continue
            x, y = index % width, index // width
            for dx, dy, cost in _STEPS:
                if not _can_step(grid, x, y, dx, dy):
                    continue
                candidate = distance + cost
                if candidate >= _DISTANCE_LIMIT:
                    continue
                target = (y + dy) * width + (x + dx)
                if candidate < dist[target]:
                    dist[target] = candidate
                    ring[candidate % _RING].append(target)
                    pending += 1
        distance += 1

    field = array("H", [UNREACHABLE]) * total
    for index, value in enumerate(dist):
        if value < _DISTANCE_LIMIT:
            field[index] = value
    return field


def _can_step(grid: Grid, x: int, y: int, dx: int, dy: int) -> bool:
    """Return whether a step from ``(x, y)`` by ``(dx, dy)`` may be taken.

    The target must lie inside the grid and must not be a wall. A diagonal step also needs
    both orthogonal cells it passes between to be non-walls.
    """
    tx, ty = x + dx, y + dy
    if not grid.in_bounds(tx, ty) or grid.cells[grid.index(tx, ty)] == _WALL:
        return False
    if dx != 0 and dy != 0:
        cells = grid.cells
        if cells[grid.index(tx, y)] == _WALL or cells[grid.index(x, ty)] == _WALL:
            return False
    return True
