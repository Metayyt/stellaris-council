import unittest

from stellaris_council.demo import build_demo_council


class CouncilTest(unittest.TestCase):
    def test_demo_campaign_emits_messages_and_actions(self) -> None:
        council = build_demo_council()
        history = council.run(2)

        self.assertEqual(len(history), 2)
        self.assertTrue(history[0]["messages"])
        self.assertTrue(history[0]["directives"])
        self.assertTrue(history[0]["actions"])
        self.assertTrue(all(result["ok"] for result in history[0]["results"]))
        self.assertTrue(history[1]["messages"], "agents should reply to their inbox")

    def test_planets_are_designated_after_one_turn(self) -> None:
        council = build_demo_council()
        council.run(1)
        state = council.current_state()

        for empire in state.empires.values():
            for planet in empire.planets.values():
                self.assertNotEqual(planet.designation, "unassigned")

    def test_bridge_returns_an_isolated_snapshot(self) -> None:
        council = build_demo_council()
        snapshot = council.current_state()
        planet = snapshot.planet("solaris_prime")
        planet.name = "Mutated"

        fresh = council.current_state()
        self.assertEqual(fresh.planet("solaris_prime").name, "Solaris Prime")


if __name__ == "__main__":
    unittest.main()
