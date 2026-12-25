import http.server
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from stellaris_council.advisor import EmpireStrategist
from stellaris_council.bridge import MockBridge
from stellaris_council.demo import build_demo_state
from stellaris_council.economy_guard import EconomyAndTradeGuard
from stellaris_council.fog_of_war import apply_fog_of_war, has_fog_telemetry
from stellaris_council.knowledge import LocalGameKnowledge
from stellaris_council.llm_client import (
    LLMClient,
    LLMConfig,
    PROVIDER_PRESETS,
    _sanitize_schema_for_gemini,
)
from stellaris_council.localisation import Localisation
from stellaris_council.mcp_server import McpServer, StateStore
from stellaris_council.models import Action, Empire, GameState, Persona, Planet, StarSystem, TradeDeal
from stellaris_council.native_bridge import NativeMacBridge
from stellaris_council.pdx_launcher import prepare_pdx_launcher_profile
from stellaris_council.process_inspector import inspect_live_processes
from stellaris_council.projection import project_schedule_and_agenda
from stellaris_council.save_adapter import game_state_from_save
from stellaris_council.savefile import (
    ClausewitzBlock,
    SaveFile,
    _parse_sections_native,
    parse_clausewitz,
    read_save_fast,
    slice_top_level_sections,
)
from stellaris_council.web_ui import ConsoleApp, create_server


class EconomyGuardTest(unittest.TestCase):
    def _state(self) -> GameState:
        p1 = Planet(id="p1", name="Alpha", owner_id="0", stability=70.0)
        emp = Empire(
            id="0",
            name="Test Republic",
            persona=Persona("Test", "technocrat", "calm"),
            planets={"p1": p1},
            stockpiles={"energy": 100.0, "minerals": 600.0, "alloys": 50.0},
            monthly_balance={"energy": 5.0, "minerals": 10.0, "alloys": 5.0},
            resources={"energy": 5.0, "minerals": 10.0, "alloys": 5.0},
        )
        other = Empire(
            id="1",
            name="Neighbor",
            persona=Persona("Neighbor", "merchant", "warm"),
        )
        deal = TradeDeal(
            id="td0",
            first_country="0",
            second_country="1",
            first_monthly={"energy": 20.0, "minerals": 50.0},
            second_monthly={"alloys": 5.0},
            date="2210.01.01",
            length=10,
        )
        return GameState(
            turn=1,
            date="2214.04.03",
            player_id="0",
            empires={"0": emp, "1": other},
            trade_deals={"td0": deal},
        )

    def test_blocks_trade_endangering_spend(self) -> None:
        state = self._state()
        guard = EconomyAndTradeGuard()
        act = Action(
            turn=1,
            empire_id="0",
            kind="market_sell",
            payload={"resource": "minerals", "amount": 500.0},
            rationale="sell minerals",
            actor="test",
        )
        verdict = guard.validate_action(state, act)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.risk_level, "blocked")
        self.assertIn("td0", verdict.endangered_deals)

    def test_tracks_mid_month_spend_and_resets_next_month(self) -> None:
        state = self._state()
        guard = EconomyAndTradeGuard()
        guard.record_action_spend("0", "2214.04.03", {"minerals": 480.0}, {})
        rep = guard.report(state, "0")
        self.assertAlmostEqual(rep["resources"]["minerals"]["effective_stockpile"], 120.0)
        self.assertEqual(rep["resources"]["minerals"]["status"], "danger")

        # Advancing to 2214.05.01 automatically resets mid-month unrefreshed spend
        state.date = "2214.05.01"
        rep_next = guard.report(state, "0")
        self.assertAlmostEqual(rep_next["resources"]["minerals"]["mid_month_spent"], 0.0)
        self.assertAlmostEqual(rep_next["resources"]["minerals"]["effective_stockpile"], 600.0)


class Save4xAndLocalisationTest(unittest.TestCase):
    def test_parameterized_empire_name_and_4x_colony(self) -> None:
        loc = Localisation({"ADJECTIVE_A": "Terran", "NOUN_B": "Directorate"})
        blk = parse_clausewitz(
            'key="%ADJECTIVE%" variables={ { key="1" value={ key="ADJECTIVE_A" } } { key="2" value={ key="NOUN_B" } } }'
        )
        self.assertEqual(loc.resolve_name_block(blk, "fallback"), "Terran Directorate")

        sample = """
version="Corona Borealis v4.6.2"
date="2214.04.03"
player={ { name="P" country=0 } }
country={
    0={
        name={ key="太平天国" }
        ethos={ ethics={ "ethic_egalitarian" "ethic_pacifist" } }
        owned_planets={ 10 }
        active_policies={ { policy="trade_policy" selected="trade_conversion_default" } }
        edicts={ { edict="map_the_stars" } }
        modules={ standard_economy_module={ resources={ energy=500 minerals=1000 } } }
    }
}
colony={
    10={
        stability=77.5
        num_sapient_pops=3000
        free_housing=1000
        total_housing=4000
        final_designation="col_capital"
        districts={ 1 }
    }
}
districts={
    1={ type="district_city" zones={ 5 } }
}
zones={
    5={ buildings={ 9 } }
}
buildings={
    9={ type="building_research_lab_1" }
}
planets={
    planet={
        10={ name={ key="太阳" } planet_class="pc_continental" coordinate={ origin=7 } }
    }
}
galactic_object={
    7={ name={ key="Sol" } coordinate={ x=0 y=0 } star_class="sc_g" hyperlane={ { to=8 } } }
    8={ name={ key="Alpha" } coordinate={ x=10 y=0 } star_class="sc_k" hyperlane={ { to=7 } } }
}
trade_deal={
    0={
        first={ country=0 recipient=1 monthly_resources={ energy=10 } }
        second={ country=1 recipient=0 monthly_resources={ minerals=8 } }
        date="2210.01.01"
        length=10
    }
}
"""
        sliced = slice_top_level_sections(sample, {"version", "date", "player", "country", "colony", "districts", "zones", "buildings", "planets", "galactic_object", "trade_deal"})
        sf = SaveFile(path=Path("mem.sav"), meta=ClausewitzBlock(), gamestate=parse_clausewitz(sliced))
        state = game_state_from_save(sf, loc)
        emp = state.empires["0"]
        self.assertEqual(emp.ethics, ["ethic_egalitarian", "ethic_pacifist"])
        self.assertEqual(emp.active_policies["trade_policy"], "trade_conversion_default")
        self.assertEqual(emp.edicts, ["map_the_stars"])
        self.assertAlmostEqual(emp.stockpiles["energy"], 500.0)
        pl = emp.planets["10"]
        self.assertAlmostEqual(pl.stability, 77.5)
        self.assertEqual(pl.districts, {"district_city": 1})
        self.assertEqual(pl.buildings, ["building_research_lab_1"])
        self.assertEqual(state.systems["7"].owner_id, "0")
        self.assertEqual(len(state.trade_deals), 1)

    def test_4x_carrier_reference_buildings_cache_and_district_level(self) -> None:
        sample = """
version="Corona Borealis v4.6.2"
date="2214.04.03"
player={ { name="P" country=0 } }
country={
    0={
        name={ key="太平天国" }
        capital=3053453312
        owned_planets={ 3053453312 }
    }
}
colony={
    3053453312={
        stability=75.5
        num_sapient_pops=3604
        final_designation="col_capital"
        districts={ 820 }
        buildings_cache={ 0 2 4 }
        carrier={ type=planet reference=3 }
    }
}
districts={
    820={ type="district_city" level=4 }
}
buildings={
    0={ type="building_capital" }
    2={ type="building_temple" }
    4={ type="building_holo_theatres" }
}
planets={
    planet={
        3053453312={ name={ key="太阳" } planet_class="pc_g_star" planet_size=30 coordinate={ origin=623 } }
        3={ name={ key="地球" } planet_class="pc_continental" planet_size=18 coordinate={ origin=623 } }
    }
}
galactic_object={
    623={ name={ key="Sol" } coordinate={ x=0 y=0 } star_class="sc_g" planet=3053453312 planet=3 }
}
"""
        sf = SaveFile(path=Path("mem.sav"), meta=ClausewitzBlock(), gamestate=parse_clausewitz(sample))
        state = game_state_from_save(sf, Localisation())
        emp = state.empires["0"]
        self.assertEqual(emp.capital_planet_id, "3")
        self.assertIn("3", emp.planets)
        self.assertNotIn("3053453312", emp.planets)
        earth = emp.planets["3"]
        self.assertEqual(earth.name, "地球")
        self.assertEqual(earth.colony_id, "3053453312")
        self.assertEqual(earth.planet_class, "pc_continental")
        self.assertEqual(earth.size, 18)
        self.assertEqual(earth.districts, {"district_city": 4})
        self.assertEqual(earth.buildings, ["building_capital", "building_temple", "building_holo_theatres"])

    def test_lookup_event_matches_top_level_definition_not_nested_ref(self) -> None:
        raw = """
namespace = demo
country_event = {
    id = demo.1
    title = "demo.1.name"
    option = {
        name = demo.1.a
        hidden_effect = {
            country_event = { id = demo.2 }
        }
    }
}

country_event = {
    id = demo.2
    hide_window = yes
    immediate = {
        country_event = { id = demo.3 }
    }
}
"""
        kb = LocalGameKnowledge(game_dir=Path("/tmp/sc_no_game_dir"))
        parsed = kb._extract_event_from_text("demo.2", raw, "demo_events.txt")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["event_id"], "demo.2")
        self.assertTrue(parsed["hide_window"])
        self.assertEqual(parsed["immediate_followups"], ["demo.3"])
        self.assertEqual(parsed["options"], [])


