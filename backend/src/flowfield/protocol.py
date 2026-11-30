"""Wire format of the ``/ws`` session protocol (``docs/DESIGN.md`` §3.5).

Client messages are JSON text. :func:`parse_client_message` validates them against a strict
schema before anything reaches the simulation: unknown or missing fields, values of the wrong
JSON type (``bool`` is never an integer), out-of-range numbers and out-of-grid cells are all
rejected with :class:`ProtocolError`, and no other exception escapes.

Server frames are fixed-layout little-endian binary; :func:`encode_frame` writes the 28-byte
header followed by the agent positions. Control messages (``welcome``, ``grid``) are returned
as dictionaries that the server serialises to JSON.
"""

from __future__ import annotations

import base64
import json
import struct
import sys
from array import array
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import chain
from typing import Any, Literal, NoReturn

from flowfield.sim import MAX_K_S, EditKind, Params, Simulation

__all__ = [
    "FLAG_PLAYING",
    "FRAME_HEADER_SIZE",
    "MAX_EDIT_CELLS",
    "MAX_MESSAGE_CHARS",
    "PROTOCOL_VERSION",
    "ClientMessage",
    "ControlMsg",
    "EditMsg",
    "ErrorCode",
    "ProtocolError",
    "ResetMsg",
    "SpeedMsg",
    "encode_frame",
    "grid_message",
    "parse_client_message",
    "welcome",
]

PROTOCOL_VERSION = 1
"""Version of the wire protocol, sent in ``welcome`` and in every binary frame header."""

MAX_MESSAGE_CHARS = 65536
"""Largest accepted client message, in characters (64 KiB of ASCII JSON)."""

MAX_EDIT_CELLS = 4096
"""Largest number of cells accepted in one edit."""

FLAG_PLAYING = 0x01
"""Frame flag bit 0: the session is currently playing."""

ErrorCode = Literal["bad_message", "too_large", "rate_limited"]
"""Error codes of the ``error`` message."""

_FRAME_HEADER = struct.Struct("<2sBBIIII8s")
FRAME_HEADER_SIZE = _FRAME_HEADER.size
"""Size of a binary frame header in bytes: magic, version, flags, counters, count, digest."""

_FRAME_MAGIC = b"FF"
_SPEED_MIN = 1
_SPEED_MAX = 60
_RESET_SEED_MAX = (1 << 32) - 1
_RESET_SIDE_MIN = 16
_RESET_SIDE_MAX = 256
_RESET_AGENTS_MAX = 10_000
_RESET_MU_MAX = 0.9

_EDIT_KINDS: dict[str, EditKind] = {
    "wall": "wall",
    "erase": "erase",
    "exit": "exit",
    "spawn": "spawn",
}
_CONTROL_ACTIONS: dict[str, Literal["play", "pause", "step"]] = {
    "play": "play",
    "pause": "pause",
    "step": "step",
}
_EDIT_FIELDS = frozenset({"t", "kind", "cells"})
_CONTROL_FIELDS = frozenset({"t", "action"})
_SPEED_FIELDS = frozenset({"t", "tps"})
_RESET_FIELDS = frozenset({"t", "seed", "width", "height", "agents", "mu", "ks"})


