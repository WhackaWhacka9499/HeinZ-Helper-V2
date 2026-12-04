"""Comprehensive unit tests for Universal Season 1+ Automation, Weekly World Events Schedule,
Lucky Number of the Week, HubBackend Seasonal APIs, and Console Log Cleanups.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

ba = importlib.import_module("tools.bot actions")
mcb = importlib.import_module("tools.multi client bot")


def _load_hub_module(tag: str = "test_hub_seasonal_mod"):
    spec = importlib.util.spec_from_file_location(tag, str(PROJECT_ROOT / "launcher" / "heinzhubweb.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


hub = _load_hub_module()


def _make_stub_backend(tmp_dir: str):
    """Build a lightweight HubBackend instance isolated to a temporary HEINZ_DATA_DIR without starting threads."""
    backend = hub.HubBackend.__new__(hub.HubBackend)
    backend._lock = __import__("threading").RLock()
    backend._active_actions = set()
    backend._log_seq = 0
    backend._log_epoch = 0
    backend._logs_cleared_seq = 0
    backend._log_dir_ready = False
    backend.logs = []
    backend.running_clients = []
    backend._live_info_by_pid = {}
    backend._uid_name_cache = {}
    backend.selected_client_pid = None
    backend.selected_client_label = None
    backend.target_pid = None
    backend.env = {}
    backend._config_snapshot_cache = None
    backend._live_sync_ts = {}
    backend._world_season_live_cache = {}
    return backend


def _build_lupa_mock_cd(lua_preamble: str):
    """Create a MockCD that compiles and executes production bot_actions Lua under real Lupa (Lua 5.4)."""
    from lupa import LuaRuntime

    sent_rpcs: list[dict[str, Any]] = []
    manager_calls: list[str] = []
    captured_lua: list[str] = []

    class _LupaCD:
        def _xlua_loaded(self, pid: int) -> bool:
            return True

        def frida_eval_lua(self, pid: int, code: str, timeout: float = 10.0):
            captured_lua.append(code)
            lua = LuaRuntime(unpack_returned_tuples=True)

            def _record_sfs(msg_name: Any, *args: Any):
                sent_rpcs.append({"msg": str(msg_name), "args_count": len(args)})

            def _record_mgr(call_name: Any):
                manager_calls.append(str(call_name))

            lua.globals()["__py_record_sfs"] = _record_sfs
            lua.globals()["__py_record_mgr"] = _record_mgr
            harness = r"""
            _G.__hzHookInstalledV4 = true
            _G.__hzPopupLog = {}
            _G.__hzPopupLogTs = {}
            SFSNetwork = {
              SendMessage = function(msg, a1, a2, a3)
                __py_record_sfs(tostring(msg), a1, a2, a3)
              end
            }
            MsgDefines = setmetatable({}, {
              __index = function(_, k) return tostring(k) end
            })
            UITimeManager = {
              GetInstance = function()
                return {
                  GetServerTime = function() return 1795889000 end,
                  GetServerSeconds = function() return 1795889000 end,
                  IsSameDayForServer = function(_, tsA, tsB)
                    local a = tonumber(tsA) or 0
                    local b = tonumber(tsB) or 0
                    if a <= 0 then return false end
                    return math.floor((a - 7200) / 86400) == math.floor((b - 7200) / 86400)
                  end
                }
              end
            }
            """ + "\n" + lua_preamble
            lua.execute(harness)
            fn = lua.eval("function(c) local f, e = load(c); if not f then error('LUA_COMPILE_ERR: ' .. tostring(e)) end; return f() end")
            res = fn(code)
            return True, str(res)

    return _LupaCD(), sent_rpcs, manager_calls, captured_lua


class TestSeasonCatalogAndIndexing(unittest.TestCase):
    """Verify universal Season 0-5+ indexing rules and graceful Pre-Season / Future-Season fallbacks."""

    def test_season_indexing_matches_cached_everfrost_snapshot(self) -> None:
        # Matches real heinzy_world_season.json: season=2, config_season=2, world_season_id=3, season_key='season_4'
        prof = ba.resolve_season_profile(
            season_int=2,
            config_season=2,
            world_season_id=3,
            season_key="season_4",
        )
        self.assertEqual(prof["season_int"], 2)
        self.assertEqual(prof["player_season_number"], 2)
        self.assertEqual(prof["theme_name"], "Everfrost Era")
        self.assertEqual(prof["badge_text"], "Season 2: Everfrost Era")
        self.assertEqual(prof["resistance_building"], "Bio Lab")
        self.assertEqual(prof["generator_building"], "Smart Greenhouse")
        self.assertFalse(prof["is_pre_season"])

    def test_all_seasons_s0_through_s5_and_future_fallback(self) -> None:
        expected = {
            0: ("Clash of Thrones", True, "Pre-Season: Clash of Thrones"),
            1: ("Wastes Watcher", False, "Season 1: Wastes Watcher"),
            2: ("Everfrost Era", False, "Season 2: Everfrost Era"),
            3: ("Dinosaur Origin", False, "Season 3: Dinosaur Origin"),
            4: ("Moonlit Elegy", False, "Season 4: Moonlit Elegy"),
            5: ("Archipelago Frontier", False, "Season 5: Archipelago Frontier"),
        }
        for s_int, (theme, is_pre, badge) in expected.items():
            prof = ba.resolve_season_profile(season_int=s_int)
            self.assertEqual(prof["theme_name"], theme)
            self.assertEqual(prof["is_pre_season"], is_pre)
            self.assertEqual(prof["badge_text"], badge)

        future = ba.resolve_season_profile(season_int=7)
        self.assertEqual(future["season_int"], 7)
        self.assertEqual(future["player_season_number"], 7)
        self.assertFalse(future["is_pre_season"])
        self.assertIn("Season 7", future["badge_text"])


class TestWorldEventsAndLuckyNumberEngine(unittest.TestCase):
    """Verify Apocalypse UTC-2 clock math, Alliance Duel, Full Preparedness, Furylord, and Lucky Number."""

    def test_monday_golden_window_and_trade_hub_live(self) -> None:
        # Monday 2026-11-23 13:30:00 UTC == Monday 11:30:00 Apocalypse (UTC-2)
        ts = datetime(2026, 11, 23, 13, 30, 0, tzinfo=timezone.utc).timestamp()
        sched = ba.build_deterministic_world_events_schedule(now_utc_ts=ts, active_season_int=2)
        clock = sched["clock"]
        self.assertEqual(clock["apoc_weekday"], "Monday")
        self.assertEqual(clock["apocalypse_week_key"], "2026-11-23")
        self.assertEqual(clock["seconds_until_daily_reset"], 12 * 3600 + 30 * 60)

        vs = sched["alliance_duel"]
        self.assertTrue(vs["active"])
        self.assertFalse(vs["is_rest_day"])
        self.assertEqual(vs["current_day"], 1)
        self.assertEqual(vs["theme"], "Modded Vehicle Boost")
        self.assertEqual(vs["vs_points"], 1)

        fp = sched["full_preparedness"]
        self.assertEqual(fp["current_slot_index"], 2)  # 08:00-12:00 UTC-2 = Golden Window 1
        self.assertTrue(fp["is_golden_window"])
        self.assertEqual(fp["seconds_until_next_rotation"], 1800)

        ev_map = {e["id"]: e for e in sched["world_events"]}
        self.assertEqual(ev_map["mine_cave_melee"]["status"], "live_now")
        self.assertEqual(ev_map["seasonal_trade_hub"]["status"], "live_now")
        self.assertEqual(ev_map["furylord"]["status"], "upcoming")  # Next round at 14:00 UTC (30m)
        self.assertEqual(ev_map["furylord"]["countdown_sec"], 1800)

    def test_saturday_enemy_buster_and_furylord_live(self) -> None:
        # Saturday 2026-11-28 14:30:00 UTC == Saturday 12:30:00 UTC-2
        ts = datetime(2026, 11, 28, 14, 30, 0, tzinfo=timezone.utc).timestamp()
        sched = ba.build_deterministic_world_events_schedule(now_utc_ts=ts)
        self.assertEqual(sched["alliance_duel"]["current_day"], 6)
        self.assertEqual(sched["alliance_duel"]["theme"], "Enemy Buster")
        self.assertEqual(sched["alliance_duel"]["vs_points"], 4)
        ev_map = {e["id"]: e for e in sched["world_events"]}
        self.assertEqual(ev_map["furylord"]["status"], "live_now")
        self.assertEqual(ev_map["capital_clash_svs"]["status"], "live_now")
        self.assertEqual(ev_map["mine_cave_melee"]["status"], "upcoming")

    def test_sunday_rest_day_and_utc_midnight_rollover(self) -> None:
        # Monday 2026-11-30 01:30:00 UTC is STILL Sunday 23:30:00 UTC-2 (30m before Monday 02:00 UTC reset!)
        ts = datetime(2026, 11, 30, 1, 30, 0, tzinfo=timezone.utc).timestamp()
        sched = ba.build_deterministic_world_events_schedule(now_utc_ts=ts)
        self.assertEqual(sched["clock"]["apoc_weekday"], "Sunday")
        self.assertEqual(sched["clock"]["seconds_until_daily_reset"], 1800)
        self.assertEqual(sched["clock"]["seconds_until_weekly_reset"], 1800)
        self.assertTrue(sched["alliance_duel"]["is_rest_day"])
        self.assertFalse(sched["alliance_duel"]["active"])
        self.assertTrue(sched["full_preparedness"]["is_golden_window"])  # 20:00-24:00 UTC-2 Golden Window 2

    def test_live_events_augment_tyrant_and_zombie_siege(self) -> None:
        ts = datetime(2026, 11, 25, 16, 0, 0, tzinfo=timezone.utc).timestamp()
        sched = ba.build_deterministic_world_events_schedule(
            now_utc_ts=ts,
            live_events={"tyrant": {"open": True, "remain_sec": 600}, "zombie_siege": {"open": True}},
        )
        ev_map = {e["id"]: e for e in sched["world_events"]}
        self.assertEqual(ev_map["tyrant"]["status"], "live_now")
        self.assertTrue(ev_map["tyrant"]["live_augmented"])
        self.assertEqual(ev_map["zombie_siege"]["status"], "live_now")

    def test_lucky_number_priority_live_over_cache_over_history(self) -> None:
        ts = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        # Verified history for week 2026-11-23 is #2 (Troop Load +15%, 24h)
        base = ba.build_lucky_number_payload(now_utc_ts=ts)
        self.assertEqual(base["week_key"], "2026-11-23")
        self.assertEqual(base["number"], 2)
        self.assertEqual(base["source"], "verified_history")
        self.assertEqual(base["buff"]["label"], "Troop Load")
        self.assertEqual(len(base["all_buffs"]), 10)

        # Live client detected buff overrides history
        live = ba.build_lucky_number_payload(
            now_utc_ts=ts,
            live_probes=[{"label": "Main", "pid": 1234, "active_buff_detected": True, "detected_lucky_number": 5, "roses_sent_today": 5}],
        )
        self.assertEqual(live["number"], 5)
        self.assertEqual(live["source"], "live_client")
        self.assertEqual(live["buff"]["label"], "Research Speed")
        self.assertEqual(len(live["live_clients"]), 1)

        # New unconfirmed week (Mon 2026-11-30 02:00:00 UTC) must return number=None, buff=None, and last_known_number=2
        new_wk_ts = datetime(2026, 11, 30, 2, 0, 0, tzinfo=timezone.utc).timestamp()
        unconf = ba.build_lucky_number_payload(now_utc_ts=new_wk_ts)
        self.assertEqual(unconf["week_key"], "2026-11-30")
        self.assertIsNone(unconf["number"])
        self.assertIsNone(unconf["buff"])
        self.assertFalse(unconf["is_confirmed_this_week"])
        self.assertEqual(unconf["status"], "awaiting_confirmation")
        self.assertEqual(unconf["source"], "unconfirmed")
        self.assertEqual(unconf["last_known_number"], 2)
        self.assertEqual(unconf["last_known_week_start"], "2026-11-23")
        self.assertEqual(unconf["last_known_buff"]["label"], "Troop Load")


class TestSeasonalLuaContractsAndZeroSpendSafety(unittest.TestCase):
    """Compile and run inspect_seasonal_state & run_seasonal_dailies under real Lua 5.4 and enforce zero-spend safety."""

    def test_zero_forbidden_spend_tokens_in_seasonal_code(self) -> None:
        src_inspect = inspect.getsource(ba.inspect_seasonal_state)
        src_run = inspect.getsource(ba.run_seasonal_dailies)
        for tok in ba.FORBIDDEN_SEASONAL_SPEND_TOKENS:
            self.assertNotIn(tok, src_inspect, f"Forbidden spend token {tok} found in inspect_seasonal_state")
            self.assertNotIn(tok, src_run, f"Forbidden spend token {tok} found in run_seasonal_dailies")

    def test_inspect_seasonal_state_is_strictly_read_only_and_parses_all_categories(self) -> None:
        lua_env = r"""
        DataCenter = {
          AccountManager = { curServerId = 702 },
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
            GetSeasonShowName = function() return 'Everfrost Era' end,
            GetSeasonStartTime = function() return 1795000000 end,
            GetSeasonEndTime = function() return 1798000000 end,
            GetSeasonDurationDay = function() return 42 end,
            GetCurSeasonWeekIndex = function() return 2 end,
            GetSeasonAllWeek = function() return 6 end,
            GetSeasonMonsterForce = function() return 4200 end,
          },
          MasteryManager = {
            GetData = function() return { level = 18, exp = 500, needExp = 1200, planIndex = 1 } end,
            GetRestPoint = function() return 3 end,
            GetSeasonMaxLevel = function() return 60 end,
            GetRedNum = function() return 1 end,
          },
          BuildManager = {
            GetAllBuilds = function()
              return {
                { type = 460101, name = 'Bio Lab', level = 15, state = 0 },
                { type = 460201, name = 'Smart Greenhouse', level = 12, state = 0 },
              }
            end
          },
          SeasonPassManager = {
            seasonPassInfoDic = { [4501] = { activityId = 4501 } },
            GetSeasonPassInfo = function(_, aid)
              return {
                level = 22, exp = 300, unlock = false,
                GetPassRedCount = function() return 2 end,
                GetTaskRedCount = function() return 1 end,
                GetChallengeRedCount = function() return 0 end,
                CanClaimExtraReward = function() return true end,
              }
            end,
            GetTotalRedCount = function() return 4 end,
          },
          ActSeasonWeekCardData = {
            list = { [4601] = { activityId = 4601, lastReceiveFreeTime = 1795000000, endTime = 0, lastReceiveTime = 0 } },
          },
          SeasonWeekManager = {
            GetData = function() return { CanReceive = function() return true end } end,
            HasBuff = function() return true end,
          },
          DesertDataManager = {
            GetCurrentRewardStage = function() return 5 end,
            GetSeasonRewardList = function() return { { state = 1 }, { state = 2 } } end,
            force_rewards = { { state = 1 } },
            frostCore = 1250,
            icebloom = 8400,
          },
          SeasonTrialManager = {
            GetActId = function() return 4701 end,
            GetActRed = function() return 1 end,
            IsScoreRewardCanReceive = function(_, idx) return idx == 3 end,
          },
          SnowManManager = {
            IsActInProgress = function() return true end,
            actId = 4801,
            GetTaskRedCount = function() return 2 end,
            GetLvRewardCount = function() return 1 end,
            GetLogRedCount = function() return 1 end,
            GetSnowManData = function() return { level = 4, receiveLevels = {1, 2, 3} } end,
          },
          PresentManager = {
            IsOpen = function() return true end,
            info = { todaysend = 2, HasRed = function() return true end },
            HasPresentLevelRed = function() return false end,
            GetEggList = function() return { { luckynum = 2, statusId = 99002 } } end,
          },
          StatusManager = {
            statusDic = { [99002] = { statusId = 99002, endTime = 1795900000 } },
          },
          AllianceBossManager = { IsOpen = function() return true end, IsInBattle = function() return true end },
        }
        """
        cd, sent_rpcs, _, _ = _build_lupa_mock_cd(lua_env)
        res = ba.inspect_seasonal_state(cd, 9999)
        self.assertTrue(res["ok"])
        self.assertEqual(sent_rpcs, [], "inspect_seasonal_state must be strictly read-only (0 SFS sends)")
        self.assertEqual(res["season_profile"]["theme_name"], "Everfrost Era")
        self.assertEqual(res["season_profile"]["player_season_number"], 2)
        self.assertEqual(res["mastery"]["level"], 18)
        self.assertEqual(res["virus_resistance"], 1500)
        self.assertEqual(len(res["buildings"]), 2)
        self.assertEqual(res["resources"]["frostCore"], 1250)
        self.assertGreaterEqual(res["total_claimable"], 13)
        self.assertTrue(res["lucky_number_probe"]["active_buff_detected"])
        self.assertEqual(res["lucky_number_probe"]["detected_lucky_number"], 2)
        self.assertTrue(res["live_events"]["tyrant"]["open"])

    def test_run_seasonal_dailies_dry_run_vs_live_free_only_claims(self) -> None:
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
          },
          SeasonPassManager = {
            seasonPassInfoDic = { [4501] = { activityId = 4501 } },
            GetSeasonPassInfo = function()
              return {
                GetPassRedCount = function() return 2 end,
                GetTaskRedCount = function() return 1 end,
                GetChallengeRedCount = function() return 0 end,
                CanClaimExtraReward = function() return true end,
              }
            end,
            GetTotalRedCount = function() return 3 end,
            ClaimAllLevelRewardsReq = function(_, aid, rt) __py_record_mgr('SeasonPass:ClaimAll:' .. tostring(aid)) end,
            ClaimExtraRewardReq = function(_, aid) __py_record_mgr('SeasonPass:ClaimExtra:' .. tostring(aid)) end,
          },
          ActBattlePassData = {
            list = { [2701] = { activityId = 2701, stateInfo = { { normalState = 1 } } } },
            GetActRed = function() return 1 end,
          },
          ActSeasonWeekCardData = {
            list = { [4601] = { activityId = 4601, lastReceiveFreeTime = 1795000000, endTime = 0, lastReceiveTime = 0 } },
          },
          SeasonWeekManager = {
            GetData = function() return { CanReceive = function() return true end } end,
            SendReceiveReward = function() __py_record_mgr('SeasonWeek:SendReceiveReward') end,
          },
          DesertDataManager = {
            GetSeasonRewardList = function() return { { state = 1 } } end,
            force_rewards = { { state = 1 } },
          },
          SeasonTrialManager = {
            GetActId = function() return 4701 end,
            GetActRed = function() return 1 end,
            IsScoreRewardCanReceive = function(_, idx) return idx == 2 end,
            ReceiveScoreReward = function(_, idx) __py_record_mgr('SeasonTrial:' .. tostring(idx)) end,
          },
          SnowManManager = {
            IsActInProgress = function() return true end,
            actId = 4801,
            GetTaskRedCount = function() return 1 end,
            GetLvRewardCount = function() return 1 end,
            GetLogRedCount = function() return 1 end,
            GetSnowManData = function() return { level = 2, receiveLevels = {1} } end,
            SendGetAllBubbleTaskRewardMessage = function() __py_record_mgr('SnowMan:Task') end,
            SendReceiveLevelRewardMessage = function(_, _, lv) __py_record_mgr('SnowMan:Lv:' .. tostring(lv)) end,
            SendReceiveRecordRewardMessage = function() __py_record_mgr('SnowMan:Record') end,
          },
          Season4FossilCollectionManager = {
            IsActOpen = function() return true end,
            activityId = 4901,
            GetRedCount = function() return 2 end,
            GetFossilCollectionList = function() return { { bookId = 11, needRed = true } } end,
            GetFossilCollectionMainInfo = function() return { stageList = { { stage = 1, canGet = true } } } end,
          },
          MoonlightCollectionDataManager = {
            GetActivityId = function() return 5001 end,
            CheckRewardRedPoint = function() return true end,
            GetChestStatus = function(_, lv) return lv == 3 and 1 or 0 end,
          },
          PresentManager = {
            IsOpen = function() return true end,
            info = { HasRed = function() return true end },
            HasPresentLevelRed = function() return true end,
            CanGetLevelReward = function(_, lv) return lv == 1 end,
            SendGetTodayReward = function() __py_record_mgr('Present:Today') end,
            SendGetLevelReward = function(_, lv) __py_record_mgr('Present:Lv:' .. tostring(lv)) end,
          },
          ActLuckyRollInfo = {
            list = { [5101] = { activityId = 5101, canGetDailyReward = true } },
          },
        }
        """
        # 1) Dry-Run: ZERO packets and ZERO manager mutations
        cd_dry, rpcs_dry, mgrs_dry, _ = _build_lupa_mock_cd(lua_env)
        res_dry = ba.run_seasonal_dailies(cd_dry, 9999, {}, {}, dry_run=True)
        self.assertTrue(res_dry["ok"])
        self.assertEqual(res_dry["action"], "would_claim")
        self.assertGreaterEqual(res_dry["total_claimable"], 15)
        self.assertEqual(rpcs_dry, [], "dry_run=True must send ZERO SFS messages")
        self.assertEqual(mgrs_dry, [], "dry_run=True must invoke ZERO mutating manager calls")

        # 2) Live Run: Claims all 10 free categories and skips unpaid weekly pass owned tier (endTime=0)
        cd_live, rpcs_live, mgrs_live, _ = _build_lupa_mock_cd(lua_env)
        res_live = ba.run_seasonal_dailies(cd_live, 9999, {}, {}, dry_run=False)
        self.assertTrue(res_live["ok"])
        self.assertEqual(res_live["action"], "claimed")
        self.assertTrue(res_live["skipped_paid_guard"])
        self.assertEqual(res_live["categories_claimed"]["season_weekly_pass"], 1)  # Only free chest, NOT owned
        rpc_names = {r["msg"] for r in rpcs_live}
        for expected_rpc in (
            "ReceiveBattlePassAllReward",
            "ReceiveSeasonWeekCardReward",
            "ReceiveAllSeasonForceStageReward",
            "SeasonForceGetAllReward",
            "Season4FossilBookReward",
            "ReceiveSeason4FossilBookStageRewardMessage",
            "MoonlightCollectionReward",
            "ReceiveLuckyRollDailyReward",
        ):
            self.assertIn(expected_rpc, rpc_names)
        for expected_mgr in (
            "SeasonPass:ClaimAll:4501",
            "SeasonPass:ClaimExtra:4501",
            "SeasonWeek:SendReceiveReward",
            "SeasonTrial:2",
            "SnowMan:Task",
            "SnowMan:Lv:2",
            "SnowMan:Record",
            "Present:Today",
            "Present:Lv:1",
        ):
            self.assertIn(expected_mgr, mgrs_live)

    def test_s2_plus_season_buildings_and_season_glory_claims_and_guards(self) -> None:
        """Verify S2+ Season Buildings collect/quick-harvest, storage-full guard, and all Season Glory rewards."""
        # 1) S3/S4/S5+ Season Buildings + Season Glory full live claim
        lua_s4 = """
        ResourceType = { Oil = 0, FLINT = 13 }
        LuaEntry = {
          Resource = {
            GetCntByResType = function(_, rt) return 174000 end,
            GetMaxStorageByResType = function(_, rt) return 15000000 end,
          },
        }
        SeasonUtil = {
          IsInSeasonMonsterMode = function() return true end,
          IsInSeasonDesertMode = function() return false end,
          IsSeasonResQuickOpen = function() return true end,
          IsSeasonResQuickUnlock = function() return true end,
          GetSeasonResQuickLeftCount = function() return 2 end,
          GetSeasonResQuickMaxCount = function() return 3 end,
          RequestSeasonResQuick = function() __py_record_mgr('SeasonUtil:RequestSeasonResQuick') end,
        }
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetBuildSeason = function() return 3 end,
            GetSeasonPlayType = function() return 3 end,
            IsSeasonOpen = function() return true end,
          },
          DesertDataManager = {
            forceRewardList = {},
            GetCanGatherSeasonBuildResNum = function() return 759 end,
            GetSelfDesertForceNum = function() return 1680 end,
            GetSelfForceRank = function() return 3730 end,
            CanGetSeasonBoxReward = function() return 2 end,
            HasForceBoxReward = function() return true end,
            CanGetForceRewardNum = function() return 3 end,
            GetCanGetForceRewardNum = function() return 3 end,
            HasSeasonForceReward = function() return true end,
            GetRewardRed = function() return 1 end,
            GetSelfPackageId = function() return 204 end,
            GetSeasonRewardList = function() return { rewardMap = {}, ownerType = 0 } end,
          },
          GloryManager = {
            GetGloryDeclareRedNum = function() return 1 end,
            GetDeclareWarRewardUnClaimedIndex = function() return 3 end,
          },
        }
        """
        cd_insp, _, _, _ = _build_lupa_mock_cd(lua_s4)
        insp = ba.inspect_seasonal_state(cd_insp, 9999)
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["categories"]["season_buildings"]["building_res_num"], 759)
        self.assertEqual(insp["categories"]["season_buildings"]["quick_left"], 2)
        self.assertEqual(insp["categories"]["season_buildings"]["claimable_count"], 3)
        self.assertEqual(insp["categories"]["season_influence"]["glory_score"], 1680)
        self.assertEqual(insp["categories"]["season_influence"]["stage_claimable"], 2)
        self.assertEqual(insp["categories"]["season_influence"]["daily_force_claimable"], 3)
        self.assertEqual(insp["categories"]["season_influence"]["settlement_package_id"], 204)
        self.assertEqual(insp["categories"]["season_influence"]["declare_claimable_index"], 3)
        self.assertEqual(insp["categories"]["season_influence"]["claimable_count"], 7)

        cd_dry, rpcs_dry, mgrs_dry, _ = _build_lupa_mock_cd(lua_s4)
        dry = ba.run_seasonal_dailies(cd_dry, 9999, {}, {}, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["action"], "would_claim")
        self.assertEqual(dry["categories_claimed"]["season_buildings"], 3)
        self.assertEqual(dry["categories_claimed"]["season_influence"], 7)
        self.assertEqual(rpcs_dry, [])
        self.assertEqual(mgrs_dry, [])

        cd_live, rpcs_live, mgrs_live, _ = _build_lupa_mock_cd(lua_s4)
        live = ba.run_seasonal_dailies(cd_live, 9999, {}, {}, dry_run=False)
        self.assertTrue(live["ok"])
        self.assertEqual(live["action"], "claimed")
        rpc_names = {r["msg"] for r in rpcs_live}
        for exp in (
            "UserResSynNew",
            "ReceiveAllSeasonForceStageReward",
            "SeasonForceGetAllReward",
            "SeasonBalanceReceivePackage",
            "AllianceDeclareWarGetResultReward",
        ):
            self.assertIn(exp, rpc_names)
        self.assertEqual(mgrs_live.count("SeasonUtil:RequestSeasonResQuick"), 2)

        # 2) Storage-full guard prevents wasting building resources or quick-harvest charges
        lua_full = lua_s4.replace("return 174000", "return 15000000")
        cd_full, rpcs_full, mgrs_full, _ = _build_lupa_mock_cd(lua_full)
        full_res = ba.run_seasonal_dailies(cd_full, 9999, {}, {}, dry_run=False)
        self.assertTrue(full_res["ok"])
        self.assertEqual(full_res["categories_claimed"]["season_buildings"], 0)
        self.assertNotIn("UserResSynNew", {r["msg"] for r in rpcs_full})
        self.assertEqual(mgrs_full, [])

        # 3) S1/S2 Desert tile resource mode uses UserCollectDesertRes
        lua_s2 = """
        ResourceType = { Oil = 0, FLINT = 13 }
        LuaEntry = {
          Resource = {
            GetCntByResType = function() return 100 end,
            GetMaxStorageByResType = function() return 100000 end,
          },
        }
        SeasonUtil = {
          IsInSeasonDesertMode = function() return true end,
          IsSeasonResQuickOpen = function() return false end,
          IsSeasonResQuickUnlock = function() return false end,
        }
        DataCenter = {
          SeasonDataManager = { GetSeason = function() return 1 end, IsSeasonOpen = function() return true end },
          DesertDataManager = {
            forceRewardList = {},
            GetCanGatherSeasonBuildResNum = function() return 0 end,
            CanGatherResNum = function() return true end,
            CanGetSeasonBoxReward = function() return 0 end,
            CanGetForceRewardNum = function() return 0 end,
          },
        }
        """
        cd_s2, rpcs_s2, _, _ = _build_lupa_mock_cd(lua_s2)
        s2_res = ba.run_seasonal_dailies(cd_s2, 9999, {}, {}, dry_run=False)
        self.assertTrue(s2_res["ok"])
        self.assertEqual(s2_res["categories_claimed"]["season_buildings"], 1)
        self.assertIn("UserCollectDesertRes", {r["msg"] for r in rpcs_s2})

    def test_s2_plus_season_buildings_upgrade_priority_lab_then_greenhouses_then_others(self) -> None:
        """Season buildings auto-upgrade must strictly prioritize Bio/Virus Lab -> Greenhouses (lowest lv) -> Others."""
        def _make_lua(affordable_uuids: str, free_queue: bool = True) -> str:
            return f"""
            ResourceType = {{ Oil = 0, FLINT = 13 }}
            BuildUpgradeUseGoldType = {{ No = 0, Yes = 1 }}
            SeasonUtil = {{
              IsSeasonResBuild = function(_, bid) return bid >= 860000 and bid <= 864000 end,
              IsInSeasonDesertMode = function() return false end,
              IsSeasonResQuickOpen = function() return false end,
              IsSeasonResQuickUnlock = function() return false end,
            }}
            local _aff = {affordable_uuids}
            local _bldgs = {{
              u_other = {{ uuid = 'u_other', itemId = 866000, level = 1, state = 0, updateTime = 0, name = 'Dino Camp' }},
              u_gh4 = {{ uuid = 'u_gh4', itemId = 860000, level = 4, state = 0, updateTime = 0, name = 'Bio Greenhouse I' }},
              u_gh1 = {{ uuid = 'u_gh1', itemId = 862000, level = 1, state = 0, updateTime = 0, name = 'Bio Greenhouse III' }},
              u_lab = {{ uuid = 'u_lab', itemId = 865000, level = 3, state = 0, updateTime = 0, name = 'Biotech Lab' }},
            }}
            DataCenter = {{
              SeasonDataManager = {{ GetSeason = function() return 2 end, IsSeasonOpen = function() return true end }},
              DesertDataManager = {{
                forceRewardList = {{}},
                GetCanGatherSeasonBuildResNum = function() return 0 end,
                CanGetSeasonBoxReward = function() return 0 end,
                CanGetForceRewardNum = function() return 0 end,
                GetSeasonBuildList = function() return _bldgs end,
              }},
              BuildManager = {{
                GetBuildingDataByUuid = function(_, u) return _bldgs[u] end,
                isReachMax = function() return false end,
                IsMeetPreconditionbyUuid = function() return true end,
                CheckBuildUpgradeResAndItem = function(_, u) return {{ enough = (_aff[u] == true) }} end,
              }},
              BuildTemplateManager = {{
                GetBuildingLevelTemplate = function() return {{ time = 120 }} end,
              }},
              BuildQueueManager = {{
                IsCanUpgrade = function() return {str(free_queue).lower()} end,
                GetFreeQueue = function(_, isSeason)
                  if {str(free_queue).lower()} and isSeason then return {{ uuid = 'season_robot_1' }} end
                  return nil
                end,
              }},
            }}
            """

        # Case 1: All affordable -> Biotech Lab (865000) MUST be picked first!
        cd1, rpcs1, _, _ = _build_lupa_mock_cd(_make_lua("{ u_other = true, u_gh4 = true, u_gh1 = true, u_lab = true }"))
        r1 = ba.run_seasonal_dailies(cd1, 9999, {}, {}, dry_run=False)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["categories_claimed"]["season_building_upgrades"], 1)
        up1 = [r for r in rpcs1 if r["msg"] == "FreeBuildingUpNew"]
        self.assertEqual(len(up1), 1)
        self.assertIn("Biotech Lab Lv.3 -> Lv.4 (P1)", r1["detail_lines"][0])
        self.assertEqual(r1["claims_detail"][0]["activityId"], 865000)

        # Case 2: Lab unaffordable -> lowest-level Bio Greenhouse (862000 Lv.1) MUST be picked before Lv.4 Greenhouse or Other!
        cd2, rpcs2, _, _ = _build_lupa_mock_cd(_make_lua("{ u_other = true, u_gh4 = true, u_gh1 = true, u_lab = false }"))
        r2 = ba.run_seasonal_dailies(cd2, 9999, {}, {}, dry_run=False)
        self.assertEqual(r2["categories_claimed"]["season_building_upgrades"], 1)
        up2 = [r for r in rpcs2 if r["msg"] == "FreeBuildingUpNew"]
        self.assertEqual(len(up2), 1)
        self.assertEqual(r2["claims_detail"][0]["activityId"], 862000)
        self.assertIn("Bio Greenhouse III Lv.1 -> Lv.2 (P2)", r2["detail_lines"][0])

        # Case 3: Lab & Greenhouses unaffordable -> Other seasonal building (866000) gets upgraded!
        cd3, rpcs3, _, _ = _build_lupa_mock_cd(_make_lua("{ u_other = true, u_gh4 = false, u_gh1 = false, u_lab = false }"))
        r3 = ba.run_seasonal_dailies(cd3, 9999, {}, {}, dry_run=False)
        self.assertEqual(r3["categories_claimed"]["season_building_upgrades"], 1)
        up3 = [r for r in rpcs3 if r["msg"] == "FreeBuildingUpNew"]
        self.assertEqual(len(up3), 1)
        self.assertEqual(r3["claims_detail"][0]["activityId"], 866000)
        self.assertIn("Dino Camp Lv.1 -> Lv.2 (P3)", r3["detail_lines"][0])

        # Case 4: Busy seasonal queue -> skips cleanly with 0 RPCs
        cd4, rpcs4, _, _ = _build_lupa_mock_cd(_make_lua("{ u_lab = true }", free_queue=False))
        r4 = ba.run_seasonal_dailies(cd4, 9999, {}, {}, dry_run=False)
        self.assertEqual(r4["categories_claimed"]["season_building_upgrades"], 0)
        self.assertEqual(rpcs4, [])


