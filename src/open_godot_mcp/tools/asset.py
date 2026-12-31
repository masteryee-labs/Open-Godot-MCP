"""Asset tools — godot_asset (mixed, asset generation & management).

Docs: 02-Tools/Utility.md §godot_asset
  generate_2d, list, info, import
"""
from __future__ import annotations

from fastmcp import FastMCP

from ..context import ServerContext
from ._helpers import check_godot_path, make_tool, route_tool


def register_asset_tools(mcp: FastMCP, ctx: ServerContext) -> None:
    @make_tool(
        mcp,
        ctx,
        "godot_asset",
        "Asset generation & management. Actions: generate_2d(svg,filename,save_path,width?,height?),list,info,import.",
    )
    async def godot_asset(action: str, params: dict | None = None) -> dict:
        params = params or {}
        if action == "import":
            for key in ("source_path", "dest_path"):
                if params.get(key):
                    err = check_godot_path(ctx, params[key])
                    if err is not None:
                        return err
        elif action == "generate_2d":
            if params.get("save_path"):
                err = check_godot_path(ctx, params["save_path"])
                if err is not None:
                    return err
            filename = params.get("filename", "")
            if isinstance(filename, str) and ("/" in filename or "\\" in filename or ".." in filename):
                err = check_godot_path(ctx, f"res://{filename}")
                if err is not None:
                    return err
        return await route_tool(ctx, "godot_asset", action, params)