class ProtocolError(Exception):
    """A client message or request violates the protocol.

    Attributes:
        code: The ``code`` sent in the ``error`` message.
        detail: A short human-readable explanation. It never echoes client input.
    """

    def __init__(self, code: ErrorCode, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EditMsg:
    """A request to change terrain or spawn agents; see :class:`flowfield.sim.Edit`."""

    kind: EditKind
    cells: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class ControlMsg:
    """A playback command: start, stop, or advance one tick while paused."""

    action: Literal["play", "pause", "step"]


@dataclass(frozen=True)
class SpeedMsg:
    """A request to run at ``tps`` ticks per second, in ``[1, 60]``."""

    tps: int


@dataclass(frozen=True)
class ResetMsg:
    """A request to start a new simulation with the given parameters."""

    seed: int
    width: int
    height: int
    agents: int
    mu: float
    ks: float


ClientMessage = EditMsg | ControlMsg | SpeedMsg | ResetMsg


def parse_client_message(raw: str, width: int, height: int) -> ClientMessage:
    """Validate one client text message against the schema of DESIGN.md §3.5.

    Args:
        raw: The text of the WebSocket message.
        width: Width of the current grid, used to check edit coordinates.
        height: Height of the current grid, used to check edit coordinates.

    Returns:
        The parsed message.

    Raises:
        ProtocolError: With code ``too_large`` if ``raw`` exceeds :data:`MAX_MESSAGE_CHARS`
            or an edit lists more than :data:`MAX_EDIT_CELLS` cells, and with code
            ``bad_message`` for any other violation.
    """
    if len(raw) > MAX_MESSAGE_CHARS:
        raise ProtocolError("too_large", f"message exceeds {MAX_MESSAGE_CHARS} characters")
    try:
        data = json.loads(
            raw,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("bad_message", "message is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProtocolError("bad_message", "message must be a JSON object")

    kind = data.get("t")
    if kind == "edit":
        return _parse_edit(data, width, height)
    if kind == "control":
        return _parse_control(data)
    if kind == "speed":
        return _parse_speed(data)
    if kind == "reset":
        return _parse_reset(data)
    raise ProtocolError("bad_message", "unknown message type")


def encode_frame(sim: Simulation, playing: bool) -> bytes:
    """Encode the current state of ``sim`` as one binary frame.

    The layout is little-endian: magic ``b"FF"``, version ``u8``, flags ``u8``, ``tick``,
    ``exited``, ``removed`` and ``count`` as ``u32``, the 8-byte digest, then ``count`` pairs
    of ``(x, y)`` as ``u16``, in agent-id order. The header is :data:`FRAME_HEADER_SIZE`
    bytes long.

    Args:
        sim: The simulation to snapshot.
        playing: Whether the session is playing; sets :data:`FLAG_PLAYING`.
    """
    positions = sim.positions()
    header = _FRAME_HEADER.pack(
        _FRAME_MAGIC,
        PROTOCOL_VERSION,
        FLAG_PLAYING if playing else 0,
        sim.tick,
        sim.exited,
        sim.removed,
        len(positions),
        sim.digest(),
    )
    body = array("H", chain.from_iterable(positions))
    return header + _little_endian_bytes(body)


def welcome(sim: Simulation, params: Params, limits: Mapping[str, int]) -> dict[str, object]:
    """Build the ``welcome`` message that opens a session.

    Args:
        sim: The simulation the session starts with; supplies the current tick.
        params: The parameters ``sim`` was created from; supplies the grid size and seed.
        limits: The server limits to advertise, such as the message size and rate caps.
    """
    return {
        "t": "welcome",
        "v": PROTOCOL_VERSION,
        "width": params.width,
        "height": params.height,
        "seed": params.seed,
        "tick": sim.tick,
        "limits": dict(limits),
    }


def grid_message(sim: Simulation) -> dict[str, object]:
    """Build the ``grid`` message carrying the terrain and floor field of ``sim``.

    The ``cells`` field is the base64 encoding of the row-major cell bytes. The ``field``
    field is the base64 encoding of the floor field as little-endian ``u16`` values.
    """
    field = _little_endian_bytes(sim.field)
    return {
        "t": "grid",
        "width": sim.grid.width,
        "height": sim.grid.height,
        "cells": base64.b64encode(sim.grid.to_bytes()).decode("ascii"),
        "field": base64.b64encode(field).decode("ascii"),
    }


def _little_endian_bytes(values: array[int]) -> bytes:
    """Return the bytes of ``values`` in little-endian order regardless of the host."""
    copy: array[int] = array(values.typecode, values)
    if sys.byteorder == "big":
        copy.byteswap()
    return copy.tobytes()


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, rejecting a repeated field name instead of keeping the last one."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("bad_message", "duplicate field")
        result[key] = value
    return result


def _reject_constant(_name: str) -> NoReturn:
    """Refuse ``NaN``, ``Infinity`` and ``-Infinity``, which are not valid JSON."""
    raise ValueError("non-finite constant")


def _parse_edit(data: dict[str, Any], width: int, height: int) -> EditMsg:
    _check_fields(data, _EDIT_FIELDS)
    kind = _EDIT_KINDS.get(data["kind"]) if isinstance(data["kind"], str) else None
    if kind is None:
        raise ProtocolError("bad_message", "kind must be wall, erase, exit or spawn")
    raw_cells = data["cells"]
    if not isinstance(raw_cells, list):
        raise ProtocolError("bad_message", "cells must be a list")
    if len(raw_cells) > MAX_EDIT_CELLS:
        raise ProtocolError("too_large", f"an edit may list at most {MAX_EDIT_CELLS} cells")
    cells: list[tuple[int, int]] = []
    for item in raw_cells:
        if not isinstance(item, list) or len(item) != 2:
            raise ProtocolError("bad_message", "each cell must be an [x, y] pair")
        x, y = _integer(item[0], 0, width - 1, "cell x"), _integer(item[1], 0, height - 1, "cell y")
        cells.append((x, y))
    return EditMsg(kind=kind, cells=tuple(cells))


def _parse_control(data: dict[str, Any]) -> ControlMsg:
    _check_fields(data, _CONTROL_FIELDS)
    action = data["action"]
    value = _CONTROL_ACTIONS.get(action) if isinstance(action, str) else None
    if value is None:
        raise ProtocolError("bad_message", "action must be play, pause or step")
    return ControlMsg(action=value)


def _parse_speed(data: dict[str, Any]) -> SpeedMsg:
    _check_fields(data, _SPEED_FIELDS)
    return SpeedMsg(tps=_integer(data["tps"], _SPEED_MIN, _SPEED_MAX, "tps"))


def _parse_reset(data: dict[str, Any]) -> ResetMsg:
    _check_fields(data, _RESET_FIELDS)
    width = _integer(data["width"], _RESET_SIDE_MIN, _RESET_SIDE_MAX, "width")
    height = _integer(data["height"], _RESET_SIDE_MIN, _RESET_SIDE_MAX, "height")
    agents = _integer(data["agents"], 0, _RESET_AGENTS_MAX, "agents")
    if agents > width * height:
        raise ProtocolError("bad_message", "agents exceeds the number of cells")
    return ResetMsg(
        seed=_integer(data["seed"], 0, _RESET_SEED_MAX, "seed"),
        width=width,
        height=height,
        agents=agents,
        mu=_real(data["mu"], 0.0, _RESET_MU_MAX, "mu"),
        ks=_real(data["ks"], 0.0, MAX_K_S, "ks"),
    )


def _check_fields(data: dict[str, Any], expected: frozenset[str]) -> None:
    """Reject fields outside ``expected`` and fields of ``expected`` that are missing."""
    if not data.keys() <= expected:
        raise ProtocolError("bad_message", "unknown field")
    if not expected <= data.keys():
        raise ProtocolError("bad_message", "missing field")


def _integer(value: object, low: int, high: int, name: str) -> int:
    """Return ``value`` if it is a JSON integer (not a ``bool``) in ``[low, high]``."""
    if type(value) is not int or not low <= value <= high:
        raise ProtocolError("bad_message", f"{name} must be an integer in [{low}, {high}]")
    return value


def _real(value: object, low: float, high: float, name: str) -> float:
    """Return ``value`` as a float if it is a finite JSON number in ``[low, high]``.

    Comparisons run before any conversion, so an integer too large for a float is rejected
    rather than overflowing, and ``NaN`` fails the range test.
    """
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ProtocolError("bad_message", f"{name} must be a number in [{low}, {high}]")
    return float(value)