class TestHubSeasonalBackendAndLogCleanups(unittest.TestCase):
    """Verify HubBackend seasonal hub cache, APIs, auto-cycle toggle, and console log cleanups."""

    def test_filter_in_game_tips_strips_e000000_variants(self) -> None:
        raw = [
            "E000000",
            "(#E000000)",
            "(E000000)",
            "Sorry, an unknown error occurred (#E000000)",
            "#FF00AA",
            "(#FF00AA)",
            "Daily Task - Skillful Craftsman - Complete",
            "Daily Task - Skillful Craftsman - Complete",
        ]
        cleaned = hub._filter_in_game_tips(raw)
        self.assertEqual(cleaned, ["Daily Task - Skillful Craftsman - Complete"])

    def test_duplicate_err_line_emitted_once_when_send_errors_equals_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.object(hub, "HEINZ_DATA_DIR", td), patch.object(hub, "DATA_DIR", td):
                backend = _make_stub_backend(td)
                err_msg = "Client busy or scene loading (Lua tick timeout)"

                # 1) Direct _log_task_deep_details with send_errors == [error]
                t_res = {"ok": False, "error": err_msg, "send_errors": [err_msg], "errors": [err_msg]}
                backend._log_task_deep_details("Third", "auto_help", t_res, set())
                err_logs = [e for e in backend.logs if e.get("cat") == "ERR"]
                self.assertEqual(len(err_logs), 1, f"Expected 1 ERR log, got: {err_logs}")

                # 2) Streamed [BOT_ERR] followed by _log_task_deep_details must ALSO emit exactly once
                backend.logs.clear()
                on_line, st = backend._make_bot_stream_handler()
                on_line(f"[BOT_ERR] [Third] (auto_help): {err_msg}\n", False)
                on_line(f"[BOT_ERR] [Third] (auto_help): {err_msg}\n", False)
                backend._log_task_deep_details("Third", "auto_help", t_res, st["streamed_norm"])
                err_logs_2 = [e for e in backend.logs if e.get("cat") == "ERR"]
                self.assertEqual(len(err_logs_2), 1, f"Expected 1 streamed ERR log, got: {err_logs_2}")

    def test_seasonal_hub_instant_cache_fallback_and_lucky_number_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jcache = os.path.join(td, "json cache")
            os.makedirs(jcache, exist_ok=True)
            # Seed cached world season file (matches real heinzy_world_season.json structure)
            with open(os.path.join(jcache, "heinzy_world_season.json"), "w", encoding="utf-8") as fh:
                json.dump({
                    "timestamp": 1795887475.283,
                    "world_season_id": 3,
                    "season_key": "season_4",
                    "server_id": 694,
                    "account_label": "Heinzy2",
                    "season": 2,
                    "config_season": 2,
                }, fh)

            mock_cd = MagicMock()
            mock_cd.find_running_processes.return_value = []
            cfg_path = Path(td) / "bot config.json"

            with (
                patch.object(hub, "HEINZ_DATA_DIR", td),
                patch.object(hub, "DATA_DIR", td),
                patch.object(hub, "client_discovery", mock_cd),
                patch.object(hub, "bot_actions", ba),
                patch.object(hub, "multi_client_bot", mcb),
                patch.object(mcb, "CONFIG_PATH", cfg_path),
            ):
                backend = _make_stub_backend(td)
                ts = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc).timestamp()

                # Instant cold load from cache (0 running clients)
                snap = backend.get_world_events_and_seasonal_hub(force_live=False, now_utc_ts=ts)
                self.assertTrue(snap["ok"])
                self.assertTrue(snap["from_cache"])
                self.assertEqual(len(snap["accounts"]), 1)
                self.assertEqual(snap["accounts"][0]["season"]["theme_name"], "Everfrost Era")
                self.assertEqual(snap["accounts"][0]["season"]["player_season_number"], 2)
                self.assertEqual(snap["lucky_number"]["number"], 2)
                self.assertGreaterEqual(len(snap["world_events"]), 10)

                # Update Lucky Number & elimination pad -> persisted in seasonal_hub_cache.json
                upd = backend.update_lucky_number_state(confirmed_number=7, toggle_failed_number=3, note="Verified live", now_utc_ts=ts)
                self.assertTrue(upd["ok"])
                self.assertEqual(upd["lucky_number"]["number"], 7)
                self.assertEqual(upd["lucky_number"]["failed_numbers"], [3])
                self.assertTrue(os.path.isfile(os.path.join(jcache, "seasonal_hub_cache.json")))

                # Toggle auto-cycle persisted to bot config.json
                t_off = backend.set_seasonal_auto_cycle(False)
                self.assertTrue(t_off["ok"])
                self.assertFalse(t_off["enabled"])
                t_on = backend.set_seasonal_auto_cycle(True)
                self.assertTrue(t_on["ok"])
                self.assertTrue(t_on["enabled"])

                # Route dispatcher
                routed = backend.dispatch_api_route("/api/seasonal_hub", {"force_live": False})
                self.assertTrue(routed["ok"])
                self.assertIn("lucky_number", routed)

                # Claim with no running client fails gracefully
                cl_err = backend.dispatch_api_route("/api/seasonal_claim", {"dry_run": True})
                self.assertFalse(cl_err["ok"])
                self.assertIn("No connected game client", cl_err["error"])

    def test_hub_live_scan_and_seasonal_claim_roundtrip(self) -> None:
        lua_env = r"""
        DataCenter = {
          AccountManager = { curServerId = 694 },
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
          },
          SeasonWeekManager = {
            GetData = function() return { CanReceive = function() return true end } end,
            SendReceiveReward = function() __py_record_mgr('SeasonWeek:SendReceiveReward') end,
          },
          PresentManager = {
            IsOpen = function() return true end,
            info = { todaysend = 3, HasRed = function() return true end },
            HasPresentLevelRed = function() return false end,
            GetEggList = function() return { { luckynum = 3, statusId = 99003 } } end,
            SendGetTodayReward = function() __py_record_mgr('Present:Today') end,
          },
          StatusManager = {
            statusDic = { [99003] = { statusId = 99003, endTime = 1795900000 } },
          },
        }
        """
        lupa_cd, sent_rpcs, mgr_calls, _ = _build_lupa_mock_cd(lua_env)
        lupa_cd.find_running_processes = lambda: [
            {"pid": 5555, "label": "Third", "role": "farm", "name": "Heinzy2", "serverId": 694}
        ]
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "bot config.json"
            with (
                patch.object(hub, "HEINZ_DATA_DIR", td),
                patch.object(hub, "DATA_DIR", td),
                patch.object(hub, "client_discovery", lupa_cd),
                patch.object(hub, "bot_actions", ba),
                patch.object(hub, "multi_client_bot", mcb),
                patch.object(mcb, "CONFIG_PATH", cfg_path),
            ):
                backend = _make_stub_backend(td)
                # 1) Force live scan (strictly read-only!)
                snap = backend.get_world_events_and_seasonal_hub(force_live=True)
                self.assertTrue(snap["ok"])
                self.assertFalse(snap["from_cache"])
                self.assertEqual(snap["live_scanned_count"], 1)
                self.assertEqual(snap["lucky_number"]["number"], 3)
                self.assertEqual(snap["lucky_number"]["source"], "live_client")
                self.assertEqual(sent_rpcs, [])
                self.assertEqual(mgr_calls, [])

                # 2) Dry-run claim (zero mutations!)
                dry = backend.run_seasonal_claim(pid=5555, dry_run=True)
                self.assertTrue(dry["ok"])
                self.assertTrue(dry["dry_run"])
                self.assertEqual(dry["total_claimable"], 2)
                self.assertEqual(mgr_calls, [])

                # 3) Live claim (claims both free items!)
                live = backend.run_seasonal_claim(pid=5555, dry_run=False)
                self.assertTrue(live["ok"])
                self.assertFalse(live["dry_run"])
                self.assertEqual(live["total_claimed"], 2)
                self.assertIn("SeasonWeek:SendReceiveReward", mgr_calls)
                self.assertIn("Present:Today", mgr_calls)

    def test_cross_module_wiring_and_strict_hygiene(self) -> None:
        # Registration parity
        self.assertIn("seasonal_dailies", ba.TASK_REGISTRY)
        self.assertIn("seasonal_dailies", ba.TASK_ORDER)
        self.assertIn("seasonal_dailies", mcb.STAGE_DEFINITIONS[4]["tasks"])
        self.assertIn("seasonal_dailies", hub.HubBackend._RULE_KEYS)
        self.assertIn("seasonal_dailies", [x["key"] for x in hub.TASK_CATALOG])
        dcfg = mcb.default_config()
        self.assertTrue(dcfg["client_defaults"]["main"]["tasks"]["seasonal_dailies"])
        self.assertTrue(dcfg["client_defaults"]["farm"]["tasks"]["seasonal_dailies"])
        self.assertIn("seasonal_dailies", dcfg["client_defaults"]["main"])

        # Summary formatting
        summ = mcb._format_task_summary("seasonal_dailies", {
            "ok": True,
            "dry_run": True,
            "season_label": "Season 2: Everfrost Era",
            "total_claimed": 5,
            "total_claimable": 5,
            "categories_claimed": {"season_pass": 3, "snowman_mania": 2},
        })
        self.assertIn("Everfrost Era", summ)
        self.assertIn("would claim 5", summ)

        # Strict repo hygiene scan on all owned files
        banned_word = "comm" + "ander"
        banned_phrase = "courage " + "badges"
        banned_mdash = "&" + "mdash;"
        banned_ndash = "&" + "ndash;"
        checked_paths = [
            PROJECT_ROOT / "tools" / "bot actions.py",
            PROJECT_ROOT / "tools" / "multi client bot.py",
            PROJECT_ROOT / "launcher" / "heinzhubweb.py",
            PROJECT_ROOT / "tests" / "testSeasonalAndEvents.py",
            PROJECT_ROOT / "tests" / "testPacketContracts.py",
        ]
        v1_hub = PROJECT_ROOT.parent / "V1-LastZ-PC-Master-Overhaul" / "launcher" / "heinzhubweb.py"
        if v1_hub.is_file():
            checked_paths.append(v1_hub)
        for fpath in checked_paths:
            raw_bytes = fpath.read_bytes()
            self.assertNotIn(b"\r\n", raw_bytes, f"CRLF line endings found in {fpath}")
            txt = raw_bytes.decode("utf-8")
            self.assertNotIn("\u2014", txt, f"Em dash found in {fpath}")
            self.assertNotIn("\u2013", txt, f"En dash found in {fpath}")
            self.assertNotIn(banned_mdash, txt.lower(), f"HTML em entity found in {fpath}")
            self.assertNotIn(banned_ndash, txt.lower(), f"HTML en entity found in {fpath}")
            self.assertNotIn(banned_word, txt.lower(), f"Forbidden word found in {fpath}")
            self.assertNotIn(banned_phrase, txt.lower(), f"Forbidden phrase found in {fpath}")


