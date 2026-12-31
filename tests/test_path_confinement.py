"""Regression tests for GHSA-r97c-9c23-7f69 (path confinement & image validation)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from open_godot_mcp import agnes_config as ac
from open_godot_mcp.context import ServerContext
from open_godot_mcp.tools import _helpers as helpers_mod
from open_godot_mcp.tools import agnes as agnes_mod
from open_godot_mcp.tools import export as export_mod
from open_godot_mcp.tools import nvidia as nvidia_mod


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    cfg_path = ac.default_config_path()
    cfg = {
        "agnes": ac.DEFAULTS["agnes"]
        | {"enabled": True, "api_keys": ["k"], "vision": True, "image_generate": True, "video_generate": True},
        "nvidia": ac.DEFAULTS["nvidia"] | {"enabled": True, "api_keys": ["k"], "vision": True, "image_generate": True},
    }
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def _make_fake_bridge(project_path: Path):
    return SimpleNamespace(info=SimpleNamespace(project_path=str(project_path)))


def test_check_path_fails_closed_without_allowed_or_project(tmp_path):
    ctx = ServerContext()
    secret = tmp_path / "secret.txt"
    secret.write_text("topsecret", encoding="utf-8")
    err = ctx.check_path(str(secret))
    assert err is not None
    assert err["ok"] is False
    assert err["error"]["code"] == "PERMISSION_DENIED"


def test_check_path_defaults_to_connected_project_root(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside.png"
    inside = project / "shot.png"
    ctx = ServerContext()
    with patch.object(ctx, "bridge", return_value=_make_fake_bridge(project)):
        assert ctx.check_path(str(inside)) is None
        err = ctx.check_path(str(outside))
        assert err is not None
        assert err["error"]["code"] == "PERMISSION_DENIED"


def test_check_path_blocks_traversal_and_symlink_escape(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n")
    ctx = ServerContext(allowed_paths=[str(allowed)])

    traversal = str(allowed / ".." / "secret.png")
    err = ctx.check_path(traversal)
    assert err is not None
    assert err["error"]["code"] == "PERMISSION_DENIED"

    link = allowed / "escape.png"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    err = ctx.check_path(str(link))
    assert err is not None
    assert err["error"]["code"] == "PERMISSION_DENIED"


def test_validate_image_file_checks_extension_magic_and_size(tmp_path, monkeypatch):
    ctx = ServerContext(allowed_paths=[str(tmp_path)])

    # Non-image extension rejected
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1", encoding="utf-8")
    path, mime, err = helpers_mod.validate_image_file(ctx, str(env_file))
    assert path is None and mime is None and err is not None
    assert err["error"]["code"] == "INVALID_ARGUMENT"

    # Spoofed extension with bad magic bytes rejected
    fake_png = tmp_path / "fake.png"
    fake_png.write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----")
    path, mime, err = helpers_mod.validate_image_file(ctx, str(fake_png))
    assert path is None and mime is None and err is not None
    assert err["error"]["code"] == "INVALID_ARGUMENT"

    # Valid PNG accepted
    valid_png = tmp_path / "ok.png"
    valid_png.write_bytes(b"\x89PNG\r\n\x1a\nDATA")
    path, mime, err = helpers_mod.validate_image_file(ctx, str(valid_png))
    assert err is None and path == valid_png.resolve() and mime == "image/png"

    # Valid JPEG accepted with image/jpeg mime
    valid_jpg = tmp_path / "ok.jpg"
    valid_jpg.write_bytes(b"\xff\xd8\xff\xe0DATA")
    path, mime, err = helpers_mod.validate_image_file(ctx, str(valid_jpg))
    assert err is None and path == valid_jpg.resolve() and mime == "image/jpeg"

    # Oversized file rejected
    monkeypatch.setattr(helpers_mod, "MAX_IMAGE_BYTES", 10)
    path, mime, err = helpers_mod.validate_image_file(ctx, str(valid_png))
    assert path is None and mime is None and err is not None
    assert err["error"]["code"] == "INVALID_ARGUMENT"


def test_agnes_tools_block_outside_files_before_upload(isolated_config, tmp_path):
    allowed = tmp_path / "proj"
    allowed.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n")
    ctx = ServerContext(allowed_paths=[str(allowed)])

    with patch.object(agnes_mod, "_upload_uguu") as mock_upload:
        r1 = asyncio.run(agnes_mod._agnes_vision("analyze", {"image": str(outside)}, ctx=ctx))
        r2 = asyncio.run(
            agnes_mod._agnes_image_generate("edit", {"prompt": "x", "image": str(outside)}, ctx=ctx)
        )
        r3 = asyncio.run(
            agnes_mod._agnes_video_generate("create", {"prompt": "x", "image": str(outside)}, ctx=ctx)
        )
        mock_upload.assert_not_called()

    for res in (r1, r2, r3):
        assert res["ok"] is False
        assert res["error"]["code"] == "PERMISSION_DENIED"


def test_nvidia_tools_block_outside_paths_and_readonly_writes(isolated_config, tmp_path):
    allowed = tmp_path / "proj"
    allowed.mkdir()
    outside_img = tmp_path / "outside.png"
    outside_img.write_bytes(b"\x89PNG\r\n\x1a\n")
    outside_dir = tmp_path / "nope_out" / "nested"
    outside_out = outside_dir / "gen.png"
    ctx = ServerContext(allowed_paths=[str(allowed)])

    with patch.object(nvidia_mod, "_call_with_retry") as mock_call:
        r_vis = asyncio.run(nvidia_mod._nvidia_vision("analyze", {"image": str(outside_img)}, ctx=ctx))
        r_gen = asyncio.run(
            nvidia_mod._nvidia_image_generate("generate", {"prompt": "cat", "output_path": str(outside_out)}, ctx=ctx)
        )
        mock_call.assert_not_called()

    assert r_vis["ok"] is False and r_vis["error"]["code"] == "PERMISSION_DENIED"
    assert r_gen["ok"] is False and r_gen["error"]["code"] == "PERMISSION_DENIED"
    assert not outside_dir.exists()

    ro_ctx = ServerContext(allowed_paths=[str(allowed)], read_only=True)
    with patch.object(nvidia_mod, "_call_with_retry") as mock_call:
        r_ro = asyncio.run(
            nvidia_mod._nvidia_image_generate(
                "generate", {"prompt": "cat", "output_path": str(allowed / "gen.png")}, ctx=ro_ctx
            )
        )
        mock_call.assert_not_called()
    assert r_ro["ok"] is False and r_ro["error"]["code"] == "PERMISSION_DENIED"


def test_export_blocks_outside_dest_without_creating_dirs(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside_dir = tmp_path / "escape" / "deep"
    outside_dest = outside_dir / "game.x86_64"

    class FakeMCP:
        def __init__(self):
            self.tools = {}

        def tool(self, name, description):
            def reg(fn):
                self.tools[name] = fn
                return fn

            return reg

    ctx = ServerContext(allowed_paths=[str(project)])
    mcp = FakeMCP()
    export_mod.register_export_tools(mcp, ctx)

    with (
        patch.object(ctx, "bridge", return_value=_make_fake_bridge(project)),
        patch.object(export_mod, "_find_godot_bin", return_value="/usr/bin/godot"),
    ):
        res = asyncio.run(
            mcp.tools["godot_export"]("export", {"preset": "Linux", "dest_path": str(outside_dest)})
        )

    assert res["ok"] is False
    assert res["error"]["code"] == "PERMISSION_DENIED"
    assert not outside_dir.exists()


def test_path_tools_wire_through_confinement_helpers():
    """Guardrail so check_path / resolve_allowed_path cannot become dead code again."""
    tools_dir = Path(__file__).resolve().parent.parent / "src" / "open_godot_mcp" / "tools"
    assert "validate_image_file(" in (tools_dir / "agnes.py").read_text(encoding="utf-8")
    nvidia_src = (tools_dir / "nvidia.py").read_text(encoding="utf-8")
    assert "validate_image_file(" in nvidia_src
    assert "resolve_allowed_path(" in nvidia_src
    assert "resolve_allowed_path(" in (tools_dir / "export.py").read_text(encoding="utf-8")
