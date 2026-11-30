"""Tests for :mod:`flowfield.protocol`: client validation, binary frames and JSON messages.

The frame layout is checked against ``struct`` unpacking rather than against the encoder's own
constants. ``web/test/fixtures/frame.bin`` is a frame produced by :func:`encode_frame` for the
sample simulation in :func:`_fixture_sim`; the web client decodes it in its own tests.
"""

from __future__ import annotations

import base64
import json
import os
import struct
from pathlib import Path
from typing import Any, Literal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flowfield.protocol import (
    FLAG_PLAYING,
    FRAME_HEADER_SIZE,
    MAX_EDIT_CELLS,
    MAX_MESSAGE_CHARS,
    PROTOCOL_VERSION,
    ControlMsg,
    EditMsg,
    ProtocolError,
    ResetMsg,
    SpeedMsg,
    encode_frame,
    grid_message,
    parse_client_message,
    welcome,
)
from flowfield.sim import Edit, EditKind, Params, Simulation

_PROPERTY = settings(max_examples=100, deadline=None)
_SIM_PROPERTY = settings(max_examples=50, deadline=None)

_HEADER = "<2sBBIIII8s"
_FIXTURE = Path(__file__).resolve().parents[2] / "web" / "test" / "fixtures" / "frame.bin"
_WIDTH = 16
_HEIGHT = 16


def _msg(**fields: object) -> str:
    """Serialise a client message from keyword fields."""
    return json.dumps(fields)


def _parse(raw: str) -> object:
    """Parse ``raw`` against the default 16x16 grid."""
    return parse_client_message(raw, _WIDTH, _HEIGHT)


def _fixture_sim() -> Simulation:
    """Return the sample simulation behind ``web/test/fixtures/frame.bin``."""
    return Simulation(Params(width=16, height=16, seed=7, agents=5))


def _header_fields(frame: bytes) -> tuple[bytes, int, int, int, int, int, int, bytes]:
    """Unpack the 28-byte header with an explicit little-endian struct format."""
    magic, version, flags, tick, exited, removed, count, digest = struct.unpack_from(_HEADER, frame)
    return magic, version, flags, tick, exited, removed, count, digest


def _body_positions(frame: bytes, count: int) -> list[tuple[int, int]]:
    """Unpack the ``count`` (x, y) pairs that follow the header."""
    flat = struct.unpack_from(f"<{2 * count}H", frame, FRAME_HEADER_SIZE)
    return list(zip(flat[0::2], flat[1::2], strict=True))


# --- Frame encoding ---------------------------------------------------------------------------


def test_header_is_28_bytes() -> None:
    assert FRAME_HEADER_SIZE == 28
    assert struct.calcsize(_HEADER) == 28


def test_header_round_trip_with_struct() -> None:
    sim = _fixture_sim()
    for _ in range(3):
        sim.step()
    frame = encode_frame(sim, playing=True)
    magic, version, flags, tick, exited, removed, count, digest = _header_fields(frame)
    assert magic == b"FF"
    assert version == PROTOCOL_VERSION == 1
    assert flags == FLAG_PLAYING == 0x01
    assert tick == sim.tick == 3
    assert exited == sim.exited
    assert removed == sim.removed
    assert count == len(sim.positions()) == 5
    assert digest == sim.digest()
    assert len(frame) == FRAME_HEADER_SIZE + 4 * count


def test_header_bytes_are_little_endian() -> None:
    sim = _fixture_sim()
    frame = encode_frame(sim, playing=False)
    assert frame[:4] == b"FF\x01\x00"
    assert frame[4:8] == struct.pack("<I", sim.tick) == b"\x00\x00\x00\x00"
    assert frame[12:16] == struct.pack("<I", sim.removed)
    assert frame[16:20] == struct.pack("<I", 5)
    assert frame[20:28] == sim.digest()


def test_flag_bit_zero_reflects_playing() -> None:
    sim = _fixture_sim()
    assert _header_fields(encode_frame(sim, playing=True))[2] == 1
    assert _header_fields(encode_frame(sim, playing=False))[2] == 0


def test_body_lists_positions_in_agent_order() -> None:
    sim = _fixture_sim()
    sim.step()
    frame = encode_frame(sim, playing=True)
    count = _header_fields(frame)[6]
    assert _body_positions(frame, count) == sim.positions()


def test_removed_agents_are_counted_in_header() -> None:
    sim = _fixture_sim()
    doomed = tuple(sim.positions()[:2])
    sim.apply(Edit(kind="wall", cells=doomed))
    sim.step()
    frame = encode_frame(sim, playing=True)
    _, _, _, _, _, removed, count, _ = _header_fields(frame)
    assert removed == 2
    assert count == 3
    assert _body_positions(frame, count) == sim.positions()


