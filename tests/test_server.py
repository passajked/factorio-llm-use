import json
import unittest

from mcp.server.mcpserver.exceptions import ToolError

from factorio_llm_use.bridge import BridgeError
from factorio_llm_use.server import create_server


class BoundaryBridge:
    def call(self, operation, params=None):
        if operation == "craft":
            raise BridgeError("Missing crafting ingredients")
        # A boundary double checks the transport contract. Real action outcomes
        # are covered by the executable engine suite, not by this double.
        return {"ok": True, "result": {"operation": operation, "params": params}}


AREA = {"left_top": {"x": 0, "y": 0}, "right_bottom": {"x": 9, "y": 9}}


class ScriptedBridge:
    """Answers each operation from a list; the last answer repeats."""

    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def call(self, operation, params=None):
        self.calls.append((operation, params))
        answers = self.answers[operation]
        return {"ok": True, "result": answers.pop(0) if len(answers) > 1 else answers[0]}


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_schema_requires_explicit_ghost_mode(self):
        tools = await create_server(BoundaryBridge()).list_tools()
        tool = next(t for t in tools if t.name == "apply_plan")
        self.assertIn("mode", tool.input_schema["required"])
        self.assertEqual(tool.input_schema["properties"]["mode"]["const"], "ghosts")

    async def test_native_placement_parameters_cross_the_transport_boundary(self):
        result = await create_server(BoundaryBridge()).call_tool(
            "place_entity",
            {
                "item": "some-installed-mod-entity",
                "position": {"x": 2.5, "y": 8.5},
                "quality": "legendary",
            },
        )
        response = json.loads(result.content[0].text)
        self.assertEqual(response["result"]["params"]["item"], "some-installed-mod-entity")
        self.assertEqual(response["result"]["params"]["quality"], "legendary")
        self.assertNotIn("invoke", response["result"]["params"])

    async def test_game_error_remains_actionable_in_mcp(self):
        with self.assertRaisesRegex(ToolError, "Missing crafting ingredients"):
            await create_server(BoundaryBridge()).call_tool("craft", {"recipe": "iron-gear-wheel"})

    async def call(self, bridge, tool, **arguments):
        result = await create_server(bridge).call_tool(tool, arguments)
        return json.loads(result.content[0].text)["result"]

    async def test_move_waits_in_the_same_call_only_when_asked(self):
        bridge = ScriptedBridge(
            move_to=[{"action_id": "a1", "status": "running"}],
            action_status=[{"status": "running"}, {"status": "succeeded"}],
        )
        result = await self.call(bridge, "move_to", x=1, y=2, wait_seconds=5)
        self.assertEqual((result["reason"], result["status"]["status"]), ("done", "succeeded"))
        self.assertNotIn("wait_seconds", bridge.calls[0][1])
        self.assertNotIn("act", bridge.calls[0][1])
        self.assertEqual(bridge.calls[1], ("action_status", {"action_id": "a1"}))
        bridge = ScriptedBridge(move_to=[{"action_id": "a1"}])
        await self.call(bridge, "move_to", x=1, y=2)
        self.assertEqual(len(bridge.calls), 1)

    async def test_construction_wait_finishes(self):
        bridge = ScriptedBridge(construction_status=[{"remaining": 0}])
        result = await self.call(bridge, "wait_for", condition="construction", area=AREA)
        self.assertEqual(result["reason"], "done")
        self.assertTrue(bridge.calls[0][1]["brief"])

    async def test_stalled_construction_returns_early_with_the_reason(self):
        bridge = ScriptedBridge(
            construction_status=[{"remaining": 4}, {"remaining": 4, "missing_items": ["belt"]}]
        )
        result = await self.call(
            bridge, "wait_for", condition="construction", area=AREA, stall_seconds=0
        )
        self.assertEqual(result["reason"], "stalled")
        self.assertEqual(result["status"]["missing_items"], ["belt"])
        self.assertNotIn("brief", bridge.calls[-1][1])

    async def test_requested_items_arrive_or_run_short_and_the_request_ends(self):
        def state(have, stock, coming=0):
            row = {"name": "pipe", "wanted": 9, "have": have, "in_network": stock, "coming": coming}
            return {"items": [row], "free_slots": 5, "in_range": True}

        for last, reason in ((state(9, 1), "done"), (state(4, 0), "short")):
            bridge = ScriptedBridge(
                request_items=[{}],
                request_status=[state(0, 9), state(0, 0, 4), last],
                cancel_requests=[state(0, 0)],
            )
            wanted = [{"name": "pipe", "count": 9}]
            result = await self.call(bridge, "request_items", items=wanted)
            self.assertEqual(result["reason"], reason)
            self.assertEqual(bool(result["missing"]), reason == "short")
            self.assertEqual(bridge.calls[-1][0], "cancel_requests")

    async def test_item_wait_times_out(self):
        bridge = ScriptedBridge(item_count=[{"count": 3}])
        result = await self.call(
            bridge,
            "wait_for",
            condition="items",
            item="iron-plate",
            count=5,
            unit_number=1,
            timeout_seconds=0,
        )
        self.assertEqual((result["reason"], result["status"]["count"]), ("timeout", 3))

    async def test_batch_repeats_a_step_and_keeps_tool_defaults(self):
        bridge = ScriptedBridge(batch=[{"succeeded": 3}])
        await self.call(
            bridge,
            "batch",
            steps=[
                {
                    "tool": "configure_entity",
                    "args": {"slot_limit": 2},
                    "each": [{"unit_number": 11}, {"unit_number": 12, "slot_limit": 4}],
                },
                {
                    "tool": "transfer_items",
                    "args": {
                        "item": "coal",
                        "count": 5,
                        "unit_number": 3,
                        "direction": "to_entity",
                    },
                },
            ],
        )
        self.assertEqual(len(bridge.calls), 1)
        steps = bridge.calls[0][1]["steps"]
        self.assertEqual([s["params"].get("slot_limit") for s in steps], [2, 4, None])
        self.assertEqual(steps[1]["params"]["unit_number"], 12)
        self.assertEqual(steps[2]["params"]["quality"], "normal")

    async def test_batch_with_any_bad_step_runs_nothing(self):
        good = {"tool": "configure_entity", "args": {"unit_number": 1, "slot_limit": 2}}
        for bad, message in [
            ({"tool": "configure_entity", "args": {"slot_limt": 2}}, "step 2: slot_limt"),
            ({"tool": "place_entity", "args": {"item": "pipe"}}, "step 2: position"),
            ({"tool": "execute_lua", "args": {"code": "x"}}, "tool must be one of"),
            ({"tool": "batch", "args": {"steps": []}}, "tool must be one of"),
            ({"tool": "configure_entity", "arg": {}}, "unknown key"),
            ({"tool": "configure_entity", "each": []}, "at least one entry"),
            ({"tool": "configure_entity", "each": [5]}, "must be objects"),
            ({"tool": "configure_entity", "each": [{"unit_number": 1}] * 200}, "1 to 200"),
        ]:
            bridge = ScriptedBridge(batch=[{}])
            with self.assertRaisesRegex(ToolError, message):
                await self.call(bridge, "batch", steps=[good, bad])
            self.assertEqual(bridge.calls, [])

    async def test_space_waits(self):
        bridge = ScriptedBridge(silo_status=[{"ready": True, "status": "rocket_ready", "parts": 0}])
        result = await self.call(bridge, "wait_for", condition="rocket_ready", unit_number=4)
        self.assertEqual(result["reason"], "done")
        ship = {"at": "nauvis", "state": "waiting_at_station"}
        bridge = ScriptedBridge(space_status=[{"platforms": [ship]}])
        wait = {"condition": "platform_at", "platform": "Ship", "timeout_seconds": 0}
        result = await self.call(bridge, "wait_for", location="vulcanus", **wait)
        self.assertEqual((result["reason"], result["status"]["at"]), ("timeout", "nauvis"))
        result = await self.call(bridge, "wait_for", location="nauvis", **wait)
        self.assertEqual(result["reason"], "done")
        inside = {"agent": {"alive": True, "inside": "cargo_pod", "surface": "nauvis"}}
        bridge = ScriptedBridge(space_status=[inside])
        result = await self.call(bridge, "wait_for", condition="agent_arrived", timeout_seconds=0)
        self.assertEqual(result["reason"], "timeout")
        with self.assertRaises(ToolError):
            await self.call(bridge, "wait_for", condition="platform_at", platform="Ship")

    async def test_incomplete_waits_are_rejected(self):
        for condition in ("construction", "items"):
            with self.assertRaises(ToolError):
                await self.call(ScriptedBridge(), "wait_for", condition=condition)


if __name__ == "__main__":
    unittest.main()
