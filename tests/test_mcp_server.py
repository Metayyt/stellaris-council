import json
import unittest

from stellaris_council.demo import build_demo_state
from stellaris_council.mcp_server import McpServer


class FakeStore:
    def __init__(self, state):
        self._state = state
        self.refresh_count = 0

    def state(self):
        return self._state

    def refresh(self):
        self.refresh_count += 1
        return self._state


class McpServerTest(unittest.TestCase):
    def setUp(self) -> None:
        state = build_demo_state()
        state.player_id = "technocracy"
        self.store = FakeStore(state)
        self.server = McpServer(self.store)

    def test_initialize_negotiates_version(self) -> None:
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )

        self.assertEqual(response["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", response["result"]["capabilities"])
        self.assertEqual(response["result"]["serverInfo"]["name"], "stellaris-council")

    def test_tools_list_exposes_read_only_tools(self) -> None:
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        names = {tool["name"] for tool in response["result"]["tools"]}

        self.assertIn("get_state", names)
        self.assertIn("get_player", names)
        self.assertIn("get_planet", names)
        self.assertIn("reload_state", names)
        self.assertNotIn("execute_action", names)

    def test_get_player_tool_returns_demo_empire(self) -> None:
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_player", "arguments": {"include_planets": True}},
            }
        )
        result = response["result"]
        self.assertFalse(result["isError"])
        data = json.loads(result["content"][0]["text"])
        self.assertEqual(data["id"], "technocracy")
        self.assertEqual(data["planets"][0]["name"], "Solaris Prime")

    def test_get_empire_accepts_an_id(self) -> None:
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "get_empire",
                    "arguments": {"empire_id": "mercantile", "include_planets": False},
                },
            }
        )
        data = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(data["id"], "mercantile")
        self.assertNotIn("planets", data)

    def test_unknown_entity_is_a_tool_error_not_a_protocol_error(self) -> None:
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_empire", "arguments": {"empire_id": "missing"}},
            }
        )
        self.assertTrue(response["result"]["isError"])
        self.assertIn("unknown empire", response["result"]["content"][0]["text"])

    def test_reload_state_calls_store_refresh(self) -> None:
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "reload_state", "arguments": {}},
            }
        )
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(self.store.refresh_count, 1)

    def test_notification_has_no_response(self) -> None:
        response = self.server.handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        )
        self.assertIsNone(response)


if __name__ == "__main__":
    unittest.main()