class NativeBridgeAndWebUiTest(unittest.TestCase):
    def test_native_bridge_talks_to_mock_unix_socket(self) -> None:
        sock_path = f"/tmp/sc_test_py_{os.getpid()}.sock"
        if os.path.exists(sock_path):
            os.unlink(sock_path)

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(2)
        stop = threading.Event()
        called_methods = []

        def loop() -> None:
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                with conn:
                    data = conn.recv(4096).decode().strip()
                    if not data:
                        continue
                    req = json.loads(data)
                    m = req["method"]
                    if m == "ping":
                        res = {"pid": 999, "mode": "active", "hooked": True, "supported_commands": 25}
                    elif m == "get_live_status":
                        res = {"in_game": True, "paused": True, "speed": 2, "viewed_system": -1, "sub_tick": 0, "num_players": 1}
                    elif m == "post_command":
                        called_methods.append(("post_command", req.get("params", {})))
                        res = {"accepted": True, "command": req["params"]["command_class"], "token": 12138}
                    elif m == "set_speed":
                        called_methods.append(("set_speed", req.get("params", {})))
                        res = {"accepted": True, "target_speed": req["params"]["speed"], "steps_posted": 1}
                    elif m == "exec_scoped_effect":
                        called_methods.append(("exec_scoped_effect", req.get("params", {})))
                        res = {"accepted": True, "output": "ok"}
                    else:
                        res = {"accepted": True}
                    conn.sendall((json.dumps({"id": req["id"], "ok": True, "result": res}) + "\n").encode())

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        try:
            bridge = NativeMacBridge(
                sock_path=Path(sock_path),
                save_path=Path("/tmp/sc_no_such_save.sav"),
                game_dir=Path("/tmp/sc_no_such_game_dir"),
            )
            # Seed a mock state directly so no disk save is needed
            demo = build_demo_state()
            demo.player_id = "technocracy"
            bridge._state = demo
            bridge._loaded_save = Path("mock.sav")
            info = bridge.bridge_info()
            self.assertTrue(info["connected"])
            self.assertEqual(info["mode"], "active")

            act = Action(
                turn=0,
                empire_id="mercantile",  # Targeting an AI empire!
                kind="toggle_edict",
                payload={"edict": "map_the_stars", "enable": True},
                rationale="test AI empire edict",
                actor="unit_test",
            )
            res = bridge.execute(act)
            self.assertTrue(res.ok)
            self.assertEqual(called_methods[0][0], "post_command")
            self.assertEqual(called_methods[0][1]["command_class"], "CAddEdictCommand")
            self.assertEqual(called_methods[0][1]["fields"]["str_0x20"], "map_the_stars")

            res_spd = bridge.execute(
                Action(
                    turn=0,
                    empire_id="technocracy",
                    kind="set_speed",
                    payload={"speed": 4},
                    rationale="speed up test",
                    actor="unit_test",
                )
            )
            self.assertTrue(res_spd.ok)
            self.assertEqual(called_methods[1], ("set_speed", {"speed": 4}))
        finally:
            stop.set()
            srv.close()
            if os.path.exists(sock_path):
                os.unlink(sock_path)

    def test_web_ui_http_endpoints(self) -> None:
        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_nonexistent_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        demo.date = "2205.01.01"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url="", api_key="", model=""))
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            for ep in ("/", "/api/status", "/api/map", "/api/empire", "/api/ai_empires", "/api/safety"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{ep}", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read().decode("utf-8")
                    if ep.startswith("/api/"):
                        data = json.loads(body)
                        self.assertIsInstance(data, dict)
            # Offline chat briefing
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat",
                data=json.dumps({"message": "分析局势"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                chat = json.loads(resp.read().decode("utf-8"))
                self.assertIn("reply", chat)
                self.assertIn("离线参谋简报", chat["reply"])
        finally:
            server.shutdown()
            server.server_close()


class FogOfWarTest(unittest.TestCase):
    def _build_fog_state(self) -> GameState:
        p_home = Planet(id="p0", name="Earth", owner_id="0", stability=72.0)
        p_low = Planet(id="p1", name="Xeno Home", owner_id="1", stability=60.0)
        p_high = Planet(id="p2", name="Ally Prime", owner_id="2", stability=80.0)
        p_hidden = Planet(id="p3", name="Hidden World", owner_id="3", stability=50.0)

        player = Empire(
            id="0",
            name="Player Republic",
            persona=Persona("Player", "technocrat", "calm"),
            planets={"p0": p_home},
            stockpiles={"energy": 500.0, "minerals": 800.0},
            metrics={"military_power": 1200.0, "economy_power": 900.0, "tech_power": 700.0},
            visited_systems=["s0"],
            known_hyperlane_systems=["s0", "s1"],
            intel_by_country={"1": 35.0, "2": 95.0},
            relations=[
                {"country": "1", "communications": True},
                {"country": "2", "communications": True},
            ],
            active_policies={"trade_policy": "trade_conversion_default"},
        )
        low_intel = Empire(
            id="1",
            name="Low Intel Empire",
            persona=Persona("Low", "merchant", "cautious"),
            planets={"p1": p_low},
            stockpiles={"energy": 9999.0},
            monthly_balance={"energy": 123.0},
            metrics={"military_power": 4321.0, "economy_power": 2345.0, "tech_power": 1111.0},
            tech_alternatives={"physics": ["tech_secret_laser"]},
            active_policies={"war_philosophy": "unrestricted_wars"},
            ethics=["ethic_militarist"],
        )
        high_intel = Empire(
            id="2",
            name="High Intel Ally",
            persona=Persona("Ally", "diplomat", "warm"),
            planets={"p2": p_high},
            stockpiles={"energy": 8888.0},
            monthly_balance={"energy": 88.0},
            metrics={"military_power": 3000.0, "economy_power": 2500.0, "tech_power": 2000.0},
            tech_alternatives={"society": ["tech_secret_bio"]},
            active_policies={"war_philosophy": "defensive_wars"},
            ethics=["ethic_pacifist"],
        )
        uncontacted = Empire(
            id="3",
            name="Uncontacted Mystery",
            persona=Persona("Mystery", "isolationist", "cold"),
            planets={"p3": p_hidden},
            stockpiles={"energy": 7777.0},
            metrics={"military_power": 99999.0},
        )
        systems = {
            "s0": StarSystem(id="s0", name="Sol", x=0.0, y=0.0, owner_id="0", flags=["guardian_system", "hostile_system"], hyperlanes=["s1"]),
            "s1": StarSystem(id="s1", name="Alpha Secret", x=10.0, y=0.0, owner_id="1", star_class="sc_black_hole", flags=["guardian_system", "hostile_system"], hyperlanes=["s0", "s2"]),
            "s2": StarSystem(id="s2", name="Far Unknown", x=20.0, y=0.0, owner_id="3", star_class="sc_pulsar", hyperlanes=["s1"]),
        }
        return GameState(
            turn=1,
            date="2214.04.03",
            player_id="0",
            empires={"0": player, "1": low_intel, "2": high_intel, "3": uncontacted},
            systems=systems,
            trade_deals={
                "own": TradeDeal(id="own", first_country="0", second_country="1", first_monthly={"energy": 10.0}),
                "secret": TradeDeal(id="secret", first_country="1", second_country="3", first_monthly={"alloys": 20.0}),
            },
        )

    def test_strict_fog_masks_systems_empires_and_spoilers(self) -> None:
        raw = self._build_fog_state()
        self.assertTrue(has_fog_telemetry(raw.empires["0"]))
        masked = apply_fog_of_war(raw, "0")

        # Deep-space unexplored system omitted; visited strips spoiler flags; sensor_fringe masks everything
        self.assertIn("s0", masked.systems)
        self.assertEqual(masked.systems["s0"].visibility, "full")
        self.assertNotIn("guardian_system", masked.systems["s0"].flags)
        self.assertIn("hostile_system", masked.systems["s0"].flags)
        self.assertIn("s1", masked.systems)
        self.assertEqual(masked.systems["s1"].visibility, "sensor_fringe")
        self.assertEqual(masked.systems["s1"].name, "未探索 #s1")
        self.assertEqual(masked.systems["s1"].star_class, "unknown")
        self.assertEqual(masked.systems["s1"].flags, [])
        self.assertNotIn("s2", masked.systems)

        # Uncontacted empire omitted; player intact
        self.assertIn("0", masked.empires)
        self.assertEqual(masked.empires["0"].stockpiles["energy"], 500.0)
        self.assertNotIn("3", masked.empires)

        # Low-intel empire: exact power floats, stockpiles, tech, and policies hidden
        e1 = masked.empires["1"]
        self.assertEqual(e1.stockpiles, {})
        self.assertEqual(e1.monthly_balance, {})
        self.assertEqual(e1.tech_alternatives, {})
        self.assertEqual(e1.active_policies, {})
        self.assertNotIn("military_power", e1.metrics)
        self.assertNotIn("economy_power", e1.metrics)
        self.assertNotIn("tech_power", e1.metrics)

        # High-intel empire (>= 90): exact power floats visible, stockpiles & tech still hidden
        e2 = masked.empires["2"]
        self.assertEqual(e2.stockpiles, {})
        self.assertEqual(e2.tech_alternatives, {})
        self.assertAlmostEqual(e2.metrics["military_power"], 3000.0)

        # Trade deals filtered to viewer's own deals only
        self.assertIn("own", masked.trade_deals)
        self.assertNotIn("secret", masked.trade_deals)

    def test_extract_events_excludes_delayed_spoiler_events(self) -> None:
        sample = """
version="Corona Borealis v4.6.2"
date="2214.04.03"
player={ { name="P" country=0 } }
country={ 0={ name={ key="Player" } } }
delayed_event={ { event="crisis.1000" days=500 } }
"""
        sf = SaveFile(path=Path("mem.sav"), meta=ClausewitzBlock(), gamestate=parse_clausewitz(sample))
        state = game_state_from_save(sf, Localisation())
        self.assertEqual(state.empires["0"].active_events, [])


class McpControlAndHttpTest(unittest.TestCase):
    def test_control_mode_vs_default_read_only(self) -> None:
        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_nonexistent_mcp_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        store = StateStore(save_path=Path("/tmp/sc_no_such_save.sav"), game_dir=Path("/tmp/sc_no_such_game_dir"), bridge=bridge)

        ro_server = McpServer(store)
        ro_names = {t["name"] for t in ro_server.tools}
        self.assertNotIn("set_policy", ro_names)
        self.assertNotIn("control_game_clock", ro_names)

        ctrl_server = McpServer(store, allow_control=True, strict_fog=True, strategist=EmpireStrategist(bridge=bridge))
        ctrl_names = {t["name"] for t in ctrl_server.tools}
        for expected in ("set_policy", "toggle_edict", "apply_planet_directive", "control_game_clock"):
            self.assertIn(expected, ctrl_names)

    def test_http_mcp_endpoint_process_api_and_light_ui(self) -> None:
        styles = (Path(__file__).resolve().parent.parent / "src" / "stellaris_council" / "ui" / "styles.css").read_text(encoding="utf-8").lower()
        self.assertNotIn("#070b14", styles)
        self.assertNotIn("#050811", styles)

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_nonexistent_http_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        demo.date = "2205.01.01"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url="", api_key="", model=""))
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/process", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                proc = json.loads(resp.read().decode("utf-8"))
                self.assertIn("diagnosis", proc)

            def rpc(payload: dict) -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/mcp",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    return json.loads(resp.read().decode("utf-8"))

            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "stellaris-council")
            tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {tool["name"] for tool in tools["result"]["tools"]}
            self.assertIn("get_player", names)
            self.assertIn("control_game_clock", names)
            call = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_state", "arguments": {}}})
            self.assertFalse(call["result"]["isError"])
        finally:
            server.shutdown()
            server.server_close()


