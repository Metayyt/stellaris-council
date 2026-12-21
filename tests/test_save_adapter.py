import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from stellaris_council.localisation import Localisation
from stellaris_council.probe import DEFAULT_GAME_DIR
from stellaris_council.save_adapter import game_state_from_save
from stellaris_council.savefile import find_bundled_save, read_save

RUN_INTEGRATION = os.environ.get("STELLARIS_RUN_INTEGRATION") == "1"


SAMPLE_STATE = '''
version="Corona Borealis v4.6.2"
name="Test Empire"
date="2200.01.01"
tick=1234
player={
    {
        name="Tester"
        country=0
    }
}
buildings={
    0={
        type="building_capital"
        position=0
    }
    1={
        type="building_research_lab_1"
        position=1
    }
}
planets={
    planet={
        3={
            name={
                key="NAME_Earth"
            }
            planet_class="pc_continental"
            planet_size=18
            controller=0
            owner=0
            stability=80.5
            free_housing=4
            total_housing=40
            crime=5.5
            amenities=20
            free_amenities=3
            num_sapient_pops=10
            employable_pops=14
            automated_development=yes
            build_queue=6
            buildings={
                0
                1
            }
            district="district_city"
            district="district_city"
            district="district_mining"
            final_designation="col_capital"
        }
    }
}
country={
    0={
        name={
            key="EMPIRE_DESIGN_humans1"
        }
        government={
            type="gov_representative_democracy"
            authority="auth_democratic"
        }
        ethos={
            ethic="ethic_fanatic_egalitarian"
            ethic="ethic_xenophile"
        }
        personality="federation_builders"
        capital=3
        owned_planets={
            3
        }
        budget={
            current_month={
                balance={
                    country_base={
                        energy=20
                        minerals=10
                    }
                    planet_farmers={
                        food=5
                    }
                    planet_researchers={
                        physics_research=4.5
                    }
                }
            }
        }
        fleet_size=3
        used_naval_capacity=3
        empire_size=51
        military_power=100.5
        economy_power=1
        tech_power=255
        victory_rank=2
        victory_score=188.75
        relations_manager={
            relation={
                owner=0
                country=1
                contact=yes
                communications=yes
            }
        }
    }
    1={
        name={
            key="OTHER_EMPIRE"
        }
    }
}
'''


class AdapterTest(unittest.TestCase):
    def test_tutorial_shaped_save_maps_to_game_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sav"
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("meta", 'version="4.6.2"\nname="Test Empire"\n')
                archive.writestr("gamestate", SAMPLE_STATE)

            save = read_save(path)
            localisation = Localisation(
                {
                    "NAME_Earth": "Earth",
                    "EMPIRE_DESIGN_humans1": "United Nations of Earth",
                    "OTHER_EMPIRE": "Other Empire",
                }
            )
            state = game_state_from_save(save, localisation)

        self.assertEqual(state.game_version, "Corona Borealis v4.6.2")
        self.assertEqual(state.date, "2200.01.01")
        self.assertEqual(state.tick, 1234)
        self.assertEqual(state.player_id, "0")
        self.assertEqual(len(state.empires), 2)

        player = state.empires["0"]
        self.assertEqual(player.name, "United Nations of Earth")
        self.assertEqual(player.capital_planet_id, "3")
        self.assertEqual(player.ethics, ["ethic_fanatic_egalitarian", "ethic_xenophile"])
        self.assertEqual(player.government, "gov_representative_democracy")
        self.assertEqual(player.authority, "auth_democratic")
        self.assertEqual(player.personality, "federation_builders")
        self.assertAlmostEqual(player.resources["energy"], 20.0)
        self.assertAlmostEqual(player.resources["food"], 5.0)
        self.assertAlmostEqual(player.metrics["military_power"], 100.5)
        self.assertEqual(len(player.relations), 1)
        self.assertTrue(player.relations[0]["communications"])

        planet = player.planets["3"]
        self.assertEqual(planet.name, "Earth")
        self.assertEqual(planet.designation, "capital")
        self.assertEqual(
            planet.buildings,
            ["building_capital", "building_research_lab_1"],
        )
        self.assertEqual(planet.districts, {"district_city": 2, "district_mining": 1})
        self.assertEqual(planet.open_jobs, 4)
        self.assertEqual(planet.num_pops, 10)
        self.assertEqual(planet.planet_class, "pc_continental")
        self.assertTrue(planet.automated_development)


class LocalisationTest(unittest.TestCase):
    def test_loads_simple_game_localisation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            english = root / "localisation" / "english"
            english.mkdir(parents=True)
            (english / "test_l_english.yml").write_text(
                'l_english:\n NAME_Earth:0 "Earth"\n EMPIRE_DESIGN_humans1: "United Nations of Earth"\n',
                encoding="utf-8",
            )
            localisation = Localisation.from_game_dir(root, "english")

        self.assertEqual(localisation.resolve("NAME_Earth"), "Earth")
        self.assertEqual(localisation.resolve("EMPIRE_DESIGN_humans1"), "United Nations of Earth")
        self.assertEqual(localisation.resolve("missing", "fallback"), "fallback")


@unittest.skipUnless(RUN_INTEGRATION and DEFAULT_GAME_DIR.exists(), "set STELLARIS_RUN_INTEGRATION=1")
class InstalledSaveTest(unittest.TestCase):
    @unittest.skipUnless(find_bundled_save(DEFAULT_GAME_DIR) is not None, "bundled save not found")
    def test_bundled_tutorial_save_maps_player_earth(self) -> None:
        save = read_save(find_bundled_save(DEFAULT_GAME_DIR))
        localisation = Localisation.from_game_dir(DEFAULT_GAME_DIR, "english")
        state = game_state_from_save(save, localisation)

        player = state.empires[state.player_id]
        self.assertEqual(player.name, "United Nations of Earth")
        self.assertIn("Earth", [planet.name for planet in player.planets.values()])
        earth = next(planet for planet in player.planets.values() if planet.name == "Earth")
        self.assertEqual(earth.designation, "capital")
        self.assertIn("building_capital", earth.buildings)
        self.assertGreater(earth.stability, 0)
        self.assertGreater(player.resources.get("energy", 0), 0)


if __name__ == "__main__":
    unittest.main()
