"""Grid model: a rectangular floor whose cells are empty, walls or exits."""

from __future__ import annotations

from enum import IntEnum

MIN_SIDE = 1
MAX_SIDE = 256


class Cell(IntEnum):
    """Kind of a single grid cell. The integer value is its byte encoding."""

    EMPTY = 0
    WALL = 1
    EXIT = 2


class Grid:
    """A ``width`` by ``height`` grid stored row-major in a ``bytearray``.

    Both sides must lie in ``[MIN_SIDE, MAX_SIDE]``. Coordinates are ``(x, y)`` with
    ``x`` the column and ``y`` the row, both starting at zero.
    """

    __slots__ = ("width", "height", "cells")

    width: int
    height: int
    cells: bytearray

    def __init__(self, width: int, height: int) -> None:
        """Create an all-empty grid.

        Raises:
            ValueError: if either side is outside ``[MIN_SIDE, MAX_SIDE]``.
        """
        for name, side in (("width", width), ("height", height)):
            if not MIN_SIDE <= side <= MAX_SIDE:
                raise ValueError(f"{name} must be in [{MIN_SIDE}, {MAX_SIDE}], got {side}")
        self.width = width
        self.height = height
        self.cells = bytearray(width * height)

    def in_bounds(self, x: int, y: int) -> bool:
        """Return whether ``(x, y)`` addresses a cell of this grid."""
        return 0 <= x < self.width and 0 <= y < self.height

    def index(self, x: int, y: int) -> int:
        """Return the row-major offset of ``(x, y)`` into :attr:`cells`.

        Raises:
            IndexError: if ``(x, y)`` is out of bounds.
        """
        if not self.in_bounds(x, y):
            raise IndexError(f"cell ({x}, {y}) is outside {self.width}x{self.height}")
        return y * self.width + x

    def get(self, x: int, y: int) -> Cell:
        """Return the kind of the cell at ``(x, y)``.

        Raises:
            IndexError: if ``(x, y)`` is out of bounds.
        """
        return Cell(self.cells[self.index(x, y)])

    def set(self, x: int, y: int, cell: Cell) -> None:
        """Set the kind of the cell at ``(x, y)``.

        Raises:
            IndexError: if ``(x, y)`` is out of bounds.
        """
        self.cells[self.index(x, y)] = int(cell)

    def to_bytes(self) -> bytes:
        """Return an immutable copy of the cell bytes in row-major order."""
        return bytes(self.cells)