class TestLiveGameRegressions(unittest.TestCase):
    """Regression coverage for the 6 real-game findings from live Alt3Game.exe Everfrost S2 testing."""

    def test_snowman_info_string_key_and_act_id_getters(self) -> None:
        """SnowManManager.snowManInfo['41727'] requires actId arg for IsActInProgress/GetRedCount/GetTaskRedCount."""
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
          },
          SnowManManager = {
            snowManInfo = {
              ["41727"] = { activityId = 41727, level = 3, exp = 240, receiveLevels = {1, 2} }
            },
            IsActInProgress = function(_, aid) return tonumber(aid) == 41727 end,
            GetRedCount = function(_, aid) return tonumber(aid) == 41727 and 5 or 0 end,
            GetTaskRedCount = function(_, aid) return tonumber(aid) == 41727 and 5 or 0 end,
            GetLvRewardCount = function(_, aid) return 0 end,
            GetLogRewardCount = function(_, aid) return 0 end,
            SendGetAllBubbleTaskRewardMessage = function(_, aid)
              __py_record_mgr('SnowMan:Task:' .. tostring(aid))
            end,
          },
        }
        """
        cd_insp, sent_insp, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd_insp, 27024)
        self.assertTrue(insp["ok"])
        self.assertEqual(sent_insp, [])
        sm = insp["categories"]["snowman_mania"]
        self.assertTrue(sm["in_progress"])
        self.assertEqual(sm["act_id"], 41727)
        self.assertIn(41727, sm["act_ids"])
        self.assertEqual(sm["task_red"], 5)
        self.assertEqual(sm["claimable_count"], 5)
        self.assertEqual(sm["level"], 3)
        self.assertEqual(sm["exp"], 240)

        # Dry-run finds all 5 without sending
        cd_dry, rpcs_dry, mgrs_dry, _ = _build_lupa_mock_cd(lua_env)
        dry = ba.run_seasonal_dailies(cd_dry, 27024, {}, {}, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["categories_claimed"]["snowman_mania"], 5)
        self.assertEqual(rpcs_dry, [])
        self.assertEqual(mgrs_dry, [])

        # Live invokes SendGetAllBubbleTaskRewardMessage with actId=41727
        cd_live, _, mgrs_live, _ = _build_lupa_mock_cd(lua_env)
        live = ba.run_seasonal_dailies(cd_live, 27024, {}, {}, dry_run=False)
        self.assertTrue(live["ok"])
        self.assertEqual(live["categories_claimed"]["snowman_mania"], 5)
        self.assertIn("SnowMan:Task:41727", mgrs_live)

    def test_season_pass_info_dic_stage_lv_score_and_red_num(self) -> None:
        """SeasonPassManager.seasonPassInfoDic entry without GetSeasonPassInfo reads CheckCurStageRewardLv/GetCurScore/GetRedNum."""
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
          },
          SeasonPassManager = {
            seasonPassInfoDic = {
              ["70042"] = {
                activityId = 70042,
                CheckCurStageRewardLv = function() return 1 end,
                GetCurScore = function() return 90 end,
                GetRedNum = function() return 2 end,
                GetPassRedCount = function() return 0 end,
                GetTaskRedCount = function() return 0 end,
                GetChallengeRedCount = function() return 0 end,
              }
            },
            ClaimAllLevelRewardsReq = function(_, aid, rt)
              __py_record_mgr('SeasonPass:ClaimAll:' .. tostring(aid) .. ':' .. tostring(rt))
            end,
          },
        }
        """
        cd_insp, sent_insp, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd_insp, 27024)
        self.assertTrue(insp["ok"])
        self.assertEqual(sent_insp, [])
        sp = insp["categories"]["season_pass"]
        self.assertIn(70042, sp["act_ids"])
        self.assertEqual(sp["level"], 1)
        self.assertEqual(sp["exp"], 90)
        self.assertEqual(sp["claimable_count"], 2)

        cd_live, _, mgrs_live, _ = _build_lupa_mock_cd(lua_env)
        live = ba.run_seasonal_dailies(cd_live, 27024, {}, {}, dry_run=False)
        self.assertTrue(live["ok"])
        self.assertEqual(live["categories_claimed"]["season_pass"], 2)
        self.assertIn("SeasonPass:ClaimAll:70042:true", mgrs_live)

    def test_season_timestamps_hq_mastery_hall_and_type120_bag_items(self) -> None:
        """SeasonDataManager ms timestamps, BuildManager.MainLv, Mastery Hall (320000), and type 120 seasonal items."""
        # Server time in harness is 1795889000; start = 1795572000000 ms (3.67 days prior -> Day 4, Week 1), settle = 1801706400000 ms
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
            seasonStartTime = 1795572000000,
            settleTime = 1801706400000,
          },
          BuildManager = {
            MainLv = 27,
            allBuilding = {
              ["u-mh"] = { uuid = "u-mh", itemId = 320000, level = 27, state = 0 },
              ["u-hq"] = { uuid = "u-hq", itemId = 400000, level = 27, state = 0 },
            },
          },
          DesertDataManager = {
            seasonBuildList = {
              { uuid = "u-bio", itemId = 460101, name = "Bio Lab", level = 15, state = 0 },
            },
          },
          ItemData = {
            ItemInfos = {
              ["243114"] = { itemId = 243114, count = 16 },
              ["100001"] = { itemId = 100001, count = 999 },
            },
          },
          ItemTemplateManager = {
            GetItemTemplate = function(_, iid)
              if tonumber(iid) == 243114 then
                return { type = 120, name = "Zazz Snowman" }
              end
              return { type = 1, name = "Regular Wood" }
            end,
          },
        }
        """
        cd, sent_rpcs, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd, 27024)
        self.assertTrue(insp["ok"])
        self.assertEqual(sent_rpcs, [])
        self.assertEqual(insp["hq_level"], 27)
        self.assertEqual(insp["season_start_ts"], 1795572000)
        self.assertEqual(insp["season_end_ts"], 1801706400)
        self.assertEqual(insp["season_day"], 4)
        self.assertEqual(insp["season_week"], 1)
        self.assertEqual(insp["season_days_remaining"], 67)
        self.assertEqual(insp["season_profile"]["season_day"], 4)
        self.assertEqual(insp["season_profile"]["season_days_remaining"], 67)
        self.assertEqual(insp["season_profile"]["duration_day"], 71)
        b_names = {b["name"] for b in insp["buildings"]}
        self.assertIn("Mastery Hall", b_names)
        self.assertIn("Bio Lab", b_names)
        self.assertEqual(insp["resources"].get("Zazz Snowman"), 16)
        self.assertNotIn("Regular Wood", insp["resources"])

    def test_building_upgrades_skips_locked_formation_buildings(self) -> None:
        """run_building_upgrades must reject locked Formation IV (795000) when unlockFormations == 3."""
        def _make_bldg_env(unlock_count: int) -> str:
            return f"""
            DataCenter = {{
              ArmyFormationDataManager = {{
                GetUnlockFormationCount = function() return {unlock_count} end,
                GetFreeFormationCount = function() return {unlock_count} end,
              }},
              BuildQueueManager = {{
                GetQueueList = function()
                  return {{ {{ uuid = 'q1', state = 0, giftId = 0, expireTime = 0 }} }}
                end,
              }},
              BuildTemplateManager = {{
                GetBuildingLevelTemplate = function(_, iid, lv)
                  return {{ time = (tonumber(iid) == 795000 and 10) or (tonumber(iid) == 794000 and 20) or 60 }}
                end,
              }},
              BuildManager = {{
                MainLv = 27,
                MainBuildUuid = 'u-hq',
                allBuilding = {{
                  ['u-f4'] = {{ uuid = 'u-f4', itemId = 795000, level = 0, state = 0, updateTime = 0 }},
                  ['u-f3'] = {{ uuid = 'u-f3', itemId = 794000, level = 15, state = 0, updateTime = 0 }},
                  ['u-lab'] = {{ uuid = 'u-lab', itemId = 403000, level = 20, state = 0, updateTime = 0 }},
                }},
                GetBuildingDataByUuid = function(self, u) return self.allBuilding[u] end,
                GetCanUpgradeBuildUuidList = function() return {{ 'u-f4', 'u-f3', 'u-lab' }} end,
                IsMeetPreconditionbyUuid = function() return true end,
                CheckBuildUpgradeResAndItem = function() return {{ enough = true }} end,
              }},
            }}
            """

        cfg = {
            "building_upgrades": {
                "hq_priority": False,
                "prefer_fastest": True,
                "auto_prerequisites": True,
                "collect_resources": False,
            }
        }
        # unlockFormations == 3: 795000 (fastest, 10s) is LOCKED -> must pick 794000 (20s)
        cd3, _, _, _ = _build_lupa_mock_cd(_make_bldg_env(3))
        res3 = ba.run_building_upgrades(cd3, 27024, {}, cfg, dry_run=True)
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["upgraded"]["itemId"], 794000)

        # unlockFormations == 2: both 795000 (10s) and 794000 (20s) are LOCKED -> must pick 403000 (60s)
        cd2, _, _, _ = _build_lupa_mock_cd(_make_bldg_env(2))
        res2 = ba.run_building_upgrades(cd2, 27024, {}, cfg, dry_run=True)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["upgraded"]["itemId"], 403000)

    def test_stage_machine_aborts_immediately_on_dead_pid(self) -> None:
        """If a task fails with 'unable to find process', stage machine aborts immediately without cascading."""
        invoked: list[str] = []

        def _fake_invoke(ba_mod, cd_mod, pid, snap, ccfg, tname, dry_run=False, shared_ctx=None):
            invoked.append(tname)
            return {"ok": False, "task": tname, "error": f"unable to find process with pid {pid}"}

        cfg_root = mcb.default_config()
        cfg_root["stage_machine"]["inter_stage_delay_seconds"] = 0.0
        cfg_root["stage_machine"]["inter_task_delay_seconds"] = 0.0
        ccfg = cfg_root["client_defaults"]["farm"]
        snap = {"ok": True, "ready": True, "uid": "999001", "name": "DeadClient", "serverId": 694, "shielded": False}
        logger = MagicMock()

        with (
            patch.object(mcb, "_invoke_stage_task", side_effect=_fake_invoke),
            patch.object(mcb, "_save_stage_state"),
        ):
            out = mcb.run_client_stage_machine(
                ba=ba,
                cd=MagicMock(),
                pid=32072,
                label="Main",
                role="farm",
                snap=snap,
                ccfg=ccfg,
                cfg_root=cfg_root,
                shared_ctx={},
                stage_state={"clients": {}},
                task_filter=None,
                dry_run=True,
                logger=logger,
                ignore_cooldowns=True,
            )

        self.assertFalse(out["ok"])
        self.assertTrue(out["aborted_client_closed"])
        self.assertIn("unable to find process", out["aborted_reason"].lower())
        self.assertEqual(out["state_machine"]["final_state"], "ABORTED_CLIENT_CLOSED")
        self.assertEqual(len(invoked), 1, f"Expected immediate abort after 1 dead-PID failure, got: {invoked}")
        self.assertEqual(out["stages"][-1]["status"], "aborted_client_closed")

    def test_hospital_passive_spam_tip_suppression_v2_and_v1(self) -> None:
        """_is_passive_hospital_spam_tip suppresses #390170 / 'You've helped all Allies.' in both V2 and V1."""
        self.assertTrue(hub._is_passive_hospital_spam_tip("You've helped all Allies. (#390170)"))
        self.assertTrue(hub._is_passive_hospital_spam_tip("Help complete (#390170)"))
        self.assertTrue(hub._is_passive_hospital_spam_tip("(390170)"))
        self.assertTrue(hub._is_passive_hospital_spam_tip("   "))
        self.assertFalse(hub._is_passive_hospital_spam_tip("Hospital full, cannot heal more troops"))
        self.assertFalse(hub._is_passive_hospital_spam_tip("Not enough resources to heal"))

        v1_path = PROJECT_ROOT.parent / "V1-LastZ-PC-Master-Overhaul" / "launcher" / "heinzhubweb.py"
        if v1_path.is_file():
            spec = importlib.util.spec_from_file_location("test_v1_hub_spam_mod", str(v1_path))
            v1_mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(v1_mod)
            self.assertTrue(v1_mod._is_passive_hospital_spam_tip("You've helped all Allies. (#390170)"))
            self.assertFalse(v1_mod._is_passive_hospital_spam_tip("Hospital full"))
            for mname in (
                "get_world_events_and_seasonal_hub",
                "get_seasonal_hub",
                "run_seasonal_claim",
                "set_seasonal_auto_cycle",
                "update_lucky_number_state",
                "dispatch_api_route",
            ):
                self.assertTrue(hasattr(v1_mod.HubBackend, mname), f"V1 HubBackend missing {mname}")

    def test_bracket_decoupled_season_theme_rotations(self) -> None:
        """Chronological season_int and active Theme Playset (1..6) resolve independently across rotated server brackets."""
        cases = [
            # (season_int, world_season_id, expected_badge, expected_theme_id, expected_theme_key, expected_rotated, expected_res_bldg)
            (2, 2, "Season 2: Wastes Watcher", 2, "wastes_watcher", True, "Virus Lab"),
            (2, 3, "Season 2: Everfrost Era", 3, "everfrost_era", False, "Bio Lab"),
            (3, 2, "Season 3: Wastes Watcher", 2, "wastes_watcher", True, "Virus Lab"),
            (3, 3, "Season 3: Everfrost Era", 3, "everfrost_era", True, "Bio Lab"),
            (3, 4, "Season 3: Dinosaur Origin", 4, "dinosaur_origin", False, "Resistance Lab"),
            (4, 5, "Season 4: Moonlit Elegy", 5, "moonlit_elegy", False, "Serum Lab"),
            (0, 1, "Pre-Season: Clash of Thrones", 1, "clash_of_thrones", False, ""),
        ]
        for s_int, ws_id, exp_badge, exp_tid, exp_tkey, exp_rot, exp_lab in cases:
            prof = ba.resolve_season_profile(season_int=s_int, world_season_id=ws_id)
            self.assertEqual(prof["player_season_number"], s_int)
            self.assertEqual(prof["badge_text"], exp_badge)
            self.assertEqual(prof["player_season_label"], exp_badge)
            self.assertEqual(prof["theme_id"], exp_tid)
            self.assertEqual(prof["theme_key"], exp_tkey)
            self.assertEqual(prof["bracket_rotated"], exp_rot)
            self.assertEqual(prof["resistance_building"], exp_lab)
            self.assertIsInstance(prof["theme_categories"], list)

        # Priority A: Pre-Season closed forces theme_id=1
        pre = ba.resolve_season_profile(season_int=0, world_season_id=3, is_season_open=False)
        self.assertEqual(pre["theme_id"], 1)
        self.assertEqual(pre["theme_key"], "clash_of_thrones")
        self.assertEqual(pre["badge_text"], "Pre-Season: Clash of Thrones")

        # Priority B: Explicit season_show_name overrides playset ID
        by_name = ba.resolve_season_profile(season_int=2, world_season_id=3, season_show_name="Wastes Watcher")
        self.assertEqual(by_name["theme_id"], 2)
        self.assertEqual(by_name["badge_text"], "Season 2: Wastes Watcher")
        self.assertTrue(by_name["bracket_rotated"])

        # Priority C: show_icon fallback ("UIMain_icon_season3_new2" -> theme 3) & cur_ser_season
        by_icon = ba.resolve_season_profile(cur_ser_season=2, show_icon="UIMain_icon_season3_new2")
        self.assertEqual(by_icon["player_season_number"], 2)
        self.assertEqual(by_icon["theme_id"], 3)
        self.assertEqual(by_icon["theme_key"], "everfrost_era")

        # Priority D: Active theme event act_id > 0 resolves theme; fossil_album with act_id=0 must NOT match
        by_evt = ba.resolve_season_profile(
            season_int=3,
            active_event_categories={
                "fossil_album": {"act_id": 0, "is_open": False, "claimable_count": 0},
                "snowman_mania": {"act_id": 41727, "in_progress": True, "claimable_count": 5},
            },
        )
        self.assertEqual(by_evt["theme_id"], 3)
        self.assertEqual(by_evt["badge_text"], "Season 3: Everfrost Era")
        self.assertTrue(by_evt["bracket_rotated"])

        # seasons_catalog returns all 6 theme profiles with theme_key and theme_id
        sched = ba.build_deterministic_world_events_schedule()
        self.assertEqual(len(sched["seasons_catalog"]), 6)
        self.assertEqual([c["theme_id"] for c in sched["seasons_catalog"]], [1, 2, 3, 4, 5, 6])
        self.assertEqual(
            [c["theme_key"] for c in sched["seasons_catalog"]],
            ["clash_of_thrones", "wastes_watcher", "everfrost_era", "dinosaur_origin", "moonlit_elegy", "archipelago_frontier"],
        )

    def test_live_telemetry_cleanups_fossil_guard_emblem_filter_and_460000_fallback(self) -> None:
        """Verify fossil_album.is_open requires act_id>0, Hero Battlefield emblems excluded, and Building #460000 named."""
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            curSerSeason = 2,
            GetConfigSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            GetActivitySeason = function() return 3 end,
            GetBuildSeason = function() return 3 end,
            GetSeasonPlayType = function() return 3 end,
            GetSeasonShowIcon = function() return "UIMain_icon_season3_new2" end,
            IsSeasonOpen = function() return true end,
          },
          BuildManager = {
            MainLv = 27,
            allBuilding = {
              ["u-460000"] = { uuid = "u-460000", itemId = 460000, level = 14, state = 0 },
            },
          },
          Season4FossilCollectionManager = {
            IsActOpen = function() return true end,
            activityId = 0,
            GetRedCount = function() return 0 end,
          },
          ItemData = {
            ItemInfos = {
              ["183001"] = { itemId = 183001, count = 4 },
              ["183005"] = { itemId = 183005, count = 9 },
              ["243114"] = { itemId = 243114, count = 16 },
              ["243999"] = { itemId = 243999, count = 2 },
            },
          },
          ItemTemplateManager = {
            GetItemTemplate = function(_, iid)
              iid = tonumber(iid)
              if iid == 183001 then return { type = 120, name = "Wings of Dawn" } end
              if iid == 183005 then return { type = 120, name = "Blood Rose" } end
              if iid == 243999 then return { type = 120, name = "Guard of Order Emblem" } end
              if iid == 243114 then return { type = 120, name = "Zazz Snowman" } end
              return { type = 1, name = "Misc" }
            end,
          },
        }
        """
        cd, sent_rpcs, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd, 27024)
        self.assertTrue(insp["ok"])
        self.assertEqual(sent_rpcs, [])
        # Bracket/theme metadata captured from Lua
        prof = insp["season_profile"]
        self.assertEqual(prof["player_season_number"], 2)
        self.assertEqual(prof["theme_id"], 3)
        self.assertEqual(prof["theme_key"], "everfrost_era")
        self.assertEqual(prof["show_icon"], "UIMain_icon_season3_new2")
        self.assertEqual(prof["play_type"], 3)
        # Fossil album false-positive IsActOpen() with act_id=0 must be False
        self.assertFalse(insp["categories"]["fossil_album"]["is_open"])
        self.assertEqual(insp["categories"]["fossil_album"]["act_id"], 0)
        # Hero Battlefield emblems excluded; true seasonal Zazz Snowman kept
        self.assertEqual(insp["resources"].get("Zazz Snowman"), 16)
        self.assertNotIn("Wings of Dawn", insp["resources"])
        self.assertNotIn("Blood Rose", insp["resources"])
        self.assertNotIn("Guard of Order Emblem", insp["resources"])
        # Building #460000 falls back to theme resistance_building ("Bio Lab")
        b_names = {b["name"] for b in insp["buildings"]}
        self.assertIn("Bio Lab", b_names)
        self.assertNotIn("Building #460000", b_names)



class TestEventsTabSidebarAndLiveMapUpgrades(unittest.TestCase):
    """Verify A-Z sidebar order (Overview on top), clean Seasonal vs Events split, HQ<->World lag fix, and live map delta."""

    def test_sidebar_overview_top_then_strict_a_to_z_and_events_seasonal_split(self) -> None:
        for root_dir in (PROJECT_ROOT, PROJECT_ROOT.parent / "V1-LastZ-PC-Master-Overhaul"):
            html_file = root_dir / "launcher" / "web" / "index.html"
            if not html_file.is_file():
                continue
            html = html_file.read_text(encoding="utf-8")
            nav_m = re.search(r'<nav class="nav-list">(.*?)</nav>', html, flags=re.S)
            self.assertIsNotNone(nav_m)
            btns = re.findall(r'<button[^>]*data-view="([^"]+)"[^>]*>.*?<span[^>]*>([^<]+)</span>', nav_m.group(1), flags=re.S)
            self.assertEqual(btns[0][0], "overview")
            rest_labels = [ re.sub(r"&amp;", "&", lbl.strip()) for _, lbl in btns[1:] ]
            self.assertEqual(rest_labels, sorted(rest_labels, key=lambda s: s.lower()), f"Sidebar below Overview not A-Z in {root_dir.name}: {rest_labels}")
            view_ids = [vid for vid, _ in btns]
            self.assertIn("events", view_ids)
            self.assertIn("seasonal", view_ids)

            ev_sec = re.search(r'<section class="view-pane" id="view-events">(.*?)</section>', html, flags=re.S)
            se_sec = re.search(r'<section class="view-pane" id="view-seasonal">(.*?)</section>', html, flags=re.S)
            self.assertIsNotNone(ev_sec)
            self.assertIsNotNone(se_sec)
            # Events holds clocks, World Schedule, Golden Windows & VS (Lucky Number is header-only)
            self.assertIn('id="seasonal-clock-bar"', ev_sec.group(1))
            self.assertNotIn('id="card-lucky-number"', ev_sec.group(1))
            self.assertNotIn('id="events-pane-lucky"', html)
            self.assertNotIn('data-events-tab="lucky"', html)
            self.assertIn('id="seasonal-fp-panel"', ev_sec.group(1))
            self.assertIn('id="seasonal-vs-panel"', ev_sec.group(1))
            self.assertIn('id="events-subtabs"', ev_sec.group(1))
            # Seasonal holds pure Season 1+ progression, account cards, and collapsed themes reference
            self.assertNotIn('id="seasonal-clock-bar"', se_sec.group(1))
            self.assertNotIn('id="card-lucky-number"', se_sec.group(1))
            self.assertIn('id="seasonal-account-cards"', se_sec.group(1))
            self.assertIn('id="seasonal-selected-detail"', se_sec.group(1))
            self.assertIn('id="seasonal-playbook-details"', se_sec.group(1))

    def test_get_live_map_delta_merges_live_camera_and_points_into_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = _make_stub_backend(tmp)
            fake_payload = json.dumps({
                "ok": True,
                "in_world": True,
                "srv": 702,
                "latest_seq": 9,
                "cam_x": 512,
                "cam_y": 488,
                "hq_x": 510,
                "hq_y": 490,
                "p_uid": "u_self",
                "p_name": "TestMain",
                "pts": [
                    {"pt": 6, "idx": 486515, "x": 514, "y": 486, "srv": 702, "uid": "u_enemy_1", "name": "EnemyOne", "tag": "FOE", "lv": 30, "pe": 0},
                    {"pt": 7, "idx": 487516, "x": 515, "y": 487, "srv": 702, "rid": 1506, "occ": False, "ev": ""},
                ],
            })
            fake_cd = MagicMock()
            fake_cd._xlua_loaded.return_value = True
            fake_cd.frida_eval_lua.return_value = (True, fake_payload)
            idx_entry: dict[str, Any] = {
                "sig": ("mock",),
                "built_ts": 1000.0,
                "meta": {"has_world_cache": True, "servers": [702], "deduped_hq_count": 0},
                "hqs": [],
                "dedup_hqs": [],
                "hqs_by_uid": {},
                "hqs_by_server": {},
                "rss": [],
            }
            with (
                patch.object(hub, "client_discovery", fake_cd),
                patch.object(backend, "_discover_running_clients", return_value=[{"pid": 4242, "label": "Main", "role": "main", "server_id": 702}]),
                patch.object(hub, "_WORLD_MAP_INDEX_CACHE", {tmp: idx_entry}),
            ):
                res = backend.get_live_map_delta(since_seq=0)
                self.assertTrue(res["ok"])
                self.assertTrue(res["live"])
                self.assertTrue(res["in_world"])
                self.assertEqual(res["cam"], {"x": 512, "y": 488})
                self.assertEqual(res["hq"]["x"], 510)
                self.assertEqual(res["hq"]["y"], 490)
                self.assertEqual(res["seq"], 9)
                self.assertEqual(res["updated_count"], 2)
                kinds = {p["kind"] for p in res["radar_points"]}
                self.assertEqual(kinds, {"base", "rss"})
                self.assertIn("u_enemy_1", idx_entry["hqs_by_uid"])

    def test_header_lucky_pill_and_removed_uids_and_loc_suffix_stripping_v2_and_v1(self) -> None:
        """Verify persistent #hdr-lucky-pill in .hero-top, openLuckyNumberFromHeader, removed_uids, and (#digits) stripping."""
        for root_dir in (PROJECT_ROOT, PROJECT_ROOT.parent / "V1-LastZ-PC-Master-Overhaul"):
            html_file = root_dir / "launcher" / "web" / "index.html"
            if not html_file.is_file():
                continue
            html = html_file.read_text(encoding="utf-8")
            hdr_m = re.search(r'<header class="hero-header">\s*<div class="hero-top">(.*?)</div>\s*</header>', html, flags=re.S)
            self.assertIsNotNone(hdr_m, f"Missing .hero-top header in {root_dir.name}")
            hdr_inner = hdr_m.group(1)
            idx_brand = hdr_inner.find('class="brand"')
            idx_lucky = hdr_inner.find('id="hdr-lucky-pill"')
            idx_meta = hdr_inner.find('class="topbar-meta"')
            self.assertGreater(idx_brand, -1, f"Missing .brand in {root_dir.name}")
            self.assertGreater(idx_lucky, idx_brand, f"#hdr-lucky-pill must appear after .brand in {root_dir.name}")
            self.assertGreater(idx_meta, idx_lucky, f"#hdr-lucky-pill must appear before .topbar-meta in {root_dir.name}")
            self.assertIn('onclick="openLuckyNumberFromHeader()"', hdr_inner)

            fn_m = re.search(r'function openLuckyNumberFromHeader\s*\(\s*\)\s*\{(.*?)\n\}', html, flags=re.S)
            self.assertIsNotNone(fn_m, f"Missing openLuckyNumberFromHeader in {root_dir.name}")
            self.assertIn('refreshHeaderLuckyPill(true)', fn_m.group(1))
            self.assertNotIn('setEventsSubTab("lucky")', fn_m.group(1))
            self.assertIn("function refreshHeaderLuckyPill(forceLive)", html)
            self.assertIn("function _startHeaderLuckyAutoTrack()", html)

            self.assertIn("function _syncHeaderLuckyPill(ln)", html)
            self.assertIn("res.removed_uids", html)
            self.assertIn("res.world_cache_epoch", html)
            self.assertIn("res.session_id", html)
            self.assertIn("syncLiveMapNow", html)
            self.assertIn("_seasonalLastLiveScanMs", html)
            self.assertIn(r'.replace(/\s*\(#\d+\)/g, "")', html)

        # Verify world-point freshness guard rejects stale/wrong-session/wrong-server points in Lua
        fresh_lua = r"""
        _G._MasterLiveSessionId = "sess_live_42"
        local now = os.time()
        DataCenter = {
          WorldPointManager = {
            allViewPoints = {
              [101] = { pointType = 4, serverId = 702, _liveSessionId = "sess_old_01", _liveSeenAt = now - 5 },
              [102] = { pointType = 4, serverId = 702, _liveSessionId = "sess_live_42", _liveSeenAt = now - 600 },
              [103] = { pointType = 4, serverId = 694, _liveSessionId = "sess_live_42", _liveSeenAt = now - 5 },
              [104] = { pointType = 4, serverId = 702 },
            },
          },
        }
        LuaEntry = {
          Player = {
            GetCurServerId = function() return 702 end,
            GetSelfServerId = function() return 702 end,
          },
        }
        """
        cd_stale, _, _, _ = _build_lupa_mock_cd(fresh_lua)
        snap_stale = ba.snapshot_client(cd_stale, 28952, include_world_count=True)
        self.assertTrue(snap_stale["ok"])
        self.assertFalse(snap_stale["hasWorldPoints"])
        self.assertEqual(snap_stale["worldPointsCount"], 0)

        # Verify mine melee module also wires _is_fresh_world_point into _scan_vp_point
        mm_src = (PROJECT_ROOT / "tools" / "bot mine melee.py").read_text(encoding="utf-8")
        self.assertIn("local function _is_fresh_world_point(", mm_src)
        self.assertIn("_is_fresh_world_point(ptObj, info, snap.serverId, 120)", mm_src)

        # Verify inspect_seasonal_state strips (#digits) localization suffixes from buildings and resources
        lua_env = r"""
        DataCenter = {
          SeasonDataManager = {
            GetSeason = function() return 2 end,
            GetWorldSeason = function() return 3 end,
            IsSeasonOpen = function() return true end,
            GetSeasonShowName = function() return "Everfrost Era (#901122)" end,
          },
          BuildManager = {
            MainLv = 30,
            allBuilding = {
              ["u-gh1"] = { uuid = "u-gh1", itemId = 460201, name = "Bio Greenhouse I (#912439)", level = 7, state = 0 },
              ["u-mh"] = { uuid = "u-mh", itemId = 320000, name = "Mastery Hall (#900545)", level = 1, state = 0 },
            },
          },
          ItemData = {
            ItemInfos = {
              ["243114"] = { itemId = 243114, count = 24 },
            },
          },
          ItemTemplateManager = {
            GetItemTemplate = function(_, iid)
              if tonumber(iid) == 243114 then return { type = 120, name = "Zazz Snowman (#899043)" } end
              return { type = 1, name = "Misc" }
            end,
          },
        }
        """
        cd, _, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd, 28952)
        self.assertTrue(insp["ok"])
        b_names = [b["name"] for b in insp["buildings"]]
        self.assertIn("Bio Greenhouse I", b_names)
        self.assertIn("Mastery Hall", b_names)
        for bn in b_names:
            self.assertNotRegex(bn, r"\(#\d+\)", f"Building name still has (#digits): {bn}")
        self.assertEqual(insp["resources"].get("Zazz Snowman"), 24)
        for rk in insp["resources"].keys():
            self.assertNotRegex(rk, r"\(#\d+\)", f"Resource key still has (#digits): {rk}")

    def test_lucky_number_probe_reads_egg_buff_and_get_all_status_item(self) -> None:
        """Verify inspect_seasonal_state detects live Lucky Rose buff via egg.buff + StatusManager:GetAllStatusItem()."""
        lua_env = r"""
        local now = 1796200000
        UITimeManager = { GetInstance = function() return { GetServerSeconds = function() return now end } end }
        LuaEntry = { Player = { GetUid = function() return "u1" end, GetName = function() return "Tester" end, GetCurServerId = function() return 702 end } }
        DataCenter = {
          PresentManager = {
            IsOpen = function() return true end,
            info = { todaysend = 15 },
            GetEggList = function()
              return {
                { id = 1, type = 4, count = 6, buff = 800001 },
                { id = 7, type = 2, count = 2, buff = 800006 },
                { id = 8, type = 2, count = 3, buff = 800005 },
              }
            end,
          },
          StatusManager = {
            GetAllStatusItem = function()
              return { [590000] = 2147000000000, [800005] = (now + 7200) * 1000 }
            end,
          },
        }
        """
        cd, _, _, _ = _build_lupa_mock_cd(lua_env)
        insp = ba.inspect_seasonal_state(cd, 28953)
        self.assertTrue(insp["ok"])
        lp = insp["lucky_number_probe"]
        self.assertTrue(lp["active_buff_detected"])
        self.assertEqual(lp["detected_lucky_number"], 3)
        self.assertGreater(lp["active_buff_remain_sec"], 7000)

    def test_bot_march_staging_defers_auto_gather_and_skips_when_formations_busy(self) -> None:
        """Verify march-leaving staging defers auto_gather past Stage 5, waits settle delay, and skips busy marches."""
        exec_order: list[str] = []
        free_forms = {"val": 2}

        class FakeBA:
            def snapshot_client(self, cd, pid):
                return {"ok": True, "freeFormations": free_forms["val"], "unlockFormations": 4}

        def fake_invoke(ba_mod, cd_mod, pid, snap, ccfg, tname, dry_run=False, shared_ctx=None):
            exec_order.append(tname)
            if tname == "radar_events":
                free_forms["val"] = 1
                return {"ok": True, "task": tname, "dispatched_count": 1, "dispatched": [{"formationUuid": "f-1"}]}
            return {"ok": True, "task": tname, "dispatched_count": 0}

        proc = {"pid": 99999, "label": "Main", "role": "main"}
        snap = {"ok": True, "uid": "u1", "name": "Main", "serverId": 702, "freeFormations": 2, "unlockFormations": 4, "shielded": True}
        ccfg = {
            "formation_reserve": 1,
            "tasks": {
                "war_safety": True,
                "rf_hq_under_attack": False,
                "hospital_heal": False,
                "mining_event": False,
                "mine_melee_refresh": False,
                "auto_gather": True,
                "troop_training": False,
                "building_upgrades": False,
                "research_queue": False,
                "garage_upgrades": False,
                "hero_progression": False,
                "speedups": False,
                "auto_help": False,
                "alliance_daily": True,
                "radar_events": True,
                "treasure_helicopter": True,
                "trucks": False,
                "bounties": False,
                "bounty_steal": False,
                "arena": False,
                "hero_battlefield": False,
                "area_exploration": False,
                "boomer_runs": False,
                "furylord": False,
                "tyrant_event": False,
                "full_preparedness": False,
                "vip_store_rewards": False,
                "free_recruits": False,
                "daily_tasks_complete": False,
                "daily_claims": False,
                "seasonal_dailies": False,
                "dismiss_popups": False,
            },
        }
        cfg_root = {
            "stage_machine": {
                "include_extended_tasks": True,
                "enforce_cooldowns": False,
                "inter_stage_delay_seconds": 0.0,
                "inter_task_delay_seconds": 0.0,
                "march_settle_delay_sec": 0.01,
                "verify_client_between_stages": False,
            }
        }
        stage_state = {"clients": {}}
        sleeps: list[float] = []
        with (
            patch.object(mcb, "_invoke_stage_task", side_effect=fake_invoke),
            patch.object(mcb, "_save_stage_state", lambda st: None),
            patch.object(mcb, "is_task_completed_today", return_value=(False, "")),
            patch.object(mcb, "record_task_completion_from_result", lambda *a, **k: None),
            patch.object(mcb.time, "sleep", side_effect=lambda s: sleeps.append(float(s))),
        ):
            out = mcb.run_client_stage_machine(
                object(),
                FakeBA(),
                99999,
                "Main",
                "main",
                snap,
                ccfg,
                cfg_root,
                {},
                stage_state,
                dry_run=False,
                ignore_cooldowns=True,
            )
        self.assertTrue(out["ok"])
        self.assertIn("radar_events", exec_order)
        self.assertIn("alliance_daily", exec_order)
        # treasure_helicopter and deferred auto_gather must be skipped cleanly when 0 formations remain above reserve
        self.assertNotIn("treasure_helicopter", exec_order)
        self.assertNotIn("auto_gather", exec_order)
        self.assertEqual(out["tasks"]["treasure_helicopter"]["reason"], "all_formations_busy_staged")
        self.assertEqual(out["tasks"]["auto_gather"]["reason"], "all_formations_busy_staged")
        self.assertTrue(out["tasks"]["auto_gather"].get("deferred_after_stage_5"))
        self.assertIn(0.01, sleeps)


if __name__ == "__main__":
    unittest.main()
