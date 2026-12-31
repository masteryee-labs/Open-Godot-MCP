"""Shared helpers for tool modules.

Every tool is a FastMCP function taking ``action: str`` and ``params: dict``.
FastMCP does not support **kwargs, so action-specific parameters go inside
the ``params`` dict. We route to the bridge via ``ctx.call(tool, action, params)``.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from pathlib import Path

from fastmcp import FastMCP

from ..context import ServerContext
from ..utils.error_codes import fail

MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MiB

_IMAGE_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def _matches_image_magic(ext: str, header: bytes) -> bool:
    if ext == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if ext == ".bmp":
        return header.startswith(b"BM")
    return False


def resolve_allowed_path(
    ctx: ServerContext,
    raw: str,
    *,
    extra_roots: list[str] | None = None,
) -> tuple[Path | None, dict | None]:
    """Expand/resolve *raw* and enforce ``ctx.check_path`` confinement."""
    err = ctx.check_path(raw, extra_roots=extra_roots)
    if err:
        return None, err
    try:
        resolved = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as e:
        return None, fail("PERMISSION_DENIED", f"Invalid path {raw!r}: {e}")
    return resolved, None


def check_godot_path(ctx: ServerContext, raw: str) -> dict | None:
    """Enforce ``ctx.check_path`` for tools accepting ``res://`` or host paths.

    ``res://`` paths are checked for ``..`` segments and, when the bridge knows
    ``project_path``, resolved under it and verified against ``check_path``.
    """
    if not isinstance(raw, str) or not raw:
        return None
    if raw.startswith("res://"):
        rel = raw[len("res://") :]
        parts = Path(rel.replace("\\", "/")).parts
        if ".." in parts:
            return fail("PERMISSION_DENIED", f"Path traversal not allowed in {raw!r}")
        bridge = ctx.bridge()
        project_path = bridge.info.project_path if bridge and getattr(bridge, "info", None) else ""
        if project_path:
            return ctx.check_path(str(Path(project_path) / rel))
        return None
    return ctx.check_path(raw)


def validate_image_file(ctx: ServerContext, raw: str) -> tuple[Path | None, str | None, dict | None]:
    """Confine a local image input path and verify extension, size, and magic bytes.

    When ``ctx.allowed_paths`` is ``None``, also allows reading from the
    connected Godot bridge's ``user://mcp_screenshots`` directory so
    ``godot_screenshot`` -> vision workflows work out of the box.

    Returns ``(resolved_path, mime_type, None)`` on success or
    ``(None, None, fail_dict)`` on failure.
    """
    extra_roots: list[str] | None = None
    bridge = ctx.bridge()
    screenshot_dir = bridge.info.screenshot_dir if bridge and getattr(bridge, "info", None) else ""
    if screenshot_dir:
        extra_roots = [screenshot_dir]
    path, err = resolve_allowed_path(ctx, raw, extra_roots=extra_roots)
    if err or path is None:
        return None, None, err
    if not path.is_file():
        return None, None, fail("INVALID_ARGUMENT", f"Image file not found: {raw}")
    ext = path.suffix.lower()
    mime = _IMAGE_MIME_BY_EXT.get(ext)
    if mime is None:
        allowed = ", ".join(sorted(_IMAGE_MIME_BY_EXT))
        return None, None, fail("INVALID_ARGUMENT", f"Unsupported image extension {ext!r} (allowed: {allowed})")
    try:
        size = path.stat().st_size
        if size <= 0:
            return None, None, fail("INVALID_ARGUMENT", f"Image file is empty: {raw}")
        if size > MAX_IMAGE_BYTES:
            return None, None, fail(
                "INVALID_ARGUMENT",
                f"Image file too large ({size} bytes; max {MAX_IMAGE_BYTES} bytes)",
            )
        with path.open("rb") as f:
            header = f.read(16)
    except OSError as e:
        return None, None, fail("INVALID_ARGUMENT", f"Failed to read image file {raw!r}: {e}")
    if not _matches_image_magic(ext, header):
        return None, None, fail("INVALID_ARGUMENT", f"File content does not match image extension {ext!r}")
    return path, mime, None

# The published signature for every tool. Kept explicit because functools.wraps
# would otherwise copy an untyped lambda's signature over the wrapper's own.
_TOOL_ANNOTATIONS = {"action": str, "params": dict | None, "return": dict}


def coerce_params(params: object) -> dict:
    """Normalize the ``params`` argument into a plain dict.

    Clients may send the object itself or a JSON-encoded string, so accept both.
    """
    if params is None or params == "":
        return {}
    if isinstance(params, str):
        try:
            decoded = json.loads(params)
        except json.JSONDecodeError as e:
            raise ValueError(f"params must be an object or a JSON object string: {e}") from e
        if not isinstance(decoded, dict):
            raise ValueError(f"params must be an object, got {type(decoded).__name__}")
        return decoded
    if isinstance(params, dict):
        return dict(params)
    raise ValueError(f"params must be an object, got {type(params).__name__}")


def pop_instance_id(params: dict) -> tuple[dict, str | None]:
    """Strip the optional ``instance_id`` key from params (Index.md §跨領域可選參數)."""
    if not isinstance(params, dict):
        return params, None
    iid = params.pop("instance_id", None)
    return params, iid


def guard_write(ctx: ServerContext) -> dict | None:
    """Return a fail dict if writes are blocked, else None."""
    if ctx.read_only:
        return fail("PERMISSION_DENIED", "Server is in read-only mode")
    return None


async def route_tool(
    ctx: ServerContext,
    tool: str,
    action: str,
    params: dict | None,
    *,
    is_write: bool = False,
) -> dict:
    """Standard tool body: guard write -> strip instance_id -> call bridge."""
    if is_write:
        blocked = guard_write(ctx)
        if blocked:
            return blocked
    params = coerce_params(params)
    params, iid = pop_instance_id(params)
    return await ctx.call(tool, action, params, instance_id=iid)


def make_tool(
    mcp: FastMCP,
    ctx: ServerContext,
    name: str,
    description: str,
    *,
    is_write: bool = False,
) -> Callable:
    """Decorator: register an async tool ``(action, params) -> dict`` on *mcp*.

    Handles read-only guard, exception -> fail dict conversion.
    The wrapped fn receives (action, params) and should call route_tool() itself
    so it can add per-tool validation before routing.
    """

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def wrapper(action: str, params: dict | None = None) -> dict:
            if is_write:
                blocked = guard_write(ctx)
                if blocked:
                    return blocked
            try:
                result: dict = await fn(action, coerce_params(params))
                return result
            except TypeError as e:
                return fail("INVALID_ARGUMENT", str(e))
            except ValueError as e:
                return fail("INVALID_ARGUMENT", str(e))
            except Exception as e:  # noqa: BLE001
                return fail("INTERNAL_ERROR", f"{type(e).__name__}: {e}")

        # functools.wraps copies __wrapped__ and __annotations__ off *fn*, which for
        # make_simple_tool is an untyped lambda. inspect.signature() follows those, so
        # FastMCP would publish action/params with no type at all -- and clients faced
        # with an untyped param send it as a JSON string. Pin the real signature back.
        wrapper.__annotations__ = dict(_TOOL_ANNOTATIONS)
        del wrapper.__wrapped__

        mcp.tool(name=name, description=description)(wrapper)
        return wrapper

    return decorator


def make_simple_tool(
    mcp: FastMCP,
    ctx: ServerContext,
    name: str,
    description: str,
    *,
    is_write: bool = False,
) -> None:
    """Register a tool that just routes to the bridge with no local validation."""
    make_tool(mcp, ctx, name, description, is_write=is_write)(
        lambda action, params=None: route_tool(ctx, name, action, params, is_write=is_write)
    )
