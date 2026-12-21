import unittest

from stellaris_council.governor import PlanetGovernor
from stellaris_council.models import Planet, PlanetDirective


class PlanetGovernorTest(unittest.TestCase):
    def test_research_directive_creates_designation_building_and_district(self) -> None:
        planet = Planet(
            id="p1",
            name="Test Prime",
            owner_id="e1",
            stability=60.0,
            free_housing=2,
        )
        directive = PlanetDirective(
            empire_id="e1",
            planet_id="p1",
            designation="research_world",
            rationale="test",
        )

        actions = PlanetGovernor().decide(0, planet, directive)
        kinds = [action.kind for action in actions]

        self.assertIn("set_designation", kinds)
        self.assertIn("queue_building", kinds)
        self.assertIn("queue_district", kinds)
        self.assertIn(
            "research_lab",
            [action.payload.get("building") for action in actions],
        )

    def test_low_stability_schedules_amenities_first_without_duplicate(self) -> None:
        planet = Planet(
            id="p1",
            name="Unstable Prime",
            owner_id="e1",
            stability=30.0,
            free_housing=2,
        )
        directive = PlanetDirective(
            empire_id="e1",
            planet_id="p1",
            designation="research_world",
            rationale="test",
        )

        actions = PlanetGovernor().decide(0, planet, directive)
        amenity_actions = [action for action in actions if action.kind == "build_amenity"]
        holo_queue = [
            action
            for action in actions
            if action.kind == "queue_building"
            and action.payload.get("building") == "holo_theatre"
        ]

        self.assertEqual(len(amenity_actions), 1)
        self.assertEqual(len(holo_queue), 0)

    def test_directive_cannot_target_another_empires_planet(self) -> None:
        planet = Planet(id="p1", name="Test Prime", owner_id="e1")
        directive = PlanetDirective(empire_id="e2", planet_id="p1", designation="mining_world")

        with self.assertRaises(ValueError):
            PlanetGovernor().decide(0, planet, directive)


if __name__ == "__main__":
    unittest.main()
