"""Smoke tests for the ``/ws`` session and ``/healthz`` routes, through Starlette's TestClient."""

from __future__ import annotations

import json
import struct

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from flowfield.config import Settings
from flowfield.protocol import FRAME_HEADER_SIZE
from flowfield.server import create_app

ORIGIN = "http://127.0.0.1:5173"
_FRAME_HEAD = struct.Struct("<2sBBIIII")


def _decode_frame(data: bytes) -> tuple[int, int, int]:
    """Return ``(flags, tick, count)`` of a binary frame, checking its total length."""
    magic, version, flags, tick, _exited, _removed, count = _FRAME_HEAD.unpack_from(data)
    assert magic == b"FF"
    assert version == 1
    assert len(data) == FRAME_HEADER_SIZE + 4 * count
    return flags, tick, count


def test_healthz_reports_no_sessions() -> None:
    with TestClient(create_app(Settings())) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "sessions": 0}


def test_session_steps_and_streams_frame_with_tick_one() -> None:
    with (
        TestClient(create_app(Settings())) as client,
        client.websocket_connect("/ws", headers={"origin": ORIGIN}) as ws,
    ):
        welcome = json.loads(ws.receive_text())
        assert welcome["t"] == "welcome"
        assert welcome["v"] == 1
        assert welcome["width"] == 64
        assert json.loads(ws.receive_text())["t"] == "grid"

        ws.send_text(json.dumps({"t": "control", "action": "step"}))
        # Frames are latest-wins, so the frame of tick 0 sent at connect may be superseded.
        for _ in range(3):
            flags, tick, count = _decode_frame(ws.receive_bytes())
            if tick == 1:
                break
        assert tick == 1
        assert flags == 0
        assert count == 0


@pytest.mark.parametrize("origin", [None, "https://example.invalid"])
def test_untrusted_origin_is_refused_before_accept(origin: str | None) -> None:
    headers = {} if origin is None else {"origin": origin}
    with (
        TestClient(create_app(Settings())) as client,
        pytest.raises(WebSocketDisconnect) as info,
        client.websocket_connect("/ws", headers=headers),
    ):
        pass
    assert info.value.code == 1008


def test_settings_from_env_parses_port_and_origins() -> None:
    settings = Settings.from_env(
        {
            "FLOWFIELD_HOST": "127.0.0.2",
            "FLOWFIELD_PORT": "9000",
            "FLOWFIELD_ALLOWED_ORIGINS": " http://a.test , ,http://b.test ",
        }
    )
    assert settings.host == "127.0.0.2"
    assert settings.port == 9000
    assert settings.allowed_origins == ("http://a.test", "http://b.test")


def test_settings_from_env_rejects_bad_port() -> None:
    with pytest.raises(ValueError, match="FLOWFIELD_PORT"):
        Settings.from_env({"FLOWFIELD_PORT": "http"})
    with pytest.raises(ValueError, match="port"):
        Settings.from_env({"FLOWFIELD_PORT": "70000"})
