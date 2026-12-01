#!/usr/bin/env python3
"""Unit tests for headless single-state Bounty Steal, Hero Battlefield top-5 gear equip/restore,
Season APS_Season name matching, and Intercity Trade Trucks cross-state raiding."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _load_module(name: str, rel_path: str) -> Any:
    path = PROJECT_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ba = _load_module("bot_actions_bounty_breakout_test", "tools/bot actions.py")


class _PersistentLuaBridge:
    """Persistent lupa LuaRuntime that faithfully mimics client_discovery.frida_eval_lua."""

    def __init__(self, init_lua: str = "") -> None:
        from lupa import LuaRuntime

        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.calls: list[str] = []
        if init_lua:
            self.lua.execute(init_lua)

    def _xlua_loaded(self, pid: int) -> bool:
        return True

    def frida_eval_lua(self, pid: int, code: str, timeout: float = 8.0) -> tuple[bool, str]:
        self.calls.append(code)
        try:
            res = self.lua.execute(code)
            return True, "" if res is None else str(res)
        except Exception as exc:
            return False, f"lua_error: {exc}"


class TestBountyStealAndBreakout(unittest.TestCase):
    """Lupa-backed behavioral tests for Bounty Steal, Hero Battlefield gear, Season matching, and Trucks."""

    # ------------------------------------------------------------------
    # R1: Headless Single-State Bounty Steal
    # ------------------------------------------------------------------
    def _make_bounty_env(self) -> str:
        return r"""
        _G.__calls = {
          cross = {},
          back = 0,
          lookat = 0,
          view_reqs = 0,
          steals = {},
          home_added = 0,
        }
        _G._MasterToggles = { masterEnabled = true }
        _G.TileCountX = 256
        _G.TileCountY = 360
        _G.ItemColor = { BLUE = 2, PURPLE = 3, ORANGE = 4 }
        _G.WorldPointType = { HERO_DISPATCH = 22 }
        _G.MsgDefines = { DispatchSteal = "dispatch.steal" }
        _G.LuaEntry = {
          Player = {
            GetUid = function() return "self_uid_1" end,
            GetSelfServerId = function() return 702 end,
            GetCurServerId = function() return _G.__curSid or 702 end,
            serverId = 702,
          }
        }
        _G.__curSid = 702
        _G.SceneManager = {
          World = {
            tileCountX = 256,
            tileCountY = 360,
            Lookat = function() _G.__calls.lookat = _G.__calls.lookat + 1 end,
          }
        }
        _G.CrossServerUtil = {
          OnCrossServer = function(sid, mode)
            table.insert(_G.__calls.cross, { sid = sid, mode = mode })
            _G.__curSid = sid
            _G.__emittedForSid = nil
          end,
          OnBackSelfServer = function()
            _G.__calls.back = _G.__calls.back + 1
            _G.__curSid = 702
          end,
        }
        _G.SFSNetwork = {
          SendMessage = function(msg, uuid, sid)
            if msg == "dispatch.steal" then
              table.insert(_G.__calls.steals, { uuid = tostring(uuid), sid = tonumber(sid) })
            end
          end,
        }
        local wpm = {
          isInit = true,
          aoiReconcileEnabled = true,
          allViewPoints = {
            [1001] = { pointId = 1001, pointType = 1, serverId = 702 },
          },
          AddPointInfo = function(self, pInfo)
            _G.__calls.home_added = _G.__calls.home_added + 1
            if type(pInfo) == "table" and pInfo.pointId then
              self.allViewPoints[pInfo.pointId] = pInfo
            end
          end,
          AddDesertInfo = function(self, pInfo)
            _G.__calls.home_added = _G.__calls.home_added + 1
          end,
          GetPointInfo = function(self, pid)
            return self.allViewPoints[pid]
          end,
          DoSendViewRequest = function(self, x, y, flag, sid)
            _G.__calls.view_reqs = _G.__calls.view_reqs + 1
            -- Feed foreign type-22 bounties once per crossed state through AddPointInfo to test hook isolation
            if _G.__emittedForSid ~= sid then
              _G.__emittedForSid = sid
              self:AddPointInfo({
                pointId = 50001,
                pointType = 22,
                serverId = sid,
                dispatchMission = { uuid = "bounty_lv6_gold", ownerUid = "other_1", serverId = sid, color = 4, level = 6, stealUids = {} },
              })
              self:AddPointInfo({
                pointId = 50002,
                pointType = 22,
                serverId = sid,
                dispatchMission = { uuid = "bounty_lv5_gold", ownerUid = "other_2", serverId = sid, color = 4, level = 5, stealUids = {} },
              })
              self:AddPointInfo({
                pointId = 50003,
                pointType = 22,
                serverId = sid,
                dispatchMission = { uuid = "bounty_lv3_purple", ownerUid = "other_3", serverId = sid, color = 3, level = 3, stealUids = {} },
              })
            end
          end,
          ParseServerDataAsync = function(self) end,
        }
        _G.DataCenter = {
          WorldPointManager = wpm,
          ActDispatchTaskDataManager = {
            matchServers = { [702] = true, [705] = true, [709] = true },
            GetDispatchSetting = function(self, key) return 5 end,
            GetTodayStealNum = function(self) return 0 end,
          },
        }
        """

    def test_bounty_steal_single_state_headless_dry_and_live(self) -> None:
        bridge = _PersistentLuaBridge(self._make_bounty_env())
        ba._BOUNTY_STEAL_LAST_SID.clear()

        with patch.object(ba, "ensure_world_scene", return_value={"ok": True}), \
             patch.object(ba, "invalidate_world_scene_cache", return_value=None), \
             patch.object(ba.time, "sleep", return_value=None):
            # Dry run 1: picks first foreign state (705), 0 Lookat, 0 steals, 0 home bleed
            res_dry = ba.run_bounty_steal(
                bridge, 1001, {}, {"bounty_steal": {"cross_state_only": True, "only_golden": True, "min_level": 5}},
                dry_run=True,
            )
            self.assertTrue(res_dry.get("ok"))
            self.assertEqual(res_dry.get("target_server"), 705)
            self.assertEqual(len(res_dry.get("stolen") or []), 0)
            self.assertEqual(len(res_dry.get("candidates") or []), 2)
            # Ranked highest level first (Lv6 before Lv5)
            self.assertEqual(res_dry["candidates"][0]["uuid"], "bounty_lv6_gold")
            self.assertEqual(res_dry["candidates"][1]["uuid"], "bounty_lv5_gold")

            # Verify zero camera Lookat, single cross, clean return, zero home allViewPoints bleed, masterEnabled restored
            self.assertEqual(int(bridge.lua.eval("_G.__calls.lookat")), 0)
            self.assertEqual(int(bridge.lua.eval("#_G.__calls.cross")), 1)
            self.assertEqual(int(bridge.lua.eval("_G.__calls.back")), 1)
            self.assertEqual(int(bridge.lua.eval("_G.__calls.home_added")), 0)
            self.assertEqual(int(bridge.lua.eval("#_G.__calls.steals")), 0)
            self.assertTrue(bool(bridge.lua.eval("_G._MasterToggles.masterEnabled")))
            self.assertTrue(bool(bridge.lua.eval("DataCenter.WorldPointManager.aoiReconcileEnabled")))
            self.assertIsNone(bridge.lua.eval("DataCenter.WorldPointManager.allViewPoints[50001]"))
            self.assertIsNotNone(bridge.lua.eval("DataCenter.WorldPointManager.allViewPoints[1001]"))

            # Live run 2: rotates to next foreign state (709), sends DispatchSteal for both Lv6 & Lv5
            res_live = ba.run_bounty_steal(
                bridge, 1001, {}, {"bounty_steal": {"cross_state_only": True, "only_golden": True, "min_level": 5}},
                dry_run=False,
            )
            self.assertTrue(res_live.get("ok"))
            self.assertEqual(res_live.get("target_server"), 709)
            self.assertEqual(len(res_live.get("stolen") or []), 2)
            self.assertEqual(int(bridge.lua.eval("#_G.__calls.steals")), 2)
            self.assertEqual(str(bridge.lua.eval("_G.__calls.steals[1].uuid")), "bounty_lv6_gold")
            self.assertEqual(int(bridge.lua.eval("_G.__calls.steals[1].sid")), 709)
            self.assertEqual(int(bridge.lua.eval("_G.__calls.lookat")), 0)
            self.assertEqual(int(bridge.lua.eval("_G.__calls.back")), 2)
            self.assertTrue(bool(bridge.lua.eval("_G._MasterToggles.masterEnabled")))

    def test_bounty_steal_restores_hooks_on_exception(self) -> None:
        bridge = _PersistentLuaBridge(self._make_bounty_env())
        ba._BOUNTY_STEAL_LAST_SID.clear()

        orig_eval = ba._eval_json
        call_counter = {"n": 0}

        def flaky_eval(cd: Any, pid: int, code: str, timeout: float = 8.0) -> dict[str, Any]:
            call_counter["n"] += 1
            if call_counter["n"] == 3:
                raise RuntimeError("injected_sweep_failure")
            return orig_eval(cd, pid, code, timeout=timeout)

        with patch.object(ba, "ensure_world_scene", return_value={"ok": True}), \
             patch.object(ba, "invalidate_world_scene_cache", return_value=None), \
             patch.object(ba, "_eval_json", side_effect=flaky_eval), \
             patch.object(ba.time, "sleep", return_value=None):
            with self.assertRaises(RuntimeError):
                ba.run_bounty_steal(bridge, 1002, {}, {"bounty_steal": {"cross_state_only": True}}, dry_run=True)

        # Even after exception mid-sweep, finally must have returned home and restored masterEnabled + hooks
        self.assertEqual(int(bridge.lua.eval("_G.__calls.back")), 1)
        self.assertTrue(bool(bridge.lua.eval("_G._MasterToggles.masterEnabled")))
        self.assertTrue(bool(bridge.lua.eval("DataCenter.WorldPointManager.aoiReconcileEnabled")))

    # ------------------------------------------------------------------
    # R2: Hero Battlefield Top-5 Weapons & Armors Auto-Equip + Exact Restore
    # ------------------------------------------------------------------
    def _make_hero_battlefield_env(self, f1_marching: bool = False, f4_marching: bool = True, camp2_hero_marching: bool = False) -> str:
        f1_state = 1 if f1_marching else 0
        f1_march = "'m1'" if f1_marching else "''"
        f4_state = 1 if f4_marching else 0
        f4_march = "'m4'" if f4_marching else "''"
        c2_in_f4 = "'u_201'" if camp2_hero_marching else "'u_401'"
        return f"""
        _G.__eq_log = {{ uninstalls = {{}}, installs = {{}} }}
        _G.MsgDefines = {{
          HeroEquipUninstall = "hero.equip.uninstall",
          HeroEquipInstall = "hero.equip.install",
        }}
        _G.HeroUtils = {{
          GetHeroPower = function(h) return tonumber(h and h.power or 0) or 0 end,
        }}
        local heroes = {{
          -- Camp 1 (F1 idle heroes)
          {{ uuid = "u_101", heroId = 101, camp = 1, power = 500000 }},
          {{ uuid = "u_102", heroId = 102, camp = 1, power = 480000 }},
          {{ uuid = "u_103", heroId = 103, camp = 1, power = 460000 }},
          {{ uuid = "u_104", heroId = 104, camp = 1, power = 440000 }},
          {{ uuid = "u_105", heroId = 105, camp = 1, power = 420000 }},
          -- Camp 2 (Hero Battlefield target camp)
          {{ uuid = "u_201", heroId = 201, camp = 2, power = 350000 }},
          {{ uuid = "u_202", heroId = 202, camp = 2, power = 340000 }},
          {{ uuid = "u_203", heroId = 203, camp = 2, power = 330000 }},
          {{ uuid = "u_204", heroId = 204, camp = 2, power = 320000 }},
          {{ uuid = "u_205", heroId = 205, camp = 2, power = 310000 }},
          -- F4 marching hero (should NOT lock F1, and its gear must NEVER be stolen)
          {{ uuid = "u_401", heroId = 401, camp = 3, power = 290000 }},
        }}
        local byUuid = {{}}
        for _, h in ipairs(heroes) do byUuid[h.uuid] = h end

        -- Out-of-order ArmyFormationList (F4 at key 1, F1 at key 4 - exact live Heinzy layout!)
        local formList = {{
          [1] = {{ index = 4, uuid = "f4_uuid", state = {f4_state}, marchUuid = {f4_march}, heroes = {{ [{c2_in_f4}] = 1 }} }},
          [4] = {{ index = 1, uuid = "f1_uuid", state = {f1_state}, marchUuid = {f1_march}, heroes = {{ ["u_101"] = 1, ["u_102"] = 2, ["u_103"] = 3, ["u_104"] = 4, ["u_105"] = 5 }} }},
        }}

        -- Equipment:
        -- Top 5 weapons (slots 1,2) & armors (slots 3,4) currently on F1 heroes (101..105),
        -- plus 1 ultra-high piece on marching F4 hero 401 (must be excluded!),
        -- plus 1 unequipped strong piece (heroId=0) that must be equipped and then returned to 0,
        -- plus weak starter pieces on Camp 2 heroes 201..205 that must be displaced and restored!
        local allEquip = {{}}
        local function addEq(uuid, slot, owner, power)
          allEquip[uuid] = {{ uuid = uuid, slot = slot, heroId = owner, _equipPower = power, promote = 5, level = 50 }}
        end
        for s = 1, 4 do
          -- Marching hero 401 holds a 999999 piece -> must NOT be touched while F4 marches
          addEq(9000 + s, s, 401, 999999)
          -- Top 5 eligible pieces per slot: 4 on F1 heroes 101..104, 1 unequipped in bag (owner=0)
          addEq(1000 + s * 10 + 1, s, 101, 600000)
          addEq(1000 + s * 10 + 2, s, 102, 550000)
          addEq(1000 + s * 10 + 3, s, 103, 500000)
          addEq(1000 + s * 10 + 4, s, 104, 450000)
          addEq(1000 + s * 10 + 5, s, 0,   400000)
          -- Weak gear worn by Camp 2 heroes 201..205
          for idx = 1, 5 do
            addEq(2000 + s * 10 + idx, s, 200 + idx, 50000 + idx * 100)
          end
        end

        local hem = {{
          allEquip = allEquip,
          GetEquipByUuid = function(self, u) return self.allEquip[tonumber(u)] end,
          HeroEquipUninstall = function(self, hid, arr)
            assert(type(arr) == "table" and #arr > 0, "empty uninstall array forbidden")
            local copy = {{}}
            for _, u in ipairs(arr) do
              local eq = self.allEquip[tonumber(u)]
              assert(eq and eq.heroId == tonumber(hid), "uninstall owner mismatch")
              eq.heroId = 0
              table.insert(copy, tonumber(u))
            end
            table.insert(_G.__eq_log.uninstalls, {{ hid = tonumber(hid), uuids = copy }})
          end,
          HeroEquipInstall = function(self, hid, arr)
            assert(type(arr) == "table" and #arr > 0, "empty install array forbidden")
            local copy = {{}}
            for _, u in ipairs(arr) do
              local eq = self.allEquip[tonumber(u)]
              assert(eq and eq.heroId == 0, "install requires unequipped piece")
              eq.heroId = tonumber(hid)
              table.insert(copy, tonumber(u))
            end
            table.insert(_G.__eq_log.installs, {{ hid = tonumber(hid), uuids = copy }})
          end,
        }}

        _G.DataCenter = {{
          HeroDataManager = {{
            GetAllHeroList = function(self) return heroes end,
            GetHeroByUuid = function(self, u) return byUuid[tostring(u)] end,
          }},
          ArmyFormationDataManager = {{
            ArmyFormationList = formList,
            GetArmyFormationList = function(self) return formList end,
            GetInMarchArmyFormationUuids = function(self)
              local r = {{}}
              if {str(f4_marching).lower()} then table.insert(r, "f4_uuid") end
              if {str(f1_marching).lower()} then table.insert(r, "f1_uuid") end
              return r
            end,
          }},
          HeroEquipManager = hem,
          LandingOperationsDataManager = {{
            data = {{}},
            IsOpen = function() return true end,
          }},
        }}
        """

    def test_hero_battlefield_f4_marching_does_not_lock_f1_and_top5_equip_restore_exact(self) -> None:
        bridge = _PersistentLuaBridge(self._make_hero_battlefield_env(f1_marching=False, f4_marching=True))

        with patch.object(ba.time, "sleep", return_value=None):
            snap = ba.snapshot_formations_and_gear(bridge, 2001)
            self.assertTrue(snap.get("ok"))
            # CRITICAL regression: F4 marching at ArmyFormationList[1] must NOT falsely lock F1!
            self.assertFalse(snap.get("f1_locked"))
            self.assertIn("401", snap.get("marching_hero_ids") or {})
            self.assertNotIn("101", snap.get("marching_hero_ids") or {})
            orig_owners = dict(snap.get("by_equip") or {})
            self.assertEqual(len(orig_owners), 44)  # 4 slots * (1 marching + 5 top + 5 camp2)

            # Equip top 5 weapons (1,2) & armors (3,4) onto Camp 2 heroes (201..205)
            eq_res = ba._equip_breakout_gear_for_camp(bridge, 2001, camp=2, prefill=True)
            self.assertTrue(eq_res.get("ok"))
            self.assertFalse(eq_res.get("skipped"))
            self.assertEqual(eq_res.get("target_hero_ids"), [201, 202, 203, 204, 205])
            self.assertEqual(eq_res.get("weapon_slots_planned"), 10)  # 5 heroes * 2 weapon slots
            self.assertEqual(eq_res.get("armor_slots_planned"), 10)   # 5 heroes * 2 armor slots
            self.assertEqual(eq_res.get("installed_count"), 20)
            self.assertEqual(eq_res.get("errors"), [])

            # Verify hero 201 (strongest) got rank-1 weapon & armor (1011, 1021, 1031, 1041),
            # hero 205 got rank-5 (1015..1045, previously unequipped),
            # and marching F4 hero 401's 9001..9004 were NEVER touched!
            for s in (1, 2, 3, 4):
                self.assertEqual(int(bridge.lua.eval(f"DataCenter.HeroEquipManager.allEquip[{1000 + s * 10 + 1}].heroId")), 201)
                self.assertEqual(int(bridge.lua.eval(f"DataCenter.HeroEquipManager.allEquip[{1000 + s * 10 + 5}].heroId")), 205)
                self.assertEqual(int(bridge.lua.eval(f"DataCenter.HeroEquipManager.allEquip[{9000 + s}].heroId")), 401)

            # Restore back to exact original owners
            rest_res = ba.restore_formations_and_gear(bridge, 2001)
            self.assertTrue(rest_res.get("ok"))
            self.assertTrue(rest_res.get("verified_exact"))
            self.assertEqual(rest_res.get("mismatch_count"), 0)
            self.assertEqual(rest_res.get("errors"), [])

            # Verify EVERY SINGLE PIECE (all 44, including originally-unequipped 1015..1045 -> 0) returned identically!
            for eq_uuid_str, orig_hid in orig_owners.items():
                cur_hid = int(bridge.lua.eval(f"DataCenter.HeroEquipManager.allEquip[{int(eq_uuid_str)}].heroId"))
                self.assertEqual(cur_hid, int(orig_hid), f"Equipment {eq_uuid_str} owner mismatch after restore")

    def test_hero_battlefield_march_guard_blocks_f1_or_target_hero_marching(self) -> None:
        # Case A: F1 marching -> 0 packets sent
        b_f1 = _PersistentLuaBridge(self._make_hero_battlefield_env(f1_marching=True, f4_marching=False))
        with patch.object(ba.time, "sleep", return_value=None):
            snap = ba.snapshot_formations_and_gear(b_f1, 2002)
            self.assertTrue(snap.get("f1_locked"))
            eq = ba._equip_breakout_gear_for_camp(b_f1, 2002, camp=2, prefill=True)
            self.assertTrue(eq.get("skipped"))
            self.assertEqual(eq.get("reason"), "f1_marching")
            self.assertEqual(int(b_f1.lua.eval("#_G.__eq_log.uninstalls")), 0)
            self.assertEqual(int(b_f1.lua.eval("#_G.__eq_log.installs")), 0)

        # Case B: Camp 2 hero 201 is marching in F4 -> 0 packets sent
        b_c2 = _PersistentLuaBridge(self._make_hero_battlefield_env(f1_marching=False, f4_marching=True, camp2_hero_marching=True))
        with patch.object(ba.time, "sleep", return_value=None):
            snap2 = ba.snapshot_formations_and_gear(b_c2, 2003)
            self.assertFalse(snap2.get("f1_locked"))
            eq2 = ba._equip_breakout_gear_for_camp(b_c2, 2003, camp=2, prefill=True)
            self.assertTrue(eq2.get("skipped"))
            self.assertEqual(eq2.get("reason"), "target_hero_marching")
            self.assertEqual(int(b_c2.lua.eval("#_G.__eq_log.uninstalls")), 0)
            self.assertEqual(int(b_c2.lua.eval("#_G.__eq_log.installs")), 0)

    # ------------------------------------------------------------------
    # R3: Season Name Matching (APS_Season localized title)
    # ------------------------------------------------------------------
    def test_season_name_matching_dinosaur_origin_season3(self) -> None:
        env = r"""
        _G.TableName = { APS_Season = "APS_Season" }
        _G.LocalController = {
          instance = function()
            return {
              getTable = function(self, tblName)
                if tblName == "APS_Season" then
                  return {
                    index = { season = 2, title = 20 },
                    data = {
                      [4] = { [1] = 4, [2] = 3, [20] = 912435 },
                    },
                  }
                end
                return nil
              end,
            }
          end,
        }
        _G.Localization = {
          GetString = function(self, key)
            if tostring(key) == "912435" then return "Dinosaur \xc2\xb7 Origin" end
            return tostring(key)
          end,
        }
        _G.LuaEntry = {
          Player = {
            GetCurServerId = function() return 702 end,
            serverId = 702,
          }
        }
        _G.DataCenter = {
          SeasonDataManager = {
            season = 2,
            GetSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            GetConfigSeason = function() return 2 end,
            GetSeasonConfigId = function() return 4 end,
            GetSeasonShowName = function() return "" end,
            IsUsingSeasonAsset = function() return true end,
          },
          AccountManager = { curServerId = 702 },
        }
        """
        bridge = _PersistentLuaBridge(env)
        res = ba.inspect_seasonal_state(bridge, 3001)
        self.assertTrue(res.get("ok"))
        prof = res.get("season_profile") or {}
        core = res.get("season_core") or {}
        self.assertEqual(prof.get("badge_text"), "Season 3: Dinosaur Origin")
        self.assertEqual(prof.get("theme_key"), "dinosaur_origin")
        self.assertEqual(prof.get("season_int"), 3)
        self.assertEqual(core.get("season_name_source"), "aps_season_title")
        self.assertIn("Dinosaur", str(core.get("season_show_name") or ""))

    # ------------------------------------------------------------------
    # R4: Intercity Trade Trucks Cross-State Plunder + Refresh Loop
    # ------------------------------------------------------------------
    def test_trucks_cross_state_q5_sort_and_refresh_attack(self) -> None:
        env = r"""
        _G.__truck_log = { attacks = {}, refreshes = 0 }
        _G.LuaEntry = {
          Player = {
            GetCurServerId = function() return 702 end,
            serverId = 702,
            gold = 5000,
          }
        }
        local hero1 = { uuid = "h1", heroId = 101 }
        _G.MarchUtil = {
          GetFormationPower = function(hMap, solStr, idx)
            if type(hMap) == "table" and hMap["h1"] and type(solStr) == "table" and solStr["1001"] then
              return 134000000
            end
            return 0
          end,
        }
        local page = 1
        local page1 = {
          { uuid = "same_state", serverId = 702, quality = 5, power = 10000000, hasReward = true },
          { uuid = "no_reward", serverId = 705, quality = 5, power = 10000000, hasReward = false },
          { uuid = "q3_weak", serverId = 705, quality = 3, power = 12000000, hasReward = true },
          { uuid = "q5_gold", serverId = 705, quality = 5, power = 40000000, hasReward = true },
        }
        local page2 = {
          { uuid = "q5_page2", serverId = 709, quality = 5, power = 35000000, hasReward = true },
        }
        local form1 = { index = 1, uuid = "f1", heroes = { ["h1"] = 1 }, totalSoldierNum = 10000 }
        _G.DataCenter = {
          HeroDataManager = { GetHeroByUuid = function(self, u) return u == "h1" and hero1 or nil end },
          ArmyManager = { GetSelfMaxPowerSoldier = function() return { armyId = 1001 } end },
          ArmyFormationDataManager = {
            GetOneArmyInfoByIndex = function(self, idx) return idx == 1 and form1 or nil end,
            GetCurSoldierNum = function() return 10000 end,
          },
          ItemData = { GetItemCount = function() return 0 end },
          LWTrainDataManager = {
            SetFilterLocalServer = function() end,
            TryGetTrainList = function(self, force)
              _G.__truck_log.refreshes = _G.__truck_log.refreshes + 1
              -- Call 1 is the initial prefetch before scanning page 1; call 2+ switches to page 2
              if _G.__truck_log.refreshes >= 2 then page = 2 end
            end,
            GetEnemyTruckList = function() return page == 1 and page1 or page2 end,
          },
          LWMyStationDataManager = {
            GetMyTrains = function() return {} end,
            GetMySpareTrains = function() return {} end,
            GetDepartureCount = function() return 4, 4 end,
            GetRobCount = function() return #_G.__truck_log.attacks end,
            GetDefenceFormationByIndex = function(self, idx) return idx == 1 and form1 or nil end,
            GetMaxBattlePowerFreeAttackFormation = function() return form1 end,
            TryAttackTrain = function(self, uuid, sid, form, power, armyId)
              table.insert(_G.__truck_log.attacks, { uuid = tostring(uuid), sid = tonumber(sid), power = tonumber(power) })
            end,
          },
        }
        """
        bridge = _PersistentLuaBridge(env)
        with patch.object(ba.time, "sleep", return_value=None):
            res = ba.run_trucks(
                bridge,
                4001,
                {},
                {
                    "trucks": {
                        "attack_enabled": True,
                        "attack_daily_limit": 3,
                        "attack_power_margin": 2000000,
                        "attack_cross_state_only": True,
                        "daily_sends": 4,
                    }
                },
                dry_run=False,
            )
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("f1_power"), 134000000)
        attacked = [a["uuid"] for a in (res.get("attacked") or [])]
        # Page 1 attacks Q5 gold BEFORE Q3 weak, skips same_state & no_reward; then refreshes to Page 2 and attacks q5_page2!
        self.assertEqual(attacked, ["q5_gold", "q3_weak", "q5_page2"])
        self.assertGreaterEqual(int(res.get("raid_refreshes") or 0), 1)
        self.assertEqual(int(bridge.lua.eval("#_G.__truck_log.attacks")), 3)

    def test_trucks_skips_empty_attack_formation_uses_defence_and_verifies_rob_count(self) -> None:
        """Verify live bug fix: empty GetAttackFormationByIndex(1) falls back to populated Defence formation and verifies rob_count."""
        env = r"""
        _G.__truck_log = { calls = {}, rob = 0 }
        _G.LuaEntry = { Player = { GetSelfServerId = function() return 702 end, GetCurServerId = function() return 702 end, serverId = 702, gold = 5000 } }
        local hero1 = { uuid = "h1", heroId = 101 }
        _G.MarchUtil = {
          GetFormationPower = function(hMap, solStr, idx)
            if type(hMap) == "table" and hMap["h1"] then return 136000000 end
            return 0
          end,
        }
        local emptyAtk = { index = 1, uuid = "f1", heroes = {}, heroUuids = {}, maxNum = 0 }
        local popDef = { index = 1, uuid = "f1", heroes = { ["h1"] = 1 }, heroUuids = { "h1" }, maxNum = 3058, soldierType = "107008" }
        local enemies = {
          { uuid = "t_rejected", serverId = 695, quality = 5, power = 500000, hasReward = true },
          { uuid = "t_ok", serverId = 695, quality = 4, power = 1000000, hasReward = true },
        }
        _G.DataCenter = {
          HeroDataManager = { GetHeroByUuid = function(self, u) return u == "h1" and hero1 or nil end },
          ArmyManager = { GetSelfMaxPowerSoldier = function() return { armyId = 107108 } end },
          ArmyFormationDataManager = {
            GetOneArmyInfoByIndex = function(self, idx) return idx == 1 and popDef or nil end,
            GetCurSoldierNum = function() return 3058 end,
          },
          ItemData = { GetItemCount = function() return 0 end },
          LWTrainDataManager = {
            SetFilterLocalServer = function() end,
            TryGetTrainList = function() end,
            SendTrainStatus = function() end,
            GetEnemyTruckList = function() return enemies end,
          },
          LWMyStationDataManager = {
            GetMyTrains = function() return {} end,
            GetMySpareTrains = function() return {} end,
            GetDepartureCount = function() return 4, 4 end,
            GetRobCount = function() return _G.__truck_log.rob end,
            GetMaxBattlePowerFreeAttackFormation = function() return nil end,
            GetAttackFormationByIndex = function() return emptyAtk end,
            GetDefenceFormationByIndex = function(self, idx) return idx == 1 and popDef or nil end,
            TryAttackTrain = function(self, uuid, sid, curHeroes, power, armyId)
              -- Verify official UIPVESceneView contract: curHeroes must be a pure { [1..5] = heroUuid } table (no metadata keys!)
              local hc = 0
              local hasNonSlotKey = false
              if type(curHeroes) == "table" then
                for k, v in pairs(curHeroes) do
                  if type(k) == "number" and k >= 1 and k <= 5 and type(v) == "string" and v ~= "" then
                    hc = hc + 1
                  else
                    hasNonSlotKey = true
                  end
                end
              end
              table.insert(_G.__truck_log.calls, { uuid = tostring(uuid), heroes = hc, badKeys = hasNonSlotKey })
              -- Only increment rob count when curHeroes is a clean slot->uuid map AND truck is not rejected
              if hc > 0 and (not hasNonSlotKey) and tostring(uuid) == "t_ok" then
                _G.__truck_log.rob = _G.__truck_log.rob + 1
              end
            end,
          },
        }
        """
        bridge = _PersistentLuaBridge(env)
        with patch.object(ba.time, "sleep", return_value=None):
            res = ba.run_trucks(
                bridge,
                4002,
                {},
                {"trucks": {"attack_enabled": True, "attack_daily_limit": 1, "attack_power_margin": 2000000, "daily_sends": 4}},
                dry_run=False,
            )
        self.assertTrue(res.get("ok"))
        # Must NEVER falsely count t_rejected; MUST attack with populated 1-hero defence formation and confirm t_ok
        self.assertEqual([a["uuid"] for a in (res.get("attacked") or [])], ["t_ok"])
        self.assertEqual(len(res.get("rejected_attacks") or []), 1)
        self.assertEqual(res["rejected_attacks"][0]["uuid"], "t_rejected")
        self.assertEqual(int(res.get("rob_count") or 0), 1)
        self.assertEqual(int(bridge.lua.eval("_G.__truck_log.calls[1].heroes")), 1)

    # ------------------------------------------------------------------
    # R5: Hero Battlefield Scan-First Highest 100%-Completable Chapter
    # ------------------------------------------------------------------
    def test_hero_battlefield_scan_first_picks_highest_100pct_chapter_and_locks(self) -> None:
        env = r"""
        _G.__hb_locks = {}
        _G.PveEntrance = { LandingOperation = 1 }
        _G.HeroUtils = { GetHeroPower = function(h) return tonumber(h and h.power or 0) or 0 end }
        local heroes = {
          { uuid = "h1", heroId = 201, camp = 2, power = 1000000 },
          { uuid = "h2", heroId = 202, camp = 2, power = 900000 },
          { uuid = "h3", heroId = 203, camp = 2, power = 800000 },
          { uuid = "h4", heroId = 204, camp = 2, power = 700000 },
          { uuid = "h5", heroId = 205, camp = 2, power = 600000 },
        }
        _G.MarchUtil = {
          GetHeroMaxSoldiers = function() return 3000 end,
          GetCampAddParam = function() return 1.0 end,
          GetFormationPower = function() return 12000000 end, -- Post-equip power = 12M
        }
        local maps = {
          [1] = { chapter = 1, power = 5000000, trigger = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20} },
          [2] = { chapter = 2, power = 10000000, trigger = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20} },
          [3] = { chapter = 3, power = 11000000, trigger = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20} },
          [4] = { chapter = 4, power = 11800000, trigger = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20} }, -- 12M < 11.8M*1.05 (12.39M) -> NOT 100% safe!
          [5] = { chapter = 5, power = 15000000, trigger = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20} },
        }
        _G.DataCenter = {
          HeroDataManager = { GetAllHeroList = function() return heroes end },
          TowerClimbingManager = { GetSelfArmys = function() return { [1001] = 3000 } end },
          LandingOperationsDataManager = {
            data = {
              GetTargetChapter = function() return 0 end,
              GetCampChapter = function() return 5 end,
              GetUnlockChapter = function() return 5 end,
            },
            IsCanQuickFight = function() return true end,
            GetMapByCamp = function(self, camp, ch) return ch and maps[ch] or maps end,
            SendTargetChapter = function(self, camp, ch)
              table.insert(_G.__hb_locks, { camp = camp, ch = ch })
            end,
          },
        }
        """
        bridge = _PersistentLuaBridge(env)
        scan = ba._scan_hero_battlefield_chapters(bridge, 5001, camp=2, prefill=True, lock_target=True, safety_ratio=1.05)
        self.assertTrue(scan.get("ok"))
        self.assertEqual(scan.get("our_power"), 12000000)
        # Highest chapter where 12M >= power * 1.05 is Chapter 3 (11M * 1.05 = 11.55M <= 12M), NOT Ch 4 or Ch 5!
        self.assertEqual(scan.get("best_completable_ch"), 3)
        self.assertEqual(scan.get("selected_target_ch"), 3)
        self.assertEqual(scan.get("selected_ch_levels"), 20)
        self.assertTrue(scan.get("can_quick_fight"))
        self.assertTrue(scan.get("sent_target_lock"))
        self.assertEqual(int(bridge.lua.eval("_G.__hb_locks[1].ch")), 3)

    # ------------------------------------------------------------------
    # R6: Account Daily & Seasonal Completion Tracker + Anti-Repeat Lock
    # ------------------------------------------------------------------
    def test_account_completion_probe_and_utc2_antirepeat_lock(self) -> None:
        import tempfile

        env = r"""
        _G.LuaEntry = { Player = { GetUid = function() return "uid_702" end, GetName = function() return "Heinzy" end, GetSelfServerId = function() return 702 end } }
        _G.DataCenter = {
          TaskDataManager = {
            GetDailyTaskList = function() return { { state = 2 }, { state = 1 } } end,
            GetDailyBoxList = function() return { { state = 2 } } end,
            GetAchievementList = function() return {} end,
            GetChapterTaskList = function() return {} end,
          },
          VipDataManager = {
            CanGetDailyVipPoint = function() return false end,
            CanGetDailyFreeReward = function() return false end,
          },
          MailDataManager = { GetAllMailList = function() return {} end },
          ActDispatchTaskDataManager = {
            GetTodayStealNum = function() return 5 end,
            GetDispatchSetting = function() return 5 end,
          },
          LWMyStationDataManager = {
            GetDepartureCount = function() return 4, 4 end,
            GetRobCount = function() return 2 end,
          },
          LandingOperationsDataManager = {
            data = {},
            IsOpen = function() return true end,
            IsCanQuickFight = function() return true end,
            IsCampUnlock = function() return true end,
            IsCampCanFight = function(self, c) return c == 1 end,
            IsCampFailedThisPeriod = function() return false end,
          },
        }
        """
        bridge = _PersistentLuaBridge(env)
        res = ba.inspect_account_completion_status(bridge, 6001, include_seasonal=False)
        self.assertTrue(res.get("ok"))
        by_key = {it["key"]: it for it in (res.get("items") or [])}
        self.assertEqual(by_key["bounty_steal"]["status"], "done")
        self.assertEqual(by_key["vip_store_rewards"]["status"], "done")
        self.assertEqual(by_key["daily_claims"]["status"], "pending")
        self.assertEqual(by_key["daily_claims"]["remaining"], 1)
        self.assertEqual(by_key["trucks"]["status"], "pending")
        self.assertEqual(by_key["hero_battlefield"]["status"], "pending")

        # Verify UTC-2 persistent anti-repeat lock in multi client bot
        mcb = _load_module("mcb_completion_test", "tools/multi client bot.py")
        with tempfile.TemporaryDirectory() as tmpd:
            st_path = Path(tmpd) / "account completion state.json"
            self.assertFalse(mcb.is_task_completed_today("main", "bounty_steal", now_ts=1764590000.0, path=st_path)[0])
            recorded = mcb.record_task_completion_from_result(
                "main",
                "bounty_steal",
                {"ok": True, "today_steals": 5, "max_steals": 5, "stolen": []},
                now_ts=1764590000.0,
                path=st_path,
            )
            self.assertTrue(recorded)
            done_same_day, detail = mcb.is_task_completed_today("main", "bounty_steal", now_ts=1764590100.0, path=st_path)
            self.assertTrue(done_same_day)
            self.assertIn("5/5", detail)
            # Next UTC-2 day automatically expires the lock!
            done_next_day, _ = mcb.is_task_completed_today("main", "bounty_steal", now_ts=1764590000.0 + 86400.0, path=st_path)
            self.assertFalse(done_next_day)
            # Reset clears lock immediately
            mcb.reset_account_completion_for_day("main", path=st_path)
            self.assertFalse(mcb.is_task_completed_today("main", "bounty_steal", now_ts=1764590100.0, path=st_path)[0])

    # ------------------------------------------------------------------
    # R7: Target State Pinning, D..S Rarity / 1..6 Level, Hard Home-Server Block
    # ------------------------------------------------------------------
    def test_bounty_and_trucks_target_state_rarity_and_hard_same_server_block(self) -> None:
        # 1. Bounty plunder pinned to home state (702) -> HARD BLOCKED (0 crosses, 0 steals)
        b_home = _PersistentLuaBridge(self._make_bounty_env())
        with patch.object(ba, "ensure_world_scene", return_value={"ok": True}), \
             patch.object(ba, "invalidate_world_scene_cache", return_value=None), \
             patch.object(ba.time, "sleep", return_value=None):
            res_home = ba.run_bounty_steal(
                b_home, 7001, {},
                {"bounty_steal": {"target_server_id": 702, "cross_state_only": False, "min_rarity": "D", "min_level": 1}},
                dry_run=False,
            )
            self.assertEqual(res_home.get("reason"), "same_server_forbidden")
            self.assertEqual(int(b_home.lua.eval("#_G.__calls.cross")), 0)
            self.assertEqual(int(b_home.lua.eval("#_G.__calls.steals")), 0)

            # 2. Bounty plunder pinned to foreign state 709 with rarity A (color>=3) & min_level=3 -> ONLY crosses 709 and includes Lv3 Purple!
            res_pin = ba.run_bounty_steal(
                b_home, 7001, {},
                {"bounty_steal": {"target_server_id": 709, "min_rarity": "A", "min_level": 3}},
                dry_run=True,
            )
            self.assertTrue(res_pin.get("ok"))
            self.assertEqual(res_pin.get("target_server"), 709)
            self.assertEqual(len(res_pin.get("candidates") or []), 3)  # Lv6 Orange + Lv5 Orange + Lv3 Purple

        # 3. Truck raid pinned to specific state (709) + rarity S (quality>=5) + hard block on home state (702)
        env_t = r"""
        _G.__truck_log = { attacks = {} }
        _G.LuaEntry = { Player = { GetCurServerId = function() return 702 end, serverId = 702, gold = 5000 } }
        local hero1 = { uuid = "h1", heroId = 101 }
        _G.MarchUtil = { GetFormationPower = function() return 134000000 end }
        local form1 = { index = 1, uuid = "f1", heroes = { ["h1"] = 1 }, totalSoldierNum = 10000 }
        local enemies = {
          { uuid = "home_s5", serverId = 702, quality = 5, power = 5000000, hasReward = true },
          { uuid = "s705_s5", serverId = 705, quality = 5, power = 5000000, hasReward = true },
          { uuid = "s709_a4", serverId = 709, quality = 4, power = 5000000, hasReward = true },
          { uuid = "s709_s5", serverId = 709, quality = 5, power = 8000000, hasReward = true },
        }
        _G.DataCenter = {
          HeroDataManager = { GetHeroByUuid = function() return hero1 end },
          ArmyManager = { GetSelfMaxPowerSoldier = function() return { armyId = 1001 } end },
          ArmyFormationDataManager = { GetOneArmyInfoByIndex = function() return form1 end, GetCurSoldierNum = function() return 10000 end },
          ItemData = { GetItemCount = function() return 0 end },
          LWTrainDataManager = { SetFilterLocalServer = function() end, TryGetTrainList = function() end, GetEnemyTruckList = function() return enemies end },
          LWMyStationDataManager = {
            GetMyTrains = function() return {} end,
            GetMySpareTrains = function() return {} end,
            GetDepartureCount = function() return 4, 4 end,
            GetRobCount = function() return #_G.__truck_log.attacks end,
            GetDefenceFormationByIndex = function() return form1 end,
            GetMaxBattlePowerFreeAttackFormation = function() return form1 end,
            TryAttackTrain = function(self, uuid, sid) table.insert(_G.__truck_log.attacks, { uuid = tostring(uuid), sid = tonumber(sid) }) end,
          },
        }
        """
        bt = _PersistentLuaBridge(env_t)
        with patch.object(ba.time, "sleep", return_value=None):
            # Target state 709 + min_rarity S -> ONLY raids s709_s5 (skips home 702, skips 705, skips 709 Q4)
            rt = ba.run_trucks(
                bt, 7002, {},
                {"trucks": {"attack_enabled": True, "attack_daily_limit": 4, "attack_cross_state_only": False, "attack_target_server_id": 709, "attack_min_rarity": "S"}},
                dry_run=True,
            )
            self.assertEqual([a["uuid"] for a in (rt.get("attacked") or [])], ["s709_s5"])
            self.assertGreaterEqual(int(rt.get("skipped_same_state") or 0), 1)
            self.assertGreaterEqual(int(rt.get("skipped_other_state") or 0), 1)
            self.assertGreaterEqual(int(rt.get("skipped_low_rarity") or 0), 1)

            # Target home state 702 -> HARD BLOCKED (0 attacks!)
            rt_home = ba.run_trucks(
                bt, 7002, {},
                {"trucks": {"attack_enabled": True, "attack_daily_limit": 4, "attack_cross_state_only": False, "attack_target_server_id": 702, "attack_min_rarity": "D"}},
                dry_run=True,
            )
            self.assertEqual(rt_home.get("attacked") or [], [])

    # ------------------------------------------------------------------
    # R8: Snap Camera Official 3D World Conversion + GTA 5 Unity Canvas Menu
    # ------------------------------------------------------------------
    def test_snap_camera_converts_tile_to_3d_world_xz_plane(self) -> None:
        from lupa import LuaRuntime

        jmod = _load_module("jump_to_target_snap_test", "tools/jump to target.py")
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(r"""
        _G._gotoCalls = {}
        _G._viewReqs = {}
        _G.ForceChangeScene = { World = 2 }
        _G.SceneManager = { IsInWorld = function() return true end, World = {} }
        _G.SceneUtils = {
          TileXYToWorld = function(tx, ty, wtype)
            return { x = tx * 6.0, y = 0.0, z = ty * 6.0, _src = "SceneUtils.TileXYToWorld", _wtype = wtype }
          end,
        }
        _G.GoToUtil = {
          GotoWorldPos = function(pos, flag, a, b, sid)
            table.insert(_G._gotoCalls, { x = pos.x, y = pos.y, z = pos.z, src = pos._src, wtype = pos._wtype, sid = sid })
          end,
        }
        _G.DataCenter = {
          WorldPointManager = {
            GetShowServerId = function() return 695 end,
            DoSendViewRequest = function(self, tx, ty, lod, sid)
              table.insert(_G._viewReqs, { tx = tx, ty = ty, sid = sid })
            end,
          },
        }
        """)
        res = lua.execute(jmod.build_jump_lua(412, 688, 695))
        self.assertIn("JUMP_OK: 412, 688 (Server 695)", str(res))
        self.assertEqual(lua.eval("_G._gotoCalls[1].src"), "SceneUtils.TileXYToWorld")
        # Must pass true 3D X-Z world coords (z != 0, y == 0), NEVER raw (412, 688, 0)!
        self.assertAlmostEqual(float(lua.eval("_G._gotoCalls[1].x")), 412.0 * 6.0)
        self.assertAlmostEqual(float(lua.eval("_G._gotoCalls[1].y")), 0.0)
        self.assertAlmostEqual(float(lua.eval("_G._gotoCalls[1].z")), 688.0 * 6.0)
        self.assertEqual(int(lua.eval("_G._gotoCalls[1].sid")), 695)

    def test_gta_canvas_menu_lua_syntax_state_hq_search_and_transparency(self) -> None:
        from lupa import LuaRuntime
        import re

        ws_mod = _load_module("widescreen_gta_menu_test", "daemon/apply widescreen smooth map.py")
        master_lua = str(ws_mod.MASTER_LUA_CODE)
        lua = LuaRuntime(unpack_returned_tuples=True)
        # 1. Verify entire 7500+ line MASTER_LUA_CODE compiles cleanly with ZERO Lua syntax errors!
        compiled = lua.compile(master_lua)
        self.assertIsNotNone(compiled)

        # 2. Extract and run the GTA Menu logic helpers (SnapCamera, IndexLoadedHQs, FilterHQSearch, GoToState, Alpha)
        m_start = master_lua.find("_G._GTAMenuState = _G._GTAMenuState or")
        m_end = master_lua.find("local function _gtaResolveFont", m_start)
        self.assertGreater(m_start, 0)
        self.assertGreater(m_end, m_start)
        snippet = master_lua[m_start:m_end]

        lua.execute(r"""
        _G._calls = { cross = {}, back = 0, fullLoad = 0, gotoCalls = {} }
        _G.IsNull = function(o) return o == nil end
        _G.FastIndexToXY = function(idx) return (idx % 1000), math.floor(idx / 1000) end
        _G.ForceChangeScene = { World = 2 }
        _G.LuaEntry = { Player = { GetSelfServerId = function() return 702 end, GetCurServerId = function() return 702 end, serverId = 702 } }
        _G.SceneManager = { IsInWorld = function() return true end, World = {} }
        _G.SceneUtils = { TileXYToWorld = function(tx, ty) return { x = tx * 6.0, y = 0.0, z = ty * 6.0 } end }
        _G.GoToUtil = { GotoWorldPos = function(pos, flag, a, b, sid) table.insert(_G._calls.gotoCalls, { x = pos.x, y = pos.y, z = pos.z, sid = sid }) end }
        _G.CrossServerUtil = {
          OnCrossServer = function(sid, mode) table.insert(_G._calls.cross, sid) end,
          OnBackSelfServer = function() _G._calls.back = _G._calls.back + 1 end,
        }
        _G.TriggerFullMapLoad = function() _G._calls.fullLoad = _G._calls.fullLoad + 1 end
        _G.RefreshGTAMenuUI = function() end
        _G.DataCenter = {
          WorldPointManager = {
            GetShowServerId = function() return 695 end,
            DoSendViewRequest = function() end,
            allViewPoints = {
              [688412] = { pointType = 6, serverId = 695, _px = 412, _py = 688, pointInfo = { pointType = 6, serverId = 695, playerBuilding = { name = "TargetAlpha", abbr = "WAR", level = 32, shieldTime = 0 } } },
              [300200] = { pointType = 6, serverId = 695, _px = 200, _py = 300, pointInfo = { pointType = 6, serverId = 695, playerBuilding = { name = "PeaceFarmer", abbr = "FRM", level = 24, shieldTime = 9999999999 } } },
            },
          },
        }
        """)
        lua.execute(snippet)

        # Go to State 695 -> cross + full map load + index HQs
        self.assertTrue(bool(lua.eval("_G.HeinZGoToStateAndLoadHQs(695)")))
        self.assertEqual(int(lua.eval("_G._calls.cross[1]")), 695)
        self.assertEqual(int(lua.eval("_G._calls.fullLoad")), 1)
        self.assertEqual(int(lua.eval("#_G._GTAMenuState.hqList")), 2)

        # Live Search Bar filtering by name / tag
        self.assertEqual(int(lua.eval("_G.HeinZFilterHQSearch('war')")), 1)
        self.assertEqual(str(lua.eval("_G._GTAMenuState.filtered[1].name")), "TargetAlpha")

        # Snap Camera to found target -> true 3D X-Z world coords!
        self.assertTrue(bool(lua.eval("_G.HeinZSnapCameraToTile(412, 688, 695)")))
        self.assertAlmostEqual(float(lua.eval("_G._calls.gotoCalls[1].z")), 688.0 * 6.0)
        self.assertEqual(int(lua.eval("_G._calls.gotoCalls[1].sid")), 695)

        # Transparency clamping (0.25 .. 1.00)
        self.assertAlmostEqual(float(lua.eval("_G.SetGTAMenuAlpha(0.10)")), 0.25)
        self.assertAlmostEqual(float(lua.eval("_G.SetGTAMenuAlpha(0.55)")), 0.55)
        self.assertAlmostEqual(float(lua.eval("_G.SetGTAMenuAlpha(2.00)")), 1.00)


if __name__ == "__main__":
    unittest.main()