def test_frame_for_empty_simulation_has_header_only() -> None:
    sim = Simulation(Params(width=16, height=16, seed=0, agents=0))
    frame = encode_frame(sim, playing=True)
    assert len(frame) == FRAME_HEADER_SIZE
    assert _header_fields(frame)[6] == 0


@_SIM_PROPERTY
@given(
    seed=st.integers(0, 2**64 - 1),
    width=st.integers(16, 40),
    height=st.integers(16, 40),
    agents=st.integers(0, 60),
    steps=st.integers(0, 8),
    playing=st.booleans(),
)
def test_frame_header_matches_simulation_state(
    seed: int, width: int, height: int, agents: int, steps: int, playing: bool
) -> None:
    sim = Simulation(Params(width=width, height=height, seed=seed, agents=agents))
    for _ in range(steps):
        sim.step()
    frame = encode_frame(sim, playing=playing)
    magic, version, flags, tick, exited, removed, count, digest = _header_fields(frame)
    assert (magic, version) == (b"FF", 1)
    assert flags == (FLAG_PLAYING if playing else 0)
    assert (tick, exited, removed) == (sim.tick, sim.exited, sim.removed)
    assert count == agents
    assert digest == sim.digest()
    assert _body_positions(frame, count) == sim.positions()


def test_frame_fixture_matches_encoder() -> None:
    """Check ``web/test/fixtures/frame.bin`` against the current encoder.

    The fixture is the playing frame of ``Simulation(Params(width=16, height=16, seed=7,
    agents=5))`` taken before any step. After an intentional format change, regenerate it
    from the ``backend`` directory with::

        FLOWFIELD_REGEN_FIXTURE=1 uv run pytest -q tests/test_protocol.py -k fixture
    """
    expected = encode_frame(_fixture_sim(), playing=True)
    if os.environ.get("FLOWFIELD_REGEN_FIXTURE") == "1":
        _FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        _FIXTURE.write_bytes(expected)
    assert _FIXTURE.read_bytes() == expected


# --- Grid and control messages ----------------------------------------------------------------


def test_grid_message_carries_cells_and_little_endian_field() -> None:
    sim = _fixture_sim()
    sim.apply(Edit(kind="wall", cells=((3, 3), (4, 3))))
    sim.apply(Edit(kind="exit", cells=((0, 0),)))
    sim.step()
    message = grid_message(sim)
    assert set(message) == {"t", "width", "height", "cells", "field"}
    assert message["t"] == "grid"
    assert message["width"] == 16
    assert message["height"] == 16
    assert base64.b64decode(str(message["cells"]), validate=True) == sim.grid.to_bytes()
    field_bytes = base64.b64decode(str(message["field"]), validate=True)
    assert field_bytes == struct.pack(f"<{len(sim.field)}H", *sim.field)
    assert len(field_bytes) == 2 * 16 * 16


def test_welcome_message_fields() -> None:
    sim = _fixture_sim()
    params = Params(width=16, height=16, seed=7, agents=5)
    limits = {"max_message_bytes": MAX_MESSAGE_CHARS, "max_edit_cells": MAX_EDIT_CELLS}
    message = welcome(sim, params, limits)
    assert message == {
        "t": "welcome",
        "v": 1,
        "width": 16,
        "height": 16,
        "seed": 7,
        "tick": 0,
        "limits": limits,
    }


# --- Client message parsing: valid input ------------------------------------------------------


@pytest.mark.parametrize("kind", ["wall", "erase", "exit", "spawn"])
def test_edit_accepts_every_kind(kind: EditKind) -> None:
    message = _parse(_msg(t="edit", kind=kind, cells=[[0, 0], [15, 15]]))
    assert message == EditMsg(kind=kind, cells=((0, 0), (15, 15)))


def test_edit_accepts_empty_cell_list() -> None:
    assert _parse(_msg(t="edit", kind="wall", cells=[])) == EditMsg("wall", ())


def test_edit_accepts_exactly_the_cell_limit() -> None:
    cells = [[0, 0]] * MAX_EDIT_CELLS
    message = _parse(_msg(t="edit", kind="erase", cells=cells))
    assert isinstance(message, EditMsg)
    assert len(message.cells) == MAX_EDIT_CELLS


@pytest.mark.parametrize("action", ["play", "pause", "step"])
def test_control_accepts_every_action(action: Literal["play", "pause", "step"]) -> None:
    assert _parse(_msg(t="control", action=action)) == ControlMsg(action=action)


@pytest.mark.parametrize("tps", [1, 60])
def test_speed_accepts_bounds(tps: int) -> None:
    assert _parse(_msg(t="speed", tps=tps)) == SpeedMsg(tps=tps)


