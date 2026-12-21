import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from stellaris_council.probe import DEFAULT_GAME_DIR, probe_install, probe_save
from stellaris_council.savefile import find_bundled_save, parse_clausewitz, read_save


SAMPLE = '''
version="Corona Borealis v4.6.2"
name="Test Empire"
date="2200.01.01"
player={
    {
        name="Tester"
        country=0
    }
}
required_dlcs={
    "Overlord"
}
nested={
    key=1
    block={
        foo=bar
    }
}
nebula={
    a=1
}
nebula={
    a=2
}
list={
    "one"
    "two"
}
'''

BUNDLED_SAVE = find_bundled_save(DEFAULT_GAME_DIR)
RUN_INTEGRATION = os.environ.get("STELLARIS_RUN_INTEGRATION") == "1"


class ParserTest(unittest.TestCase):
    def test_reads_top_level_scalars_and_blocks(self) -> None:
        root = parse_clausewitz(SAMPLE)

        self.assertEqual(root.get("version"), "Corona Borealis v4.6.2")
        self.assertEqual(root.get("name"), "Test Empire")
        self.assertEqual(root.get("date"), "2200.01.01")

        player = root.get_block("player")
        self.assertIsNotNone(player)
        anonymous = player.anonymous_blocks()
        self.assertEqual(len(anonymous), 1)
        self.assertEqual(anonymous[0].get("name"), "Tester")
        self.assertEqual(anonymous[0].get("country"), "0")

        self.assertEqual(root.get_block("required_dlcs").entries, [(None, "Overlord")])
        self.assertEqual(len(root.get_all("nebula")), 2)
        self.assertEqual(root.get_block("nested").get_block("block").get("foo"), "bar")

    def test_reads_a_zip_save_and_returns_info(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sav"
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("meta", 'version="4.6.2"\nname="Meta Name"\n')
                archive.writestr("gamestate", SAMPLE)

            save = read_save(path)
            info = save.info()

            self.assertEqual(info["version"], "Corona Borealis v4.6.2")
            self.assertEqual(info["name"], "Test Empire")
            self.assertEqual(info["date"], "2200.01.01")
            self.assertEqual(info["player_name"], "Tester")
            self.assertEqual(info["player_country"], "0")


@unittest.skipUnless(RUN_INTEGRATION and DEFAULT_GAME_DIR.exists(), "set STELLARIS_RUN_INTEGRATION=1")
class InstalledGameTest(unittest.TestCase):
    def test_probe_install_reports_the_installed_build(self) -> None:
        info = probe_install()

        self.assertTrue(info["found"])
        self.assertEqual(info["raw_version"], "v4.6.2")
        self.assertIn("arm64", info["binary"]["architectures"])
        self.assertIn("arm64", info["binary"]["uuids"])

    @unittest.skipUnless(BUNDLED_SAVE is not None, "bundled tutorial save not found")
    def test_probe_save_reads_bundled_tutorial_save(self) -> None:
        info = probe_save(BUNDLED_SAVE)

        self.assertEqual(info["date"], "2200.01.01")
        self.assertIn("Libra", str(info["version"]))
        self.assertEqual(info["player_name"], "unknown")


if __name__ == "__main__":
    unittest.main()
