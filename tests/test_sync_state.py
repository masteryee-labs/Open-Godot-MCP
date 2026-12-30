"""Tests for sync_state floating-point tolerance comparison (Issue #2)."""

from __future__ import annotations

import asyncio
import math
from unittest.mock import AsyncMock, MagicMock

from open_godot_mcp.game_instance_manager import (
    DEFAULT_SYNC_TOLERANCE,
    GameInstance,
    GameInstanceManager,
    values_equal,
)
from open_godot_mcp.utils.error_codes import ok


def _make_inst(iid: str, nodes: dict) -> GameInstance:
    bridge = MagicMock()
    bridge.connected = True
    bridge.call_tool = AsyncMock(return_value=ok(nodes=nodes))
    return GameInstance(
        instance_id=iid,
        role="host" if iid == "game_1" else "client",
        game_port=7070,
        project_path="/fake",
        scene="res://Main.tscn",
        args={},
        bridge=bridge,
    )


def test_values_equal_float_drift_within_tolerance():
    assert values_equal(10.0000001, 10.0000002)
    assert values_equal(10.0, 10.0 + 1e-5, tolerance=1e-4)
    assert not values_equal(10.0, 10.01, tolerance=1e-4)


def test_values_equal_int_and_float():
    assert values_equal(10, 10.0)
    assert values_equal(10, 10.00001, tolerance=1e-4)
    assert not values_equal(10, 10.1, tolerance=1e-4)


def test_values_equal_bool_not_equal_to_number():
    assert values_equal(True, True)
    assert not values_equal(True, 1)
    assert not values_equal(True, 1.0)
    assert not values_equal(False, 0)
    assert not values_equal(False, 0.0)


def test_values_equal_nan_and_inf():
    inf = math.inf
    nan = math.nan
    assert values_equal(inf, inf)
    assert values_equal(-inf, -inf)
    assert not values_equal(inf, -inf)
    assert not values_equal(nan, nan)
    assert not values_equal(nan, 0.0)


def test_values_equal_nested_dict_and_list():
    a = {"position": {"x": 10.0000001, "y": 20.0}, "items": [1.0, 2.00001], "name": "Player"}
    b = {"position": {"x": 10.0000002, "y": 20.0}, "items": [1, 2.00002], "name": "Player"}
    assert values_equal(a, b, tolerance=1e-4)

    c = {"position": {"x": 10.5, "y": 20.0}, "items": [1.0, 2.00001], "name": "Player"}
    assert not values_equal(a, c, tolerance=1e-4)

    # Extra key must fail
    d = {**b, "extra": 1}
    assert not values_equal(a, d, tolerance=1e-4)

    # Length mismatch must fail
    assert not values_equal([1.0, 2.0], [1.0])


def test_values_equal_string_vector_not_tolerated():
    # Confirms why _digest must run encode_variant() on _mcp_state() outputs.
    assert not values_equal("(10.0000001, 20)", "(10.0000002, 20)")


def test_sync_state_controlled_float_drift():
    mgr = GameInstanceManager()
    mgr._instances["game_1"] = _make_inst(
        "game_1", {"/root/Player": {"position": {"x": 10.0, "y": 20.0}, "hp": 100}}
    )
    mgr._instances["game_2"] = _make_inst(
        "game_2", {"/root/Player": {"position": {"x": 10.00001, "y": 20.0}, "hp": 100}}
    )

    res = asyncio.run(mgr.sync_state())
    assert res["ok"] is True
    assert res["all_in_sync"] is True
    assert res["tolerance"] == DEFAULT_SYNC_TOLERANCE

    strict = asyncio.run(mgr.sync_state(tolerance=1e-6))
    assert strict["ok"] is True
    assert strict["all_in_sync"] is False


def test_sync_state_rejects_invalid_tolerance():
    mgr = GameInstanceManager()
    mgr._instances["game_1"] = _make_inst("game_1", {})
    mgr._instances["game_2"] = _make_inst("game_2", {})

    for bad in (-1.0, math.nan, math.inf, True, "0.1"):
        res = asyncio.run(mgr.sync_state(tolerance=bad))  # type: ignore[arg-type]
        assert res["ok"] is False
        assert res["error"]["code"] == "INVALID_ARGUMENT"
