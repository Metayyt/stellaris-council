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
        self.assertNotIn("#070b14", css)
        self.assertNotIn("#050811", css)
        for tab_id in ("tab-launcher", "tab-schedule", "tab-map", "tab-economy", "tab-governance", "tab-events", "tab-ai"):
            idx = html.find(f'id="{tab_id}"')
            self.assertNotEqual(idx, -1, f"missing {tab_id}")
            snippet = html[idx : idx + 600]
            self.assertIn("voice-bar", snippet, f"missing voice-bar in {tab_id}")
        self.assertIn('id="btnMicChat"', html)
        self.assertIn('id="btnMicDoctrine"', html)


if __name__ == "__main__":
    unittest.main()