class PdxLauncherProfileTest(unittest.TestCase):
    def test_prepare_pdx_launcher_profile_does_not_modify_game_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mock_game = tmp_path / "mock_stellaris"
            mock_game.mkdir()
            orig_settings = {
                "gameId": "stellaris",
                "exePath": "./stellaris.app/Contents/MacOS/stellaris",
                "exeArgs": ["-gdpr-compliant"],
            }
            orig_bytes = json.dumps(orig_settings).encode("utf-8")
            (mock_game / "launcher-settings.json").write_bytes(orig_bytes)
            (mock_game / "common").mkdir()

            profile = prepare_pdx_launcher_profile(
                repo_root=tmp_path / "repo",
                game_dir=mock_game,
                with_mt=False,
            )
            self.assertEqual((mock_game / "launcher-settings.json").read_bytes(), orig_bytes)
            patched = json.loads((profile / "launcher-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(patched["exePath"], "./run_stellaris_injected.sh")
            wrapper = profile / "run_stellaris_injected.sh"
            self.assertTrue(wrapper.is_file())
            self.assertTrue(os.access(wrapper, os.X_OK))
            self.assertTrue((profile / "common").is_symlink())


class FastParserAndParityTest(unittest.TestCase):
    def test_native_fastparse_matches_python_and_lazy_index(self) -> None:
        sample = """
version="Corona Borealis v4.6.2"
date="2214.04.03"
unused_big={ a=1 b={ c=2 } }
country={
    0={
        name={ key="太平天国" }
        ship_names={ "Ignored1" "Ignored2" }
        active_policies={ { policy="war_philosophy" selected="liberation_wars" date="2200.03.15" } }
    }
}
"""
        native_blk = _parse_sections_native(sample.encode("utf-8"), {"version", "date", "country"})
        py_blk = parse_clausewitz(slice_top_level_sections(sample, {"version", "date", "country"}))
        self.assertIsNotNone(native_blk)
        self.assertEqual(native_blk.scalar("version"), py_blk.scalar("version"))
        self.assertEqual(native_blk.scalar("date"), py_blk.scalar("date"))
        c0_nat = native_blk.get_block("country").get_block("0")
        self.assertIsNotNone(c0_nat)
        self.assertIsNone(c0_nat.get("ship_names"))  # whitelisted out
        self.assertEqual(
            c0_nat.get_block("active_policies").anonymous_blocks()[0].scalar("policy"),
            "war_philosophy",
        )

        # Lazy index works cleanly past >16 entries and preserves last-one-wins
        big = ClausewitzBlock([(f"k{i}", f"v{i}") for i in range(40)] + [("k5", "override")])
        self.assertEqual(big.get("k39"), "v39")
        self.assertEqual(big.get("k5"), "override")
        self.assertIn("k20", big)

    def test_war_and_relation_fog_and_schedule_parity(self) -> None:
        player = Empire(
            id="0",
            name="Player",
            persona=Persona("P", "tech", "calm"),
            visited_systems=["s0"],
            intel_by_country={"1": 40.0},
            relations=[
                {"country": "1", "communications": True, "contact": True},
                {"country": "9", "communications": False, "contact": False},
            ],
            council_agenda={"agenda": "agenda_unlock_slot", "progress": 50.2, "next_election": "2220.07.01", "cooldowns": {}, "positions": []},
            incoming_actions=[{"action_type": "action_form_non_aggression_pact", "actor": "1", "timeout": "2214.09.30"}],
            build_queues=[{"queue_id": "q1", "type": "planet", "location_id": "3", "item_count": 1}],
        )
        ally = Empire(id="1", name="Known Neighbor", persona=Persona("A", "dip", "warm"))
        hidden = Empire(id="9", name="Secret Xeno", persona=Persona("H", "iso", "cold"))
        state = GameState(
            date="2214.04.03",
            tick=100,
            player_id="0",
            paused=True,
            speed=2,
            empires={"0": player, "1": ally, "9": hidden},
            systems={"s0": StarSystem(id="s0", name="Sol", owner_id="0")},
            wars=[
                {"id": "w1", "name": "Visible War", "attackers": ["1"], "defenders": ["9"]},
                {"id": "w2", "name": "Secret War", "attackers": ["8"], "defenders": ["9"]},
            ],
        )
        masked = apply_fog_of_war(state, "0")
        self.assertEqual([r["country"] for r in masked.empires["0"].relations], ["1"])
        self.assertEqual([w["name"] for w in masked.wars], ["Visible War"])

        # Confirm advisor tool matches projection output 1:1
        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_no_parity_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        bridge._state = state
        strat = EmpireStrategist(bridge=bridge, knowledge=LocalGameKnowledge(Path("/tmp/sc_no_kb")))
        tool_sched, _ = strat._run_tool("get_live_clock_and_schedule", {}, "0")
        proj_sched = project_schedule_and_agenda(masked, "0", strat.knowledge, bridge_info=bridge.bridge_info())
        self.assertEqual(tool_sched["council_agenda"]["progress"], proj_sched["council_agenda"]["progress"])
        self.assertEqual(tool_sched["incoming_actions"], proj_sched["incoming_actions"])
        self.assertEqual(tool_sched["clock"], proj_sched["clock"])


class PlayerLegalNativeCommandsTest(unittest.TestCase):
    def test_native_commands_and_player_legal_guard(self) -> None:
        sock_path = f"/tmp/sc_legal_{os.getpid()}.sock"
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)
        stop = threading.Event()
        calls = []

        def loop() -> None:
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                with conn:
                    raw = conn.recv(4096).decode().strip()
                    if not raw:
                        continue
                    req = json.loads(raw)
                    m = req["method"]
                    calls.append((m, req.get("params", {})))
                    if m == "ping":
                        res = {"pid": 123, "mode": "active", "hooked": True, "supported_commands": 31}
                    elif m == "get_live_status":
                        res = {"in_game": True, "paused": False, "speed": 2, "num_players": 1}
                    elif m == "post_command":
                        res = {"accepted": True, "command": req["params"]["command_class"], "token": 1}
                    elif m == "set_paused":
                        res = {"accepted": True, "paused": req["params"]["paused"], "method": "CPauseGame"}
                    else:
                        res = {"accepted": True}
                    conn.sendall((json.dumps({"id": req["id"], "ok": True, "result": res}) + "\n").encode())

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        try:
            bridge = NativeMacBridge(
                sock_path=Path(sock_path),
                save_path=Path("/tmp/sc_no_such_save.sav"),
                game_dir=Path("/tmp/sc_no_such_game_dir"),
                player_legal_only=True,
            )
            demo = build_demo_state()
            demo.player_id = "0"
            demo.empires["0"] = demo.empires.pop("technocracy")
            bridge._state = demo

            # Policy, research, council agenda, finish agenda -> all use native post_command
            self.assertTrue(bridge.execute(Action(0, "0", "set_policy", payload={"policy": "war_philosophy", "option": "liberation_wars"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "select_research", payload={"tech": "tech_mining_1"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "set_council_agenda", payload={"agenda": "agenda_unlock_slot"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "finish_agenda", rationale="t", actor="t")).ok)

            # Cheat-style console fallback MUST be refused for player in player_legal_only mode
            cheat_res = bridge.execute(Action(0, "0", "queue_building", planet_id="p1", payload={"building": "building_research_lab_1"}, rationale="t", actor="t"))
            self.assertFalse(cheat_res.ok)
            self.assertIn("作弊", cheat_res.detail)

            posted = [p["command_class"] for m, p in calls if m == "post_command"]
            self.assertEqual(
                posted,
                [
                    "CSetPolicyCommand",
                    "CResearchTechnologyCommand",
                    "CSetCouncilAgendaCommand",
                    "CFinishAgendaCommand",
                ],
            )
        finally:
            stop.set()
            srv.close()
            if os.path.exists(sock_path):
                os.unlink(sock_path)


class NativeLlmPresetsAndTestConnectionTest(unittest.TestCase):
    def test_presets_have_no_claude_and_gemini_schema_sanitized(self) -> None:
        raw = json.dumps(PROVIDER_PRESETS).lower()
        self.assertNotIn("claude", raw)
        self.assertNotIn("anthropic", raw)
        for pid in ("gemini", "openai", "deepseek", "qwen", "openrouter", "ollama", "custom"):
            self.assertIn(pid, PROVIDER_PRESETS)

        cleaned = _sanitize_schema_for_gemini(
            {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string", "title": "A"}}}
        )
        self.assertNotIn("additionalProperties", cleaned)
        self.assertEqual(cleaned["type"], "OBJECT")
        self.assertNotIn("title", cleaned["properties"]["a"])

    def test_connectivity_test_openai_and_gemini_mock(self) -> None:
        class MockLLMHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102
                return

            def do_POST(self):  # noqa: N802
                if "generateContent" in self.path:
                    resp = {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
                else:
                    resp = {"choices": [{"message": {"content": "OK"}}]}
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockLLMHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            oa = LLMClient(LLMConfig(preset="openai", provider="openai_compatible", base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-test", model="gpt-4.1-mini"))
            r1 = oa.test_connection()
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["reply_preview"], "OK")

            gm = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url=f"http://127.0.0.1:{port}/v1beta", api_key="AIza-test", model="gemini-2.5-flash"))
            r2 = gm.test_connection()
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["reply_preview"], "OK")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_ui_assets_have_voice_bar_on_every_tab_and_schedule_tab(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "src" / "stellaris_council" / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        css = (ui_dir / "styles.css").read_text(encoding="utf-8").lower()
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("#070b14", css)
        self.assertNotIn("#050811", css)
        self.assertNotIn("无身份剧透", html)
        self.assertNotIn("无身份剧透", app_js)
        for tab_id in (
            "tab-launcher",
            "tab-schedule",
            "tab-map",
            "tab-economy",
            "tab-governance",
            "tab-military",
            "tab-events",
            "tab-ai",
            "tab-playbooks",
            "tab-evolve",
        ):
            idx = html.find(f'id="{tab_id}"')
            self.assertNotEqual(idx, -1, f"missing {tab_id}")
            snippet = html[idx : idx + 600]
            self.assertIn("voice-bar", snippet, f"missing voice-bar in {tab_id}")
        self.assertIn('id="btnMicChat"', html)
        self.assertIn('id="btnMicDoctrine"', html)
        # Verify Stellaris 2D map orientation default (+X=West, +Y=South -> flipX=true, flipY=false)
        self.assertIn("flipX: true, flipY: false", app_js)
        self.assertIn("selected_region", app_js)


class Turn4FeaturesTest(unittest.TestCase):
    def test_edict_eligibility_and_leader_localisation(self) -> None:
        from stellaris_council.knowledge import (
            evaluate_ascension_perk_eligibility,
            evaluate_edict_eligibility,
        )

        emp = Empire(
            id="0",
            name="Test Democracy",
            persona=Persona("T", "tech", "calm"),
            authority="auth_democratic",
            origin="origin_default",
            ethics=["ethic_egalitarian", "ethic_pacifist", "ethic_spiritualist"],
            civics=["civic_galactic_curators"],
            researched_techs=["tech_planetary_unification"],
            traditions=["tr_discovery_adopt"],
            edicts=["map_the_stars"],
            stockpiles={"energy": 100.0, "unity": 200.0},
            monthly_balance={"energy": 10.0, "unity": 20.0},
        )
        # Active edict stays eligible
        ok, rs = evaluate_edict_eligibility({"key": "map_the_stars", "potential": {"always": "no"}}, emp)
        self.assertTrue(ok)
        self.assertEqual(rs, [])

        # Gestalt-only, nomad-only, ethic mismatch, civic mismatch, missing strategic resource, always=no
        cases = [
            ({"key": "e_gest", "potential": {"is_gestalt": "yes"}}, "格式塔"),
            ({"key": "e_nomad", "potential": {"is_nomadic": "yes"}}, "游牧"),
            ({"key": "e_auth", "potential": {"is_authoritarian": "yes"}}, "ethic_authoritarian"),
            ({"key": "e_dark", "potential": {"is_dark_consortium_empire": "yes"}}, "is_dark_consortium_empire"),
            ({"key": "e_tech", "prerequisites": ["tech_mega_engineering"]}, "tech_mega_engineering"),
            ({"key": "e_or_tech", "prerequisites_any": [["tech_mine_volatile_motes", "tech_volatile_motes"]]}, "tech_mine_volatile_motes"),
            ({"key": "e_sr", "upkeep": {"sr_zro": "1"}}, "sr_zro"),
            ({"key": "e_no", "potential": {"always": "no"}}, "已禁用"),
            ({"key": "e_ct", "potential": {"custom_tooltip": {"fail_text": "x", "has_technology": "tech_missing"}}}, "tech_missing"),
        ]
        for meta, expected_substr in cases:
            ok, reasons = evaluate_edict_eligibility(meta, emp)
            self.assertFalse(ok, f"{meta['key']} should be ineligible")
            self.assertTrue(any(expected_substr in r for r in reasons), f"{meta['key']}: {reasons}")

        # Positive civic + ethic checks pass
        ok_ok, _ = evaluate_edict_eligibility(
            {
                "key": "decentralized_research",
                "potential": {"is_galactic_curators_empire": "yes", "is_egalitarian": "yes", "is_nomadic": "no"},
            },
            emp,
        )
        self.assertTrue(ok_ok)

        # Ascension perk eligibility check handles custom_tooltip list unwrapping
        ok_ap, rs_ap = evaluate_ascension_perk_eligibility(
            {"key": "ap_test", "possible": {"custom_tooltip": {"fail_text": "f", "has_tradition": "tr_missing"}}},
            emp,
        )
        self.assertFalse(ok_ap)
        self.assertTrue(any("tr_missing" in r for r in rs_ap))

        # Leader composite template & Paradox Chinese metadata cleanup
        loc = Localisation({"HUMAN1_CHR_Carmela": "卡梅拉", "HUMAN1_CHR_Conti": "孔蒂"})
        blk = parse_clausewitz(
            'key="%LEADER_2%" variables={ { key="1" value={ key="HUMAN1_CHR_Carmela" } } { key="2" value={ key="HUMAN1_CHR_Conti" } } }'
        )
        self.assertEqual(loc.resolve_name_block(blk, "fallback"), "卡梅拉 孔蒂")
        loc_meta = Localisation({"L1": "勇|||reg:雍", "L2": "谢1&!xing"})
        self.assertEqual(loc_meta.resolve("L1"), "勇")
        self.assertEqual(loc_meta.resolve("L2"), "谢")

    def test_unity_projection_and_fog_stripping(self) -> None:
        from stellaris_council.projection import project_empire

        player = Empire(
            id="0",
            name="Player",
            persona=Persona("P", "tech", "calm"),
            tradition_categories=["tradition_discovery"],
            traditions=["tr_discovery_adopt", "tr_discovery_finish"],
            ascension_perks=["ap_transcendent_learning"],
            relics=["r_celestial_chart_0"],
            leaders=[{"id": "1", "name": "Alice", "class": "scientist", "level": 3, "age": 30, "is_ruler": True}],
            factions=[{"id": "2", "type": "progressive", "name": "Reform", "support_percent": 50.0, "approval": 70.0}],
            monthly_market_trades=[{"id": "9", "trade_type": "market_sell", "resource": "energy", "amount": 64.0, "price": 0.0}],
            current_research={"physics": {"technology": "tech_lasers_2", "progress": 120.5}},
            visited_systems=["s0"],
            intel_by_country={"1": 50.0},
            relations=[{"country": "1", "communications": True}],
        )
        other = Empire(
            id="1",
            name="AI",
            persona=Persona("A", "war", "bold"),
            tradition_categories=["tradition_supremacy"],
            relics=["r_secret_relic"],
            leaders=[{"id": "99", "name": "Secret", "class": "commander", "level": 5}],
            factions=[{"id": "88", "type": "imperialist", "name": "War"}],
            monthly_market_trades=[{"id": "77", "trade_type": "market_buy", "resource": "alloys", "amount": 10.0}],
        )
        state = GameState(
            date="2214.04.03",
            player_id="0",
            empires={"0": player, "1": other},
            systems={"s0": StarSystem(id="s0", name="Sol", owner_id="0")},
        )
        masked = apply_fog_of_war(state, "0")
        self.assertEqual(masked.empires["1"].tradition_categories, [])
        self.assertEqual(masked.empires["1"].relics, [])
        self.assertEqual(masked.empires["1"].leaders, [])
        self.assertEqual(masked.empires["1"].factions, [])
        self.assertEqual(masked.empires["1"].monthly_market_trades, [])

        proj = project_empire(masked, "0", LocalGameKnowledge(Path("/tmp/sc_no_kb")))
        self.assertEqual(len(proj["current_research_list"]), 1)
        self.assertEqual(proj["current_research_list"][0]["technology"], "tech_lasers_2")
        up = proj["unity_progression"]
        self.assertEqual(len(up["adopted_trees"]), 1)
        self.assertEqual(len(up["relics"]), 1)
        self.assertEqual(len(up["leaders"]), 1)
        self.assertEqual(len(up["factions"]), 1)
        self.assertEqual(len(up["monthly_market_trades"]), 1)

    def test_playbooks_bilingual_and_no_claude(self) -> None:
        from stellaris_council.playbooks import compile_playbook_prompt, list_playbooks

        data = list_playbooks()
        self.assertEqual(len(data["playbooks"]), 16)
        raw = json.dumps(data, ensure_ascii=False).lower()
        self.assertNotIn("claude", raw)
        self.assertNotIn("anthropic", raw)
        p_zh = compile_playbook_prompt(data["enabled_ids"], lang="zh-CN")
        p_en = compile_playbook_prompt(data["enabled_ids"], lang="en-US")
        self.assertTrue(len(p_zh) > 100)
        self.assertTrue(len(p_en) > 100)
        self.assertNotEqual(p_zh, p_en)

    def test_self_evolution_sandbox_approve_rollback_and_auto_rollback(self) -> None:
        from stellaris_council.self_evolve import SelfEvolutionManager, resolve_repo_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            sample = root / "src" / "mod.py"
            sample.write_text("VALUE = 1\n", encoding="utf-8")
            (root / "tests" / "test_mod.py").write_text(
                "import unittest, sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))\n"
                "import mod\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertIn(mod.VALUE, (1, 2))\n",
                encoding="utf-8",
            )
            # Sandbox blocks traversal & protected paths
            for bad in ("../outside.py", ".git/config", ".env", "LICENSE", "runtime/x"):
                with self.assertRaises(ValueError):
                    resolve_repo_file(root, bad)

            mgr = SelfEvolutionManager(repo_root=root, run_tests=True)
            prop_res = mgr.propose(
                title="Bump VALUE to 2",
                diagnosis="test",
                edits=[{"path": "src/mod.py", "target": "VALUE = 1", "replacement": "VALUE = 2"}],
                pause_game=False,
            )
            self.assertTrue(prop_res["ok"])
            prop = prop_res["proposal"]
            self.assertIn("-VALUE = 1", prop["diff"])
            self.assertIn("+VALUE = 2", prop["diff"])
            approved = mgr.approve(prop["id"])
            self.assertEqual(approved["status"], "applied")
            self.assertEqual(sample.read_text(encoding="utf-8"), "VALUE = 2\n")

            rolled = mgr.rollback(prop["id"])
            self.assertEqual(rolled["proposal"]["status"], "rolled_back")
            self.assertEqual(sample.read_text(encoding="utf-8"), "VALUE = 1\n")

            # Auto-rollback when unit tests fail!
            bad_prop = mgr.propose(
                title="Break VALUE",
                diagnosis="bad edit",
                edits=[{"path": "src/mod.py", "target": "VALUE = 1", "replacement": "VALUE = 999"}],
                pause_game=False,
            )["proposal"]
            bad_res = mgr.approve(bad_prop["id"])
            self.assertEqual(bad_res["status"], "failed_rolled_back")
            self.assertEqual(sample.read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_i18n_key_parity_and_new_http_apis(self) -> None:
        import re

        i18n_path = Path(__file__).resolve().parent.parent / "src" / "stellaris_council" / "ui" / "i18n.js"
        text = i18n_path.read_text(encoding="utf-8")
        zh_block = text.split('"zh-CN": {', 1)[1].split('"en-US": {', 1)[0]
        en_block = text.split('"en-US": {', 1)[1].split("  };\n", 1)[0]
        zh_keys = set(re.findall(r"^\s*([a-z0-9_]+)\s*:", zh_block, re.M))
        en_keys = set(re.findall(r"^\s*([a-z0-9_]+)\s*:", en_block, re.M))
        self.assertGreater(len(zh_keys), 40)
        self.assertEqual(zh_keys, en_keys, f"i18n mismatch: zh-only={zh_keys - en_keys}, en-only={en_keys - zh_keys}")

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_t4_http_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url="", api_key="", model=""))
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/i18n.js", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("STELLARIS_I18N", resp.read().decode("utf-8"))
            for ep in ("/api/playbooks", "/api/config/language", "/api/evolve/proposals"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{ep}", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIsInstance(json.loads(resp.read().decode("utf-8")), dict)
        finally:
            server.shutdown()
            server.server_close()

    def test_new_native_commands_relic_ascend_situation_leader(self) -> None:
        sock_path = f"/tmp/sc_t4_cmd_{os.getpid()}.sock"
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)
        stop = threading.Event()
        posted: list[str] = []

        def loop() -> None:
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                with conn:
                    raw = conn.recv(4096).decode().strip()
                    if not raw:
                        continue
                    req = json.loads(raw)
                    m = req["method"]
                    if m == "ping":
                        res = {"pid": 321, "mode": "active", "hooked": True, "supported_commands": 33}
                    elif m == "get_live_status":
                        res = {"in_game": True, "paused": True, "speed": 2, "num_players": 1}
                    elif m == "post_command":
                        posted.append(req["params"]["command_class"])
                        res = {"accepted": True, "command": req["params"]["command_class"], "token": 1}
                    else:
                        res = {"accepted": True}
                    conn.sendall((json.dumps({"id": req["id"], "ok": True, "result": res}) + "\n").encode())

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        try:
            bridge = NativeMacBridge(
                sock_path=Path(sock_path),
                save_path=Path("/tmp/sc_no_such_save.sav"),
                game_dir=Path("/tmp/sc_no_such_game_dir"),
                player_legal_only=True,
            )
            demo = build_demo_state()
            demo.player_id = "0"
            demo.empires["0"] = demo.empires.pop("technocracy")
            demo.empires["0"].leaders = [
                {"id": "100", "name": "Ruler", "class": "official", "level": 3, "is_ruler": True},
                {"id": "101", "name": "Sci", "class": "scientist", "level": 2, "is_ruler": False},
            ]
            bridge._state = demo

            self.assertTrue(bridge.execute(Action(0, "0", "activate_relic", payload={"relic": "r_celestial_chart_0"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "ascend_planet", planet_id="3", payload={"planet_id": "3"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "set_situation_approach", payload={"situation_id": "5", "approach": "approach_a"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "toggle_auto_research", payload={"enable": True}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "cancel_research", payload={"tech": "tech_lasers_2"}, rationale="t", actor="t")).ok)

            # Firing the ruler must be refused!
            r_refuse = bridge.execute(Action(0, "0", "fire_leader", payload={"leader_id": "100"}, rationale="t", actor="t"))
            self.assertFalse(r_refuse.ok)

            self.assertEqual(
                posted,
                [
                    "CActivateRelicCommand",
                    "CIncreasePlanetaryAscensionTierCommand",
                    "CSetSituationApproachCommand",
                    "CAutoResearchTechnologyCommand",
                    "CCancelResearchTechnologyCommand",
                ],
            )
        finally:
            stop.set()
            srv.close()
            if os.path.exists(sock_path):
                os.unlink(sock_path)


class P0P2RoadmapTest(unittest.TestCase):
    def test_attention_snapshot_note_and_run_until(self) -> None:
        from stellaris_council.attention import (
            build_attention_snapshot,
            format_attention_note,
            run_until,
        )

        class FakeBridge:
            def __init__(self) -> None:
                self.calls = 0
                self.paused = True
                self.date = "2214.04.03"
                self.events: list[dict] = []
                parent = self

                class _FakeClient:
                    def exists(self) -> bool:
                        return True

                    def call(self, method: str, params=None) -> dict:
                        if method == "get_live_status":
                            return {"ok": True, "result": parent.get_live_status()}
                        return {"ok": False}

                self.client = _FakeClient()

            def observe(self) -> GameState:
                return GameState(
                    date=self.date,
                    player_id="0",
                    paused=self.paused,
                    speed=2,
                    empires={
                        "0": Empire(
                            id="0",
                            name="Player",
                            persona=Persona("P", "tech", "calm"),
                            incoming_actions=[{"action_type": "action_form_defensive_pact", "actor": "1"}],
                        )
                    },
                )

            def bridge_info(self) -> dict:
                return {"connected": True, "mode": "active", "paused": self.paused, "speed": 2}

            def get_live_status(self) -> dict:
                self.calls += 1
                if self.calls >= 2:
                    self.date = "2214.04.05"
                    self.events = [
                        {
                            "window_id": 7,
                            "kind": "event",
                            "event_key": "mod_unknown.99",
                            "title": "Mystery Rift",
                            "options": [{"index": 0, "label": "Open", "enabled": True}],
                        }
                    ]
                return {"in_game": True, "paused": self.paused, "speed": 2, "game_date": self.date, "open_event_count": len(self.events)}

            def get_active_events(self) -> dict:
                return {"supported": True, "events": self.events, "diagnostic": ""}

            def execute(self, action: Action):
                from stellaris_council.bridge import ActionResult
                if action.kind == "set_paused":
                    self.paused = bool(action.payload.get("paused", True))
                elif action.kind == "resume":
                    self.paused = False
                elif action.kind == "pause":
                    self.paused = True
                return ActionResult(True, "ok")

        fb = FakeBridge()
        kb = LocalGameKnowledge(Path("/tmp/sc_no_kb"))
        res = run_until(fb, knowledge=kb, days=30, max_seconds=2.0, poll_interval=0.01)
        self.assertEqual(res["stopped_reason"], "event_popup")
        self.assertTrue(fb.paused)
        note = format_attention_note(res["attention"])
        self.assertIn("[attention", note)
        self.assertGreaterEqual(res["attention"]["open_event_count"], 1)

        snap = build_attention_snapshot(fb.observe(), fb, knowledge=kb, empire_id="0")
        self.assertTrue(any("link" in a and "tool" in a["link"] for a in snap["alerts"]))

    def test_journal_deltas_and_intent_sanitization(self) -> None:
        from stellaris_council.journal import CampaignJournal, sanitize_ai_reply

        j = CampaignJournal(db_path=Path(":memory:"))
        s1 = GameState(
            date="2210.01.01",
            player_id="0",
            empires={
                "0": Empire(
                    id="0",
                    name="Republic",
                    persona=Persona("P", "tech", "calm"),
                    planets={"1": Planet(id="1", name="Earth", owner_id="0")},
                    researched_techs=["tech_a"],
                    traditions=["tr_1"],
                    ascension_perks=[],
                    relics=[],
                    monthly_balance={"energy": 10.0},
                    leaders=[{"id": "10", "name": "Ruler A", "class": "official", "level": 2}],
                )
            },
            wars=[],
            trade_deals={},
        )
        self.assertEqual(j.record_snapshot(s1, "0"), [])

        s2 = GameState(
            date="2210.06.01",
            player_id="0",
            empires={
                "0": Empire(
                    id="0",
                    name="Republic",
                    persona=Persona("P", "tech", "calm"),
                    planets={
                        "1": Planet(id="1", name="Earth", owner_id="0"),
                        "2": Planet(id="2", name="Mars", owner_id="0"),
                    },
                    researched_techs=["tech_a", "tech_b"],
                    traditions=["tr_1", "tr_2"],
                    ascension_perks=["ap_1"],
                    relics=["r_1"],
                    monthly_balance={"energy": -5.0},
                    leaders=[{"id": "11", "name": "Ruler B", "class": "official", "level": 1}],
                )
            },
            wars=[{"id": "w1", "name": "Border War", "attackers": ["0"], "defenders": ["1"]}],
            trade_deals={"td1": TradeDeal(id="td1", first_country="0", second_country="1")},
        )
        deltas = j.record_snapshot(s2, "0")
        kinds = {d["kind"] for d in deltas}
        for exp in ("war_started", "tech_completed", "tradition_adopted", "perk_chosen", "deficit_flipped", "colony_gained", "relic_gained", "deal_added", "leader_changed"):
            self.assertIn(exp, kinds, f"missing delta {exp} in {kinds}")

        j.record_user_intent("0:Republic", "优先科技飞升，避免主动宣战")
        intents = j.load_user_intents("0:Republic")
        self.assertEqual(len(intents), 1)
        sanitized = sanitize_ai_reply("当前能量 1234，舰队战力 5600，建议保持和平发展。")
        self.assertNotIn("1234", sanitized)
        self.assertNotIn("5600", sanitized)

    def test_event_risk_tiering_and_governor_script_map(self) -> None:
        from stellaris_council.governor import resolve_4x_script_id
        from stellaris_council.knowledge import assess_event_risk

        unk = assess_event_risk({"found": False, "event_id": "mod.999"})
        self.assertEqual(unk["risk_tier"], "high")
        self.assertTrue(unk["requires_approval"])

        danger = assess_event_risk({"found": True, "event_id": "crisis.1", "raw_excerpt": "kill_leader = yes"})
        self.assertEqual(danger["risk_tier"], "high")
        self.assertTrue(danger["requires_approval"])

        self.assertEqual(resolve_4x_script_id("building", "research_lab"), "building_research_lab_1")
        self.assertEqual(resolve_4x_script_id("district", "city"), "district_city")

    def test_native_bridge_p0_p2_rpcs_and_idempotency(self) -> None:
        sock_path = f"/tmp/sc_p0p2_{os.getpid()}.sock"
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)
        stop = threading.Event()
        seen: list[tuple[str, str]] = []

        def loop() -> None:
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                with conn:
                    raw = conn.recv(8192).decode().strip()
                    if not raw:
                        continue
                    req = json.loads(raw)
                    m = req["method"]
                    p = req.get("params", {})
                    if m == "ping":
                        res = {"pid": 777, "mode": "active", "hooked": True, "supported_commands": 73}
                    elif m == "get_live_status":
                        res = {"in_game": True, "paused": True, "speed": 2, "num_players": 1, "game_date": "2214.04.03", "tick": 10, "open_event_count": 1}
                    elif m == "get_active_events":
                        res = {"supported": True, "events": [{"window_id": 1, "kind": "event", "event_key": "demo.1", "title": "T", "options": [{"index": 0, "label": "OK", "enabled": True}]}], "diagnostic": ""}
                    elif m == "select_event_option":
                        seen.append((m, str(p.get("window_id"))))
                        res = {"accepted": True, "window_id": p.get("window_id"), "option_index": p.get("option_index"), "reason": ""}
                    elif m == "dry_run_command":
                        seen.append((m, p.get("command_class", "")))
                        res = {"valid": True, "reason": "", "command": p.get("command_class", "")}
                    elif m == "queue_buildable":
                        seen.append((m, f"{p.get('kind')}:{p.get('key')}"))
                        res = {"accepted": True, "valid": True, "reason": "", "kind": p.get("kind"), "key": p.get("key")}
                    elif m == "post_command":
                        seen.append((m, p.get("command_class", "")))
                        res = {"accepted": True, "command": p.get("command_class", ""), "token": 1}
                    else:
                        res = {"accepted": True}
                    conn.sendall((json.dumps({"id": req["id"], "ok": True, "result": res}) + "\n").encode())

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        try:
            bridge = NativeMacBridge(
                sock_path=Path(sock_path),
                save_path=Path("/tmp/sc_no_such_save.sav"),
                game_dir=Path("/tmp/sc_no_such_game_dir"),
                player_legal_only=True,
            )
            demo = build_demo_state()
            demo.player_id = "0"
            demo.empires["0"] = demo.empires.pop("technocracy")
            demo.empires["0"].stockpiles = {"energy": 5000.0, "minerals": 5000.0}
            bridge._state = demo

            self.assertEqual(bridge.get_active_events()["events"][0]["event_key"], "demo.1")
            self.assertTrue(bridge.dry_run_command("CAddEdictCommand", {"u32_0x1c": 0})["valid"])
            self.assertTrue(bridge.execute(Action(0, "0", "queue_building", planet_id="3", payload={"building": "research_lab", "request_id": "req-dup-1"}, rationale="t", actor="t")).ok)
            # Duplicate request_id must be deduped without re-posting
            dup = bridge.execute(Action(0, "0", "queue_building", planet_id="3", payload={"building": "research_lab", "request_id": "req-dup-1"}, rationale="t", actor="t"))
            self.assertTrue(dup.ok)
            self.assertEqual(seen.count(("queue_buildable", "building:building_research_lab_1")), 1)

            self.assertTrue(bridge.execute(Action(0, "0", "queue_district", planet_id="3", payload={"district": "city"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "enact_decision", planet_id="3", payload={"decision": "decision_planet_luxuries_boost"}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "select_event_option", payload={"window_id": 1, "option_index": 0}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "galcom_support", payload={"resolution_id": 5}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "diplo_respond", payload={"action_id": 7, "accept": True}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "add_claim", payload={"system_id": 9}, rationale="t", actor="t")).ok)
            self.assertTrue(bridge.execute(Action(0, "0", "market_buy", payload={"resource": "minerals", "amount": 50}, rationale="t", actor="t")).ok)

            self.assertIn(("queue_buildable", "district:district_city"), seen)
            self.assertIn(("post_command", "CEnactDecisionCommand"), seen)
            self.assertIn(("select_event_option", "1"), seen)
            self.assertIn(("post_command", "CSupportProposedResolutionCommand"), seen)
            self.assertIn(("post_command", "CDiploActionRespondCommand"), seen)
            self.assertIn(("post_command", "CAddSystemClaimCommand"), seen)
            self.assertIn(("post_command", "CMarketBuyResourceCommand"), seen)
        finally:
            stop.set()
            srv.close()
            if os.path.exists(sock_path):
                os.unlink(sock_path)

    def test_mcp_v030_resources_prompts_and_web_apis_and_hud(self) -> None:
        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_p0p2_mcp_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        store = StateStore(save_path=Path("/tmp/sc_no_such_save.sav"), game_dir=Path("/tmp/sc_no_such_game_dir"), bridge=bridge)

        ro = McpServer(store)
        init = ro.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        self.assertEqual(init["result"]["serverInfo"]["version"], "0.3.0")
        self.assertIn("resources", init["result"]["capabilities"])
        self.assertIn("prompts", init["result"]["capabilities"])
        res_list = ro.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})["result"]["resources"]
        self.assertIn("stellaris://attention", {r["uri"] for r in res_list})
        res_read = ro.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "stellaris://status"}})
        self.assertTrue(res_read["result"]["contents"])
        prompts = ro.handle({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"})["result"]["prompts"]
        self.assertIn("event-triage", {p["name"] for p in prompts})
        p_get = ro.handle({"jsonrpc": "2.0", "id": 5, "method": "prompts/get", "params": {"name": "strategic-briefing"}})
        self.assertTrue(p_get["result"]["messages"])
        self.assertNotIn("queue_buildable", {t["name"] for t in ro.tools})

        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url="", api_key="", model=""))
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            for ep in ("/api/attention", "/api/events/active", "/api/deltas", "/api/galactic_community", "/api/diplomacy", "/api/fleets_wars"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{ep}", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIsInstance(json.loads(resp.read().decode("utf-8")), dict)
        finally:
            server.shutdown()
            server.server_close()

        # Verify macOS floating NSPanel HUD source markers
        mm = (Path(__file__).resolve().parent.parent / "native" / "macos_app" / "StellarisCouncilApp.mm").read_text(encoding="utf-8")
        self.assertIn("NSPanel", mm)
        self.assertIn("NSFloatingWindowLevel", mm)
        self.assertIn("windowMode", mm)
        self.assertIn("__STELLARIS_NATIVE_HUD__", mm)


class GeminiThoughtSigAndOrchWorkbenchTest(unittest.TestCase):
    def test_gemini_thought_signature_roundtrip_and_coalescing(self) -> None:
        captured: list[dict] = []

        class MockGeminiHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                captured.append(payload)
                if len(captured) == 1:
                    resp = {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {"thought": True, "text": "internal hidden thought"},
                                        {
                                            "functionCall": {
                                                "id": "call_1",
                                                "name": "get_live_clock_and_schedule",
                                                "args": {},
                                            },
                                            "thoughtSignature": "sig_abc_123",
                                        },
                                        {
                                            "functionCall": {
                                                "id": "call_2",
                                                "name": "get_resource_and_trade_safety",
                                                "args": {"empire_id": "0"},
                                            },
                                            "thoughtSignature": "sig_def_456",
                                        },
                                    ],
                                }
                            }
                        ]
                    }
                else:
                    resp = {"candidates": [{"content": {"role": "model", "parts": [{"text": "Done!"}]}}]}
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockGeminiHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            gm = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url=f"http://127.0.0.1:{port}", api_key="test-key", model="gemini-2.5-flash"))
            r1 = gm.chat([{"role": "user", "content": "Check status"}])
            self.assertEqual(r1.content, "")  # thinking text excluded
            self.assertEqual(len(r1.tool_calls), 2)
            self.assertEqual(r1.tool_calls[0].thought_signature, "sig_abc_123")
            self.assertEqual(r1.tool_calls[0].provider_call_id, "call_1")
            self.assertIn("_gemini_parts", r1.raw_message)

            # Follow-up echoes exact thoughtSignature & coalesces parallel tool results into ONE user turn
            r2 = gm.chat([
                {"role": "user", "content": "Check status"},
                r1.raw_message,
                {"role": "tool", "tool_call_id": "call_1", "gemini_call_id": "call_1", "name": "get_live_clock_and_schedule", "content": "{}"},
                {"role": "tool", "tool_call_id": "call_2", "gemini_call_id": "call_2", "name": "get_resource_and_trade_safety", "content": "{}"},
            ])
            self.assertEqual(r2.content, "Done!")
            sent_contents = captured[1]["contents"]
            self.assertEqual(sent_contents[1]["role"], "model")
            self.assertEqual(sent_contents[1]["parts"][1]["thoughtSignature"], "sig_abc_123")
            self.assertEqual(sent_contents[2]["role"], "user")
            self.assertEqual(len(sent_contents[2]["parts"]), 2)
            self.assertIn("functionResponse", sent_contents[2]["parts"][0])
            self.assertIn("functionResponse", sent_contents[2]["parts"][1])

            # Legacy unsigned tool call history gets skip_thought_signature_validator fallback
            gm.chat([
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "old_1", "type": "function", "function": {"name": "get_state", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "old_1", "name": "get_state", "content": "{}"},
            ])
            legacy_part = captured[2]["contents"][1]["parts"][0]
            self.assertEqual(legacy_part["thoughtSignature"], "skip_thought_signature_validator")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_openai_strips_gemini_metadata_and_advisor_rolls_back_on_error(self) -> None:
        captured_oa: list[dict] = []

        class MockOAHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                captured_oa.append(json.loads(self.rfile.read(length).decode("utf-8")))
                raw = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockOAHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            oa = LLMClient(LLMConfig(preset="openai", provider="openai_compatible", base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-test", model="gpt-4.1-mini"))
            oa.chat([
                {"role": "user", "content": "Hello"},
                {
                    "role": "assistant",
                    "content": "",
                    "_gemini_parts": [{"text": "secret"}],
                    "tool_calls": [{"id": "c1", "type": "function", "thought_signature": "sig", "gemini_call_id": "g1", "function": {"name": "foo", "arguments": "{}"}}],
                },
                {"role": "tool", "tool_call_id": "c1", "gemini_call_id": "g1", "name": "foo", "content": "{}"},
            ])
            sent = captured_oa[0]["messages"]
            self.assertNotIn("_gemini_parts", sent[1])
            self.assertNotIn("thought_signature", sent[1]["tool_calls"][0])
            self.assertNotIn("gemini_call_id", sent[1]["tool_calls"][0])
            self.assertNotIn("gemini_call_id", sent[2])
        finally:
            httpd.shutdown()
            httpd.server_close()

        # Advisor rolls back trailing user message on LLM exception & POST /api/chat/clear works
        class FailingLLM:
            config = LLMConfig(preset="gemini", provider="gemini", base_url="https://example.invalid", api_key="x", model="gemini-2.5-flash")

            def chat(self, *args, **kwargs):
                raise RuntimeError("boom 400")

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_clear_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = FailingLLM()
        with self.assertRaises(RuntimeError):
            app.strategist.chat_and_act("Trigger failure")
        self.assertEqual(app.strategist.chat_history, [])

        app.strategist.chat_history.append({"role": "user", "content": "keep"})
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t2 = threading.Thread(target=server.serve_forever, daemon=True)
        t2.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat/clear",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])
            self.assertEqual(app.strategist.chat_history, [])
        finally:
            server.shutdown()
            server.server_close()

    def test_orch_workbench_ui_and_bilingual_readmes(self) -> None:
        root = Path(__file__).resolve().parent.parent
        ui_dir = root / "src" / "stellaris_council" / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        css = (ui_dir / "styles.css").read_text(encoding="utf-8").lower()
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        for marker in ("workspaceResizer", "cmdPaletteModal", "orchCanvasLayer", "layoutPresetSelect", "btnClearChat"):
            self.assertIn(marker, html)
        self.assertIn("sc_workbench_v1", app_js)
        self.assertNotIn("#070b14", css)
        self.assertNotIn("#050811", css)
        self.assertNotIn("无身份剧透", html)

        # Validate bilingual README cross-links
        readme_en = (root / "README.md").read_text(encoding="utf-8")
        readme_zh = (root / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("README.zh-CN.md", readme_en)
        self.assertIn("README.md", readme_zh)


class VoiceBriefingAndDualModeTest(unittest.TestCase):
    def test_agenda_progress_percentage_and_spatial_megastructures(self) -> None:
        from stellaris_council.attention import build_attention_snapshot
        from stellaris_council.galaxy import cardinal_direction
        from stellaris_council.projection import compute_agenda_progress_metrics, search_known_systems

        pct, raw, est = compute_agenda_progress_metrics(5948.3, "@base_tradition_agenda_cost", 100.0)
        self.assertEqual(raw, 5948.3)
        self.assertEqual(est, 6000.0)
        self.assertAlmostEqual(pct, 99.1, places=1)
        self.assertLess(pct, 100.0)

        # Percentage inputs <= 100 stay untouched
        self.assertEqual(compute_agenda_progress_metrics(65.0, "", 100.0)[0], 65.0)

        cap = StarSystem(id="s0", name="Sol", x=0.0, y=0.0, owner_id="0", hyperlanes=["s1", "s2"])
        south_rw = StarSystem(
            id="s1",
            name="RingSouth",
            x=0.0,
            y=50.0,
            hyperlanes=["s0", "s2"],
            megastructures=[{"id": "m1", "type": "ring_world_ruined", "label": "废弃的环形世界区段", "owner_id": ""}],
            habitable_planets=[{"id": "p9", "name": "NearOcean", "planet_class": "pc_ocean", "planet_class_label": "海洋星球", "size": 14, "colonized": False, "owner_id": ""}],
        )
        east_fringe = StarSystem(
            id="s2",
            name="EastSecret",
            x=-40.0,  # -X_save == East on screen!
            y=0.0,
            hyperlanes=["s0", "s1"],
            megastructures=[{"id": "m2", "type": "dyson_sphere_ruined", "label": "Dyson", "owner_id": ""}],
            habitable_planets=[{"id": "p8", "name": "HiddenGaia", "planet_class": "pc_gaia", "size": 20, "colonized": False, "owner_id": ""}],
        )
        self.assertEqual(cardinal_direction(south_rw, cap), ("south", "南"))
        self.assertEqual(cardinal_direction(east_fringe, cap), ("east", "东"))

        emp = Empire(
            id="0",
            name="Player",
            persona=Persona("P", "tech", "calm"),
            capital_planet_id="p0",
            planets={"p0": Planet(id="p0", name="Earth", owner_id="0", system_id="s0")},
            visited_systems=["s0", "s1"],
            known_hyperlane_systems=["s0", "s1", "s2"],
            council_agenda={"agenda": "agenda_chart_the_unknown", "progress": 5948.3},
            metrics={"empire_size": 100.0},
        )
        state = GameState(date="2212.07.01", player_id="0", empires={"0": emp}, systems={"s0": cap, "s1": south_rw, "s2": east_fringe})
        masked = apply_fog_of_war(state, "0")

        # sensor_fringe strips megastructures & habitable_planets strictly
        self.assertEqual(masked.systems["s2"].megastructures, [])
        self.assertEqual(masked.systems["s2"].habitable_planets, [])
        self.assertEqual(len(masked.systems["s1"].megastructures), 1)

        # attention.py MUST NOT raise false agenda_ready at 5948.3 raw points (~85% of 7000 fallback)
        att = build_attention_snapshot(masked, bridge=None, knowledge=None, guard=None, empire_id="0")
        self.assertFalse(any(a["id"] == "agenda_ready" for a in att["alerts"]))

        # spatial search supports direction + has_megastructure + uncolonized_only
        rw_hits = search_known_systems(masked, direction="南", has_megastructure=True)
        self.assertEqual([h["id"] for h in rw_hits], ["s1"])
        near_hits = search_known_systems(masked, uncolonized_only=True, near_system_id="s1", max_jumps=1)
        self.assertEqual([h["id"] for h in near_hits], ["s1"])

    def test_strategic_briefing_cache_and_dual_mode_circuit_breaker(self) -> None:
        from stellaris_council.advisor import LIVE_COMMAND_TOOLS, REVIEW_TOOLS
        from stellaris_council.briefing import build_strategic_briefing, clear_briefing_cache
        from stellaris_council.llm_client import LLMResponse, ToolCall

        clear_briefing_cache()
        cap = StarSystem(id="s0", name="Sol", x=0.0, y=0.0, owner_id="0", hyperlanes=["s1"])
        south_rw = StarSystem(
            id="s1",
            name="特雷纳卡",
            x=0.0,
            y=60.0,
            hyperlanes=["s0"],
            megastructures=[{"id": "m1", "type": "ring_world_ruined", "label": "废弃的环形世界区段", "owner_id": ""}],
            habitable_planets=[{"id": "p9", "name": "伊夫洛尔IIIa", "planet_class": "pc_ocean", "planet_class_label": "海洋星球", "size": 13, "colonized": False, "owner_id": ""}],
        )
        emp = Empire(
            id="0",
            name="太平天国",
            persona=Persona("P", "tech", "calm"),
            capital_planet_id="p0",
            planets={"p0": Planet(id="p0", name="地球", owner_id="0", system_id="s0")},
            visited_systems=["s0", "s1"],
            known_hyperlane_systems=["s0", "s1"],
        )
        state = GameState(date="2212.07.01", player_id="0", empires={"0": emp}, systems={"s0": cap, "s1": south_rw})
        masked = apply_fog_of_war(state, "0")

        b1 = build_strategic_briefing(state, masked, "0", lang="zh-CN", session_mode="review")
        b2 = build_strategic_briefing(state, masked, "0", lang="zh-CN", session_mode="review")
        self.assertIs(b1, b2)  # LRU cache hit
        self.assertIn("特雷纳卡", b1["text"])
        self.assertIn("伊夫洛尔IIIa", b1["text"])
        self.assertIn("废弃的环形世界区段", b1["text"])

        # REVIEW_TOOLS excludes live mutation tools
        review_names = {t["name"] for t in REVIEW_TOOLS}
        live_names = {t["name"] for t in LIVE_COMMAND_TOOLS}
        self.assertNotIn("propose_empire_action", review_names)
        self.assertNotIn("run_until", review_names)
        self.assertIn("propose_empire_action", live_names)

        # Circuit breaker + guaranteed tools=None final synthesis
        seen_tools_arg: list[bool] = []

        class LoopingLLM:
            config = LLMConfig(preset="gemini", provider="gemini", base_url="https://example.invalid", api_key="x", model="gemini-2.5-flash")

            def chat(self, messages, tools=None, max_tokens=None):
                seen_tools_arg.append(tools is not None)
                if tools is None:
                    return LLMResponse(content="综合分析完成：建议殖民伊夫洛尔IIIa。")
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(id="t1", name="get_system_detail", arguments={"system_id": "s1"})],
                    raw_message={"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "get_system_detail", "arguments": "{\"system_id\": \"s1\"}"}}]},
                )

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_dual_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        bridge._state = state
        strat = EmpireStrategist(bridge=bridge, llm_client=LoopingLLM(), knowledge=LocalGameKnowledge(Path("/tmp/sc_no_kb")))
        res = strat.chat_and_act("分析南边环世界", max_steps=2)
        self.assertEqual(res["session_mode"], "review")
        self.assertEqual(len(res["tool_traces"]), 1)  # duplicate call deduped!
        self.assertEqual(seen_tools_arg, [True, True, False])  # forced final synthesis with tools=None
        self.assertIn("伊夫洛尔IIIa", res["reply"])

    def test_voice_continuous_app_and_resizable_composer_ui(self) -> None:
        root = Path(__file__).resolve().parent.parent
        mm = (root / "native" / "macos_app" / "StellarisCouncilApp.mm").read_text(encoding="utf-8")
        for sym in ("committedVoiceText", "voiceRotateTimer", "userWantsVoiceRecording", "startRecognitionTaskForGeneration"):
            self.assertIn(sym, mm)

        ui_dir = root / "src" / "stellaris_council" / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        for marker in ("chatInputResizer", "btnVoiceHistory", "voiceHistoryPopover", "sessionModeBadge", "chatModeSelect"):
            self.assertIn(marker, html)
        self.assertIn("sc_voice_history_v1", app_js)
        self.assertIn("voiceBaseText", app_js)

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_brief_http_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/briefing", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("text", data)
                self.assertIn("token_estimate", data)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat/mode",
                data=json.dumps({"chat_mode": "discuss"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(res["session_mode"], "review")
        finally:
            server.shutdown()
            server.server_close()


class StreamingChatAndMarkdownUiTest(unittest.TestCase):
    def test_gemini_sse_streaming_thoughts_and_signature_fallback(self) -> None:
        captured_paths: list[str] = []
        captured_bodies: list[dict] = []

        class MockGeminiStreamHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_paths.append(self.path)
                captured_bodies.append(payload)

                # First call triggers HTTP 400 rejecting thinkingConfig -> client must retry cleanly!
                if len(captured_bodies) == 1:
                    err = json.dumps({"error": {"code": 400, "message": "thinkingConfig is not supported"}}).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()

                if len(captured_bodies) == 2:
                    chunks = [
                        {"candidates": [{"content": {"role": "model", "parts": [{"thought": True, "text": "Step "}]}}]},
                        {"candidates": [{"content": {"role": "model", "parts": [{"thought": True, "text": "one."}]}}]},
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [
                                            {
                                                "functionCall": {"id": "gc_1", "name": "get_system_detail", "args": {"system_id": "s1"}},
                                                "thoughtSignature": "sig_stream_999",
                                            }
                                        ],
                                    }
                                }
                            ]
                        },
                    ]
                else:
                    chunks = [
                        {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hello "}]}}]},
                        {"candidates": [{"content": {"role": "model", "parts": [{"text": "**World**!"}]}}]},
                    ]
                for ch in chunks:
                    self.wfile.write(f"data: {json.dumps(ch)}\n\n".encode("utf-8"))
                    self.wfile.flush()

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockGeminiStreamHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            gm = LLMClient(LLMConfig(preset="gemini", provider="gemini", base_url=f"http://127.0.0.1:{port}", api_key="k", model="gemini-4-hydrogen"))
            events1 = list(gm.chat_stream([{"role": "user", "content": "Check"}]))
            self.assertIn("streamGenerateContent?alt=sse", captured_paths[0])
            self.assertIn("thinkingConfig", captured_bodies[0].get("generationConfig", {}))
            self.assertNotIn("thinkingConfig", captured_bodies[1].get("generationConfig", {}))

            thinks = "".join(e["text"] for e in events1 if e["type"] == "thinking_delta")
            self.assertEqual(thinks, "Step one.")
            r1 = events1[-1]["response"]
            self.assertEqual(r1.content, "")
            self.assertEqual(r1.thinking, "Step one.")
            self.assertEqual(r1.tool_calls[0].thought_signature, "sig_stream_999")
            # Raw thought parts merged cleanly without corrupting functionCall signature part
            self.assertEqual(len(r1.raw_message["_gemini_parts"]), 2)
            self.assertEqual(r1.raw_message["_gemini_parts"][1]["thoughtSignature"], "sig_stream_999")

            events2 = list(gm.chat_stream([
                {"role": "user", "content": "Check"},
                r1.raw_message,
                {"role": "tool", "tool_call_id": "gc_1", "gemini_call_id": "gc_1", "name": "get_system_detail", "content": "{}"},
            ]))
            # Token stream MUST join with "" (NOT "\n")!
            self.assertEqual(events2[-1]["response"].content, "Hello **World**!")
            # Verbatim thoughtSignature replayed on turn 2
            self.assertEqual(captured_bodies[2]["contents"][1]["parts"][1]["thoughtSignature"], "sig_stream_999")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_openai_deepseek_ollama_sse_stream_reasoning_think_and_tool_calls(self) -> None:
        class MockOAStreamHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102
                return

            def do_POST(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()
                frames = [
                    {"choices": [{"delta": {"reasoning_content": "Deep "}}]},
                    {"choices": [{"delta": {"reasoning_content": "check. "}}]},
                    {"choices": [{"delta": {"content": "<thi"}}]},
                    {"choices": [{"delta": {"content": "nk>inner</th"}}]},
                    {"choices": [{"delta": {"content": "ink>Answer!"}}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "tc_1", "function": {"name": "search_known_", "arguments": '{"dir'}}]}}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "systems", "arguments": 'ection":"南"}'}}]}}]},
                ]
                for f in frames:
                    self.wfile.write(f"data: {json.dumps(f)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockOAStreamHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            oa = LLMClient(LLMConfig(preset="deepseek", provider="openai_compatible", base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-x", model="deepseek-reasoner"))
            events = list(oa.chat_stream([{"role": "user", "content": "Go"}]))
            thinks = "".join(e["text"] for e in events if e["type"] == "thinking_delta")
            contents = "".join(e["text"] for e in events if e["type"] == "content_delta")
            self.assertEqual(thinks, "Deep check. inner")
            self.assertEqual(contents, "Answer!")
            resp = events[-1]["response"]
            self.assertEqual(resp.raw_message["reasoning_content"], "Deep check. inner")
            self.assertEqual(len(resp.tool_calls), 1)
            self.assertEqual(resp.tool_calls[0].name, "search_known_systems")
            self.assertEqual(resp.tool_calls[0].arguments, {"direction": "南"})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_sse_endpoint_regenerate_truncate_and_markdown_ui(self) -> None:
        import subprocess
        from stellaris_council.llm_client import LLMResponse, ToolCall

        class StreamingMockLLM:
            config = LLMConfig(preset="gemini", provider="gemini", base_url="https://example.invalid", api_key="k", model="gemini-4-hydrogen")

            def __init__(self) -> None:
                self.turn = 0

            def chat_stream(self, messages, tools=None, max_tokens=None):
                self.turn += 1
                if self.turn == 1:
                    yield {"type": "thinking_delta", "text": "Checking southern systems"}
                    resp = LLMResponse(
                        content="",
                        thinking="Checking southern systems",
                        tool_calls=[ToolCall(id="t1", name="search_known_systems", arguments={"direction": "南"})],
                        raw_message={"role": "assistant", "content": ""},
                    )
                    yield {"type": "response", "response": resp}
                else:
                    yield {"type": "thinking_delta", "text": "Composing reply"}
                    yield {"type": "content_delta", "text": "## 局势报告\n\n一切稳健。"}
                    yield {
                        "type": "response",
                        "response": LLMResponse(content="## 局势报告\n\n一切稳健。", thinking="Composing reply"),
                    }

        bridge = NativeMacBridge(
            sock_path=Path(f"/tmp/sc_sse_{os.getpid()}.sock"),
            save_path=Path("/tmp/sc_no_such_save.sav"),
            game_dir=Path("/tmp/sc_no_such_game_dir"),
        )
        demo = build_demo_state()
        demo.player_id = "technocracy"
        bridge._state = demo
        app = ConsoleApp(bridge=bridge)
        app.strategist.llm_client = StreamingMockLLM()
        server = create_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def read_sse(payload: dict) -> list[tuple[str, dict]]:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/chat/stream",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                out: list[tuple[str, dict]] = []
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                    raw = resp.read().decode("utf-8")
                for block in raw.split("\n\n"):
                    ev_name = ""
                    data_str = ""
                    for line in block.splitlines():
                        if line.startswith("event:"):
                            ev_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_str = line[5:].strip()
                    if ev_name and data_str:
                        out.append((ev_name, json.loads(data_str)))
                return out

            # Empty non-regenerate rejected with 400 before SSE headers
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat/stream",
                data=json.dumps({"message": ""}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)

            evs = read_sse({"message": "看看南边"})
            names = [e[0] for e in evs]
            for req_ev in ("meta", "thinking_delta", "tool_start", "tool_end", "answer_delta", "done"):
                self.assertIn(req_ev, names, f"missing {req_ev} in {names}")
            self.assertEqual(len(app.strategist.chat_history), 2)

            # Regenerate replaces trailing assistant reply without duplicating user message
            evs_r = read_sse({"regenerate": True})
            self.assertEqual(evs_r[-1][0], "done")
            self.assertEqual(len(app.strategist.chat_history), 2)

            # Edit-and-resend truncates from user turn 0 cleanly
            evs_t = read_sse({"message": "改问北边", "truncate_to_user_turn": 0})
            self.assertEqual(evs_t[-1][0], "done")
            self.assertEqual(len(app.strategist.chat_history), 2)
            self.assertEqual(app.strategist.chat_history[0]["content"], "改问北边")

            # Verify /markdown.js asset route
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/markdown.js", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("scRenderMarkdown", resp.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()

        # CSS & HTML markers + zero dark hex
        ui_dir = Path(__file__).resolve().parent.parent / "src" / "stellaris_council" / "ui"
        css = (ui_dir / "styles.css").read_text(encoding="utf-8")
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("#070b14", css.lower())
        self.assertNotIn("#050811", css.lower())
        for sel in (".msg-ai", ".msg-user-wrap", ".thinking-block", ".think-spinner", ".md-body", ".btn-stop", ".chat-scroll-btn"):
            self.assertIn(sel, css)
        self.assertIn("btnChatScrollBottom", html)
        self.assertIn("/markdown.js", html)

        # Functional Markdown + XSS + unclosed streaming fence test via macOS jsc
        jsc_bin = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
        if jsc_bin.is_file():
            md_js = (ui_dir / "markdown.js").read_text(encoding="utf-8")
            probe = (
                "var window = {};\n"
                + md_js
                + "\n"
                + 'var h = window.scRenderMarkdown("## 标题\\n\\n| 列A | 列B |\\n|---|---|\\n| `tech_mega_engineering` | **OK** |\\n\\n```python\\nprint(1)\\n```\\n\\n<script>alert(1)</script> [bad](javascript:alert(1)) [ok](https://example.com)");\n'
                + 'if (h.indexOf("<h2") === -1) throw new Error("missing h2");\n'
                + 'if (h.indexOf("<table") === -1) throw new Error("missing table");\n'
                + 'if (h.indexOf("<em>mega</em>") !== -1) throw new Error("snake_case mangled");\n'
                + 'if (h.indexOf("md-code-copy") === -1) throw new Error("missing code copy");\n'
                + 'if (h.indexOf("<script>") !== -1) throw new Error("xss script leaked");\n'
                + 'if (h.indexOf("javascript:") !== -1) throw new Error("xss href leaked");\n'
                + 'if (h.indexOf("https://example.com") === -1) throw new Error("safe link missing");\n'
                + 'var hs = window.scRenderMarkdown("```json\\n{\\"a\\":1}", { isStreaming: true });\n'
                + 'if (hs.indexOf("md-code-block") === -1) throw new Error("unclosed fence failed");\n'
                + 'print("MD_OK");\n'
            )
            res = subprocess.run([str(jsc_bin), "-e", probe], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertIn("MD_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
