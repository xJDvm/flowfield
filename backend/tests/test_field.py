from __future__ import annotations

from array import array

from hypothesis import given
from hypothesis import strategies as st

from flowfield.field import UNREACHABLE, compute_field
from flowfield.grid import Cell, Grid

_NEIGHBOURS = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (dx, dy) != (0, 0)]
_INF = 1 << 30


def _build(rows: list[str]) -> Grid:
    """Build a grid from text rows: ``.`` empty, ``#`` wall, ``E`` exit."""
    symbols = {".": Cell.EMPTY, "#": Cell.WALL, "E": Cell.EXIT}
    grid = Grid(len(rows[0]), len(rows))
    for y, row in enumerate(rows):
        for x, symbol in enumerate(row):
            grid.set(x, y, symbols[symbol])
    return grid


def _admissible(grid: Grid, x: int, y: int, dx: int, dy: int) -> bool:
    """Independent statement of the move rule: in bounds, no walls, no corner cutting."""
    tx, ty = x + dx, y + dy
    if not grid.in_bounds(tx, ty) or grid.get(tx, ty) is Cell.WALL:
        return False
    if dx and dy:
        return grid.get(tx, y) is not Cell.WALL and grid.get(x, ty) is not Cell.WALL
    return True


def _cost(dx: int, dy: int) -> int:
    return 3 if dx and dy else 2


def _value(field: array[int], grid: Grid, x: int, y: int) -> int:
    return field[grid.index(x, y)]


def _reference_field(grid: Grid) -> list[int]:
    """Bellman-Ford relaxation to a fixed point; slow but obviously correct."""
    best = [_INF] * (grid.width * grid.height)
    for y in range(grid.height):
        for x in range(grid.width):
            if grid.get(x, y) is Cell.EXIT:
                best[grid.index(x, y)] = 0
    changed = True
    while changed:
        changed = False
        for y in range(grid.height):
            for x in range(grid.width):
                if grid.get(x, y) is Cell.WALL:
                    continue
                for dx, dy in _NEIGHBOURS:
                    if not _admissible(grid, x, y, dx, dy):
                        continue
                    candidate = best[grid.index(x + dx, y + dy)] + _cost(dx, dy)
                    if candidate < best[grid.index(x, y)]:
                        best[grid.index(x, y)] = candidate
                        changed = True
    return [UNREACHABLE if value >= _INF else value for value in best]


def test_field_is_row_major_array_of_the_grid_size() -> None:
    field = compute_field(Grid(4, 3))
    assert field.typecode == "H"
    assert len(field) == 12


def test_corridor_grows_by_two_per_cell() -> None:
    assert list(compute_field(_build(["E....."]))) == [0, 2, 4, 6, 8, 10]


def test_corridor_with_exit_at_far_end() -> None:
    assert list(compute_field(_build(["....E"]))) == [8, 6, 4, 2, 0]


def test_room_with_door_matches_hand_computed_values() -> None:
    # Wall column at x=2 for rows 0 and 1; the only door is (2, 2).
    grid = _build(
        [
            "..#.E",
            "..#..",
            ".....",
        ]
    )
    field = compute_field(grid)
    assert _value(field, grid, 4, 0) == 0
    assert _value(field, grid, 3, 0) == 2
    assert _value(field, grid, 4, 1) == 2
    assert _value(field, grid, 3, 1) == 3
    assert _value(field, grid, 4, 2) == 4
    assert _value(field, grid, 3, 2) == 5
    assert _value(field, grid, 2, 2) == 7
    assert _value(field, grid, 1, 2) == 9
    assert _value(field, grid, 2, 0) == UNREACHABLE
    assert _value(field, grid, 2, 1) == UNREACHABLE


def test_bag_behind_a_wall_is_unreachable() -> None:
    grid = _build(
        [
            "E.#",
            "..#",
            "..#",
        ]
    )
    field = compute_field(grid)
    assert [_value(field, grid, 2, y) for y in range(3)] == [UNREACHABLE] * 3
    assert _value(field, grid, 1, 1) == 3
    assert _value(field, grid, 1, 2) == 5


