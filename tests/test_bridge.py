import unittest

from stellaris_council.bridge import MockBridge
from stellaris_council.demo import build_demo_state
from stellaris_council.models import Action


class MockBridgeTest(unittest.TestCase):
    def test_rejects_action_on_unowned_planet(self) -> None:
        bridge = MockBridge(build_demo_state())
        action = Action(
            turn=0,
            empire_id="technocracy",
            kind="set_designation",
            planet_id="veyra_landing",
            payload={"designation": "research_world"},
        )

        result = bridge.execute(action)

        self.assertFalse(result.ok)
        self.assertIn("not owned", result.detail)
        self.assertEqual(
            bridge.observe().planet("veyra_landing").designation,
            "unassigned",
        )


if __name__ == "__main__":
    unittest.main()
