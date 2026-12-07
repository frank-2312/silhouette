from __future__ import annotations

import struct
import sys
import types
import zlib

import pytest

from silhouette.config.schema import Config, HealthConfig
from silhouette.health import login as login_mod
from silhouette.health.login import (
    HealthLoginError,
    build_qr,
    login_with_qr,
    render_terminal,
    to_png_bytes,
)


def test_qr_png_is_a_real_png():
    qr = build_qr("https://example.com/login?token=abc")
    png = to_png_bytes(qr, scale=4)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    width, height = struct.unpack(">II", png[16:24])
    modules = len(qr.get_matrix())
    assert width == height == modules * 4

    # IDAT 解压后应等于 (1 字节 filter + 行像素) × 行数
    idat_start = png.find(b"IDAT")
    idat_len = struct.unpack(">I", png[idat_start - 4 : idat_start])[0]
    raw = zlib.decompress(png[idat_start + 4 : idat_start + 4 + idat_len])
    assert len(raw) == height * (1 + width)
    assert raw[0] == 0


def test_terminal_render_uses_half_blocks():
    qr = build_qr("https://example.com/x")
    text = render_terminal(qr)
    lines = text.splitlines()
    assert len(lines) == (len(qr.get_matrix()) + 1) // 2
    assert any(char in text for char in "█▀▄")


async def test_login_without_sdk_raises_clear_error(monkeypatch):
    monkeypatch.setattr(login_mod, "ensure_mi_fitness", lambda config=None: None)
    config = Config(health=HealthConfig(enabled=True, token_file="unused.json"))
    with pytest.raises(HealthLoginError) as exc:
        await login_with_qr(config)
    assert "mi_fitness" in str(exc.value)


async def test_login_saves_token_to_configured_path(tmp_path, monkeypatch):
    token_path = tmp_path / "nested" / "token.json"
    config = Config(health=HealthConfig(enabled=True, token_file=str(token_path)))

    saved: dict[str, str] = {}

    class FakeAuth:
        def __init__(self):
            self.token = types.SimpleNamespace(user_id="42")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def login_qr(self, qr_callback=None, max_wait=300.0):
            assert qr_callback is not None
            await qr_callback("https://img.example/qr.png", "https://login.example/x")

        def save_token(self, path):
            saved["path"] = str(path)

    auth_module = types.ModuleType("mi_fitness.auth")
    auth_module.XiaomiAuth = FakeAuth
    exceptions = types.ModuleType("mi_fitness.exceptions")

    class AuthError(Exception):
        pass

    exceptions.AuthError = AuthError

    monkeypatch.setitem(sys.modules, "mi_fitness", types.ModuleType("mi_fitness"))
    monkeypatch.setitem(sys.modules, "mi_fitness.auth", auth_module)
    monkeypatch.setitem(sys.modules, "mi_fitness.exceptions", exceptions)
    monkeypatch.setattr(login_mod, "ensure_mi_fitness", lambda config=None: object())

    seen: list[tuple[str, str]] = []

    async def on_qr(image_url: str, login_url: str) -> None:
        seen.append((image_url, login_url))

    user_id = await login_with_qr(config, on_qr=on_qr)

    assert user_id == "42"
    assert saved["path"] == str(token_path)
    assert seen == [("https://img.example/qr.png", "https://login.example/x")]
