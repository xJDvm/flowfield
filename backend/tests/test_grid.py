import pytest
from hypothesis import given
from hypothesis import strategies as st

from flowfield.grid import MAX_SIDE, MIN_SIDE, Cell, Grid

sides = st.integers(min_value=MIN_SIDE, max_value=MAX_SIDE)
cell_kinds = st.sampled_from(list(Cell))


def test_cell_byte_encoding() -> None:
    assert (Cell.EMPTY, Cell.WALL, Cell.EXIT) == (0, 1, 2)


def test_new_grid_is_all_empty() -> None:
    grid = Grid(3, 2)
    assert grid.cells == bytearray(6)
    assert all(grid.get(x, y) is Cell.EMPTY for x in range(3) for y in range(2))


def test_smallest_grid() -> None:
    grid = Grid(1, 1)
    assert len(grid.cells) == 1
    assert grid.index(0, 0) == 0
    grid.set(0, 0, Cell.EXIT)
    assert grid.get(0, 0) is Cell.EXIT


def test_largest_grid() -> None:
    grid = Grid(MAX_SIDE, MAX_SIDE)
    assert len(grid.cells) == 256 * 256
    last = (MAX_SIDE - 1, MAX_SIDE - 1)
    grid.set(*last, Cell.WALL)
    assert grid.get(*last) is Cell.WALL
    assert grid.index(*last) == 256 * 256 - 1


@pytest.mark.parametrize(
    ("width", "height"),
    [(0, 1), (1, 0), (-1, 1), (1, -5), (257, 1), (1, 257), (0, 0), (300, 300)],
)
def test_out_of_range_sides_are_rejected(width: int, height: int) -> None:
    with pytest.raises(ValueError):
        Grid(width, height)


def test_index_is_row_major() -> None:
    grid = Grid(4, 3)
    assert grid.index(0, 0) == 0
    assert grid.index(3, 0) == 3
    assert grid.index(0, 1) == 4
    assert grid.index(2, 2) == 10


def test_set_then_get_touches_only_one_cell() -> None:
    grid = Grid(4, 3)
    grid.set(1, 2, Cell.WALL)
    assert grid.get(1, 2) is Cell.WALL
    assert grid.cells.count(1) == 1
    assert grid.cells[grid.index(1, 2)] == 1


def test_set_overwrites_previous_kind() -> None:
    grid = Grid(2, 2)
    grid.set(0, 1, Cell.EXIT)
    grid.set(0, 1, Cell.EMPTY)
    assert grid.get(0, 1) is Cell.EMPTY


@pytest.mark.parametrize(
    ("x", "y"),
    [(-1, 0), (0, -1), (3, 0), (0, 2), (3, 2), (-1, -1)],
)
def test_out_of_bounds_access_raises(x: int, y: int) -> None:
    grid = Grid(3, 2)
    assert not grid.in_bounds(x, y)
    with pytest.raises(IndexError):
        grid.index(x, y)
    with pytest.raises(IndexError):
        grid.get(x, y)
    with pytest.raises(IndexError):
        grid.set(x, y, Cell.WALL)
    assert grid.cells == bytearray(6)


@pytest.mark.parametrize(("x", "y"), [(0, 0), (2, 1), (1, 0)])
def test_in_bounds_accepts_edges(x: int, y: int) -> None:
    assert Grid(3, 2).in_bounds(x, y)


def test_to_bytes_round_trip() -> None:
    grid = Grid(3, 2)
    grid.set(0, 0, Cell.WALL)
    grid.set(2, 1, Cell.EXIT)
    data = grid.to_bytes()
    assert data == bytes([1, 0, 0, 0, 0, 2])
    restored = Grid(3, 2)
    restored.cells[:] = data
    assert restored.cells == grid.cells
    assert restored.get(2, 1) is Cell.EXIT


def test_to_bytes_is_a_copy() -> None:
    grid = Grid(2, 2)
    data = grid.to_bytes()
    grid.set(1, 1, Cell.WALL)
    assert data == bytes(4)
    assert isinstance(data, bytes)


@given(
    width=sides,
    height=sides,
    edits=st.lists(
        st.tuples(st.integers(), st.integers(), cell_kinds),
        max_size=50,
    ),
)
def test_random_edits_round_trip_through_bytes(
    width: int, height: int, edits: list[tuple[int, int, Cell]]
) -> None:
    grid = Grid(width, height)
    expected: dict[tuple[int, int], Cell] = {}
    for x, y, cell in edits:
        if grid.in_bounds(x, y):
            grid.set(x, y, cell)
            expected[(x, y)] = cell
    data = grid.to_bytes()
    assert len(data) == width * height
    restored = Grid(width, height)
    restored.cells[:] = data
    for x in range(width):
        for y in range(height):
            assert restored.get(x, y) is expected.get((x, y), Cell.EMPTY)


@given(width=sides, height=sides, x=st.integers(), y=st.integers())
def test_in_bounds_matches_index(width: int, height: int, x: int, y: int) -> None:
    grid = Grid(width, height)
    if grid.in_bounds(x, y):
        assert 0 <= grid.index(x, y) < width * height
    else:
        with pytest.raises(IndexError):
            grid.index(x, y)


@given(width=st.integers(), height=st.integers())
def test_sides_outside_range_are_rejected(width: int, height: int) -> None:
    valid = MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE
    if valid:
        assert len(Grid(width, height).cells) == width * height
    else:
        with pytest.raises(ValueError):
            Grid(width, height)