def test_pocket_closed_by_corner_rule_is_unreachable() -> None:
    # (2, 2) touches (1, 1) only diagonally, and both cells between them are walls,
    # so the corner rule keeps the pocket cut off.
    grid = _build(
        [
            "E..",
            "..#",
            ".#.",
        ]
    )
    field = compute_field(grid)
    assert _value(field, grid, 2, 2) == UNREACHABLE
    assert _value(field, grid, 1, 1) == 3


def test_diagonal_is_blocked_by_wall_at_corner() -> None:
    grid = _build(
        [
            "E#",
            "..",
        ]
    )
    field = compute_field(grid)
    assert _value(field, grid, 0, 1) == 2
    assert _value(field, grid, 1, 1) == 4
    assert _value(field, grid, 1, 0) == UNREACHABLE


def test_diagonal_is_blocked_by_wall_at_other_corner() -> None:
    grid = _build(
        [
            "E.",
            "#.",
        ]
    )
    field = compute_field(grid)
    assert _value(field, grid, 1, 1) == 4
    assert _value(field, grid, 0, 1) == UNREACHABLE


def test_diagonal_is_taken_when_corners_are_open() -> None:
    assert list(compute_field(_build(["E.", ".."]))) == [0, 2, 2, 3]


def test_no_exits_makes_every_cell_unreachable() -> None:
    grid = _build(["...", ".#.", "..."])
    assert list(compute_field(grid)) == [UNREACHABLE] * 9


def test_single_exit_cell_has_value_zero() -> None:
    assert list(compute_field(_build(["E"]))) == [0]


def test_single_empty_cell_is_unreachable() -> None:
    assert list(compute_field(_build(["."]))) == [UNREACHABLE]


def test_nearest_of_several_exits_wins() -> None:
    assert list(compute_field(_build(["E...E"]))) == [0, 2, 4, 2, 0]


def test_saturation_keeps_every_stored_value_below_the_limit() -> None:
    # A serpentine corridor costs more than 0xFFFE to traverse, so the far end must be
    # reported as UNREACHABLE instead of being clamped to a value that breaks I5.
    rows = []
    for y in range(256):
        if y % 2 == 0:
            rows.append("." * 256)
        else:
            gap = 255 if (y // 2) % 2 == 0 else 0
            rows.append("".join("." if x == gap else "#" for x in range(256)))
    rows[0] = "E" + rows[0][1:]
    grid = _build(rows)
    field = compute_field(grid)
    assert _value(field, grid, 1, 0) == 2
    assert _value(field, grid, 255, 0) == 510
    assert _value(field, grid, 0, 254) == UNREACHABLE
    assert all(value < 0xFFFE or value == UNREACHABLE for value in field)


cell_kinds = st.sampled_from([Cell.EMPTY] * 5 + [Cell.WALL] * 3 + [Cell.EXIT])


@st.composite
def small_grids(draw: st.DrawFn) -> Grid:
    width = draw(st.integers(min_value=1, max_value=10))
    height = draw(st.integers(min_value=1, max_value=10))
    kinds = draw(st.lists(cell_kinds, min_size=width * height, max_size=width * height))
    grid = Grid(width, height)
    grid.cells[:] = bytes(int(kind) for kind in kinds)
    return grid


@given(grid=small_grids())
def test_field_satisfies_invariant_i5(grid: Grid) -> None:
    field = compute_field(grid)
    for y in range(grid.height):
        for x in range(grid.width):
            value = _value(field, grid, x, y)
            kind = grid.get(x, y)
            if kind is Cell.WALL:
                assert value == UNREACHABLE
            elif kind is Cell.EXIT:
                assert value == 0
            elif value != UNREACHABLE:
                assert any(
                    _admissible(grid, x, y, dx, dy) and _value(field, grid, x + dx, y + dy) < value
                    for dx, dy in _NEIGHBOURS
                ), f"cell ({x}, {y}) with value {value} has no descending neighbour"


@given(grid=small_grids())
def test_field_matches_bellman_ford_reference(grid: Grid) -> None:
    assert list(compute_field(grid)) == _reference_field(grid)
