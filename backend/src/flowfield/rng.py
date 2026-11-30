"""PCG32 pseudo-random generator (PCG-XSH-RR 64/32).

The simulation uses this generator instead of :mod:`random` so that every draw is fully
specified by the seed: the same seed and stream produce the same sequence on any platform
and Python version. All arithmetic is exact integer arithmetic modulo 2**64 or 2**32.
"""

__all__ = ["Pcg32"]

_U64_MASK = (1 << 64) - 1
_U32_MASK = (1 << 32) - 1
_MULTIPLIER = 6364136223846793005
_U32_LIMIT = 1 << 32


class Pcg32:
    """Seeded PCG32 generator following the reference ``pcg32_srandom_r`` initialisation.

    Args:
        seed: Initial state, an integer in ``[0, 2**64)``.
        stream: Stream selector, an integer in ``[0, 2**64)``. Different streams with the
            same seed produce unrelated sequences.

    Raises:
        ValueError: If ``seed`` or ``stream`` is outside ``[0, 2**64)``.
    """

    __slots__ = ("_inc", "_state")

    def __init__(self, seed: int, stream: int = 54) -> None:
        if not 0 <= seed <= _U64_MASK:
            raise ValueError(f"seed must be in [0, 2**64), got {seed}")
        if not 0 <= stream <= _U64_MASK:
            raise ValueError(f"stream must be in [0, 2**64), got {stream}")
        self._inc = ((stream << 1) | 1) & _U64_MASK
        self._state = 0
        self.next_u32()
        self._state = (self._state + seed) & _U64_MASK
        self.next_u32()

    def next_u32(self) -> int:
        """Advance the generator and return the next 32-bit output.

        Returns:
            An integer in ``[0, 2**32)``.
        """
        old = self._state
        self._state = (old * _MULTIPLIER + self._inc) & _U64_MASK
        xorshifted = (((old >> 18) ^ old) >> 27) & _U32_MASK
        rot = old >> 59
        return ((xorshifted >> rot) | (xorshifted << ((-rot) & 31))) & _U32_MASK

    def below(self, n: int) -> int:
        """Return a uniform integer in ``[0, n)`` without modulo bias.

        Uses Lemire's multiply-and-reject method: a 32-bit draw is scaled by ``n`` and
        draws falling in the short leftover band are rejected, so every value is equally
        likely. The expected number of draws is below 2.

        Args:
            n: Exclusive upper bound, an integer in ``[1, 2**32]``.

        Returns:
            An integer ``r`` with ``0 <= r < n``.

        Raises:
            ValueError: If ``n`` is not in ``[1, 2**32]``.
        """
        if not 1 <= n <= _U32_LIMIT:
            raise ValueError(f"n must be in [1, 2**32], got {n}")
        threshold = (_U32_LIMIT - n) % n
        while True:
            product = self.next_u32() * n
            if (product & _U32_MASK) >= threshold:
                return product >> 32

    def state(self) -> tuple[int, int]:
        """Return the internal state needed to resume the sequence.

        Returns:
            A pair ``(state, inc)`` of 64-bit integers.
        """
        return self._state, self._inc