def test_reset_accepts_bounds() -> None:
    raw = _msg(t="reset", seed=2**32 - 1, width=256, height=256, agents=10_000, mu=0.9, ks=10)
    assert _parse(raw) == ResetMsg(
        seed=2**32 - 1, width=256, height=256, agents=10_000, mu=0.9, ks=10.0
    )
    low = _msg(t="reset", seed=0, width=16, height=16, agents=0, mu=0, ks=0)
    assert _parse(low) == ResetMsg(seed=0, width=16, height=16, agents=0, mu=0.0, ks=0.0)


def test_reset_accepts_agents_filling_the_grid() -> None:
    raw = _msg(t="reset", seed=1, width=16, height=16, agents=256, mu=0.1, ks=2.5)
    assert isinstance(_parse(raw), ResetMsg)


def test_surrounding_whitespace_is_allowed() -> None:
    assert _parse('  \n{"t": "speed", "tps": 5}\t ') == SpeedMsg(tps=5)


def test_padding_to_the_size_limit_is_accepted() -> None:
    base = _msg(t="control", action="play")
    padded = base + " " * (MAX_MESSAGE_CHARS - len(base))
    assert _parse(padded) == ControlMsg(action="play")


# --- Client message parsing: each error path --------------------------------------------------


def _assert_rejected(raw: str, code: str = "bad_message", width: int = _WIDTH) -> None:
    with pytest.raises(ProtocolError) as info:
        parse_client_message(raw, width, _HEIGHT)
    assert info.value.code == code
    assert info.value.detail


def test_protocol_error_carries_code_and_detail() -> None:
    error = ProtocolError("too_large", "message exceeds limit")
    assert error.code == "too_large"
    assert error.detail == "message exceeds limit"
    assert "too_large" in str(error)


def test_oversize_message_is_too_large() -> None:
    _assert_rejected("x" * (MAX_MESSAGE_CHARS + 1), code="too_large")


def test_oversize_valid_looking_message_is_too_large() -> None:
    base = _msg(t="control", action="play")
    _assert_rejected(base + " " * (MAX_MESSAGE_CHARS + 1 - len(base)), code="too_large")


def test_too_many_edit_cells_is_too_large() -> None:
    raw = _msg(t="edit", kind="wall", cells=[[0, 0]] * (MAX_EDIT_CELLS + 1))
    _assert_rejected(raw, code="too_large")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "{",
        "[]",
        '"speed"',
        "42",
        "null",
        "{}",
        '{"t": 5}',
        '{"t": []}',
        '{"t": "pong"}',
        '{"t": "EDIT", "kind": "wall", "cells": []}',
    ],
)
def test_non_object_or_unknown_type_is_rejected(raw: str) -> None:
    _assert_rejected(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"t":"speed"}',
        '{"t":"speed","tps":5,"extra":1}',
        '{"t":"speed","tps":5,"tps":6}',
        '{"t":"speed","tps":true}',
        '{"t":"speed","tps":false}',
        '{"t":"speed","tps":1.0}',
        '{"t":"speed","tps":"5"}',
        '{"t":"speed","tps":null}',
        '{"t":"speed","tps":0}',
        '{"t":"speed","tps":61}',
        '{"t":"speed","tps":-1}',
        '{"t":"speed","tps":NaN}',
        '{"t":"speed","tps":Infinity}',
        '{"t":"speed","tps":-Infinity}',
        '{"t":"speed","tps":' + "1" * 5000 + "}",
        '{"t":"speed","tps":[5]}',
    ],
)
def test_speed_violations_are_rejected(raw: str) -> None:
    _assert_rejected(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"t":"control"}',
        '{"t":"control","action":"stop"}',
        '{"t":"control","action":["play"]}',
        '{"t":"control","action":5}',
        '{"t":"control","action":"play","tps":5}',
    ],
)
def test_control_violations_are_rejected(raw: str) -> None:
    _assert_rejected(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"t":"edit","cells":[]}',
        '{"t":"edit","kind":"draw","cells":[]}',
        '{"t":"edit","kind":["wall"],"cells":[]}',
        '{"t":"edit","kind":null,"cells":[]}',
        '{"t":"edit","kind":"wall"}',
        '{"t":"edit","kind":"wall","cells":{}}',
        '{"t":"edit","kind":"wall","cells":"0,0"}',
        '{"t":"edit","kind":"wall","cells":[[0]]}',
        '{"t":"edit","kind":"wall","cells":[[0,0,0]]}',
        '{"t":"edit","kind":"wall","cells":[0,0]}',
        '{"t":"edit","kind":"wall","cells":[["0","0"]]}',
        '{"t":"edit","kind":"wall","cells":[[true,0]]}',
        '{"t":"edit","kind":"wall","cells":[[0,false]]}',
        '{"t":"edit","kind":"wall","cells":[[1.0,0]]}',
        '{"t":"edit","kind":"wall","cells":[[null,0]]}',
        '{"t":"edit","kind":"wall","cells":[[0,0]],"extra":1}',
    ],
)
def test_edit_shape_violations_are_rejected(raw: str) -> None:
    _assert_rejected(raw)


@pytest.mark.parametrize(
    "cell",
    [[16, 0], [0, 16], [-1, 0], [0, -1], [255, 255], [10**30, 0]],
)
def test_edit_cells_outside_grid_are_rejected(cell: list[int]) -> None:
    _assert_rejected(_msg(t="edit", kind="wall", cells=[[1, 1], cell]))


def test_edit_cells_are_checked_against_the_given_grid() -> None:
    raw = _msg(t="edit", kind="wall", cells=[[20, 20]])
    assert parse_client_message(raw, 32, 32) == EditMsg("wall", ((20, 20),))
    _assert_rejected(raw, width=20)


@pytest.mark.parametrize(
    "raw",
    [
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0,"ks":0,"x":1}',
        '{"t":"reset","seed":-1,"width":16,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":4294967296,"width":16,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":15,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":257,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":15,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16.0,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":true,"height":16,"agents":0,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":10001,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":-1,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":257,"mu":0,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0.91,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":-0.1,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":true,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":"0.5","ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":NaN,"ks":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0,"ks":10.5}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0,"ks":-0.5}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0,"ks":Infinity}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":0}',
        '{"t":"reset","seed":1,"width":16,"height":16,"agents":0,"mu":' + "1" * 400 + ',"ks":0}',
    ],
)
def test_reset_violations_are_rejected(raw: str) -> None:
    _assert_rejected(raw)


def test_reset_rejects_huge_integer_mu_without_overflow() -> None:
    raw = _msg(t="reset", seed=1, width=16, height=16, agents=0, mu=10**400, ks=0)
    _assert_rejected(raw)


def test_duplicate_field_names_are_rejected_in_nested_objects() -> None:
    _assert_rejected('{"t":"edit","kind":"wall","kind":"wall","cells":[]}')


def test_deeply_nested_json_is_rejected() -> None:
    _assert_rejected("[" * 30_000 + "]" * 30_000)


def test_non_finite_constants_are_rejected_in_any_position() -> None:
    _assert_rejected('{"t":"control","action":"play","x":NaN}')


# --- Property tests --------------------------------------------------------------------------

_JSON_SCALARS = st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20)
_JSON_VALUES = st.recursive(
    _JSON_SCALARS,
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=10), children, max_size=4)
    ),
    max_leaves=25,
)
_SCHEMA_FIELDS = ("kind", "cells", "action", "tps", "seed", "width", "height", "agents", "mu", "ks")
_SCHEMA_VALUES = (
    _JSON_VALUES
    | st.integers(-5, 300)
    | st.sampled_from(["wall", "erase", "exit", "spawn", "play", "pause", "step"])
    | st.lists(st.lists(st.integers(-2, 17), max_size=3), max_size=5)
)


@_PROPERTY
@given(raw=st.text(max_size=300))
def test_arbitrary_text_only_raises_protocol_error(raw: str) -> None:
    try:
        parse_client_message(raw, _WIDTH, _HEIGHT)
    except ProtocolError as error:
        assert error.code in ("bad_message", "too_large")


@_PROPERTY
@given(value=_JSON_VALUES)
def test_arbitrary_json_only_raises_protocol_error(value: Any) -> None:
    try:
        parse_client_message(json.dumps(value), _WIDTH, _HEIGHT)
    except ProtocolError as error:
        assert error.code in ("bad_message", "too_large")


@_PROPERTY
@given(
    message=st.fixed_dictionaries(
        {"t": st.sampled_from(["edit", "control", "speed", "reset"])},
        optional={name: _SCHEMA_VALUES for name in _SCHEMA_FIELDS},
    )
)
def test_schema_shaped_json_only_raises_protocol_error(message: dict[str, Any]) -> None:
    try:
        parse_client_message(json.dumps(message), _WIDTH, _HEIGHT)
    except ProtocolError as error:
        assert error.code in ("bad_message", "too_large")


@_PROPERTY
@given(tps=st.integers(1, 60))
def test_valid_speed_messages_round_trip(tps: int) -> None:
    assert _parse(_msg(t="speed", tps=tps)) == SpeedMsg(tps=tps)


@_PROPERTY
@given(
    kind=st.sampled_from(["wall", "erase", "exit", "spawn"]),
    cells=st.lists(st.tuples(st.integers(0, _WIDTH - 1), st.integers(0, _HEIGHT - 1)), max_size=50),
)
def test_valid_edits_round_trip(kind: EditKind, cells: list[tuple[int, int]]) -> None:
    raw = _msg(t="edit", kind=kind, cells=[list(cell) for cell in cells])
    assert _parse(raw) == EditMsg(kind=kind, cells=tuple(cells))
