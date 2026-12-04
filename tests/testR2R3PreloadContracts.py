"""R2 Hook/Bridge, R3 Megamind Preload & R4 Guardrail Contract Tests (Milestone M4).

Covers:
1. R2 Hook & Bridge Contracts (`daemon/lastz auto engine daemon.py`,
   `tools/flush game memory.py`, `daemon/apply widescreen smooth map.py`):
   - `attempt_patch` & `flush_memory` route via `frida_eval_lua` (no raw `frida.attach`).
   - `FARM_ECO_LUA_PATCH` `ecoBeat` is closure-free and performs change-only C# writes.
   - `MASTER_LUA_CODE` uses 50x50 spatial bucketing + incremental point counter,
     stops unconditional `_ForceStreamRescan = true` in `sStep()`, caches C# reflection
     `FieldInfo`/boxed ints, memoizes `Material` IDs, caches `Renderer`, reconciles
     `shadowDistance`, throttles `pollHotkeys` & `SaveWorldCacheToDisk`, and uses `rapidjson`.
2. R3 `megamind/` Preload Contracts:
   - Offline `megamind/raw/*.json` integrity & R3 specification proofs.
   - Live `MASTER_LUA_CODE` preload manifest (`_G.WarmReadOnlyEngineCaches`) verification:
     every `DataCenter.*TemplateManager` exists with `msgs == []` & `events == []`,
     every `TableName.*` exists in `enums complete.json` & `xml tables manifest.json`
     and excludes heavy tables, strict exclusions never appear as preload targets,
     and all 7+ readiness checks + `_G._WarmupState` fields are present.
3. R4 Guardrail Contracts:
   - Zero occurrences of R4 prohibited terms across modified/added project files.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from lupa import LuaRuntime

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _read_text(rel_path: str) -> str:
    return (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")


def _extract_python_function_src(src: str, func_name: str) -> str:
    tree = ast.parse(src)
    lines = src.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    return ""


def _extract_lua_block(lua_src: str, header_pattern: str, max_chars: int = 12000) -> str:
    """Extract a Lua function/block starting at header_pattern up to a clean top-level `end` or slice."""
    m = re.search(header_pattern, lua_src)
    if not m:
        return ""
    start = m.start()
    indent_match = re.match(r"^[ \t]*", lua_src[lua_src.rfind("\n", 0, start) + 1 : start])
    base_indent = len(indent_match.group(0)) if indent_match else 0
    lines = lua_src[start : start + max_chars].splitlines()
    collected = [lines[0]]
    for line in lines[1:]:
        collected.append(line)
        stripped = line.lstrip(" \t")
        cur_indent = len(line) - len(stripped)
        if cur_indent <= base_indent and re.match(r"^end\b", stripped):
            break
    return "\n".join(collected)


def _extract_lua_if_true_branch(lua_src: str, if_pattern: str, max_chars: int = 12000) -> str:
    """Extract only the true-branch of a Lua `if ... then ... [else ...] end` block using indentation."""
    m = re.search(if_pattern, lua_src)
    if not m:
        return ""
    start = m.start()
    indent_match = re.match(r"^[ \t]*", lua_src[lua_src.rfind("\n", 0, start) + 1 : start])
    base_indent = len(indent_match.group(0)) if indent_match else 0
    if_block = _extract_lua_block(lua_src, if_pattern, max_chars=max_chars)
    if not if_block:
        return ""
    lines = if_block.splitlines()
    collected = [lines[0]]
    for line in lines[1:]:
        stripped = line.lstrip(" \t")
        cur_indent = len(line) - len(stripped)
        if cur_indent <= base_indent and re.match(r"^(?:else|elseif|end)\b", stripped):
            break
        collected.append(line)
    return "\n".join(collected)


def _strip_lua_comments(lua_code: str) -> str:
    """Strip Lua `--` and `--[[...]]` comments outside string literals, preserving newlines."""
    out: list[str] = []
    i = 0
    n = len(lua_code)
    while i < n:
        ch = lua_code[i]
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = lua_code[i]
                out.append(c)
                i += 1
                if c == "\\" and i < n:
                    out.append(lua_code[i])
                    i += 1
                elif c == quote:
                    break
        elif ch == "-" and i + 1 < n and lua_code[i + 1] == "-":
            m_long = re.match(r"--\[(=*)\[", lua_code[i:])
            if m_long:
                end_pat = "]" + m_long.group(1) + "]"
                end_idx = lua_code.find(end_pat, i + len(m_long.group(0)))
                if end_idx == -1:
                    break
                seg = lua_code[i : end_idx + len(end_pat)]
                out.append("\n" * seg.count("\n"))
                i = end_idx + len(end_pat)
            else:
                nl = lua_code.find("\n", i)
                if nl == -1:
                    break
                i = nl
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extract_r3_warmup_code(master_lua: str) -> tuple[str, str]:
    """Anchor strictly on `function _G.WarmReadOnlyEngineCaches(` and include only its dedicated R3 helpers."""
    m_warm = re.search(r"function\s+_G\.WarmReadOnlyEngineCaches\s*\(", master_lua)
    if not m_warm:
        return "", ""
    warm_start = m_warm.start()
    warm_fn = _extract_lua_block(master_lua, r"function\s+_G\.WarmReadOnlyEngineCaches\s*\(", max_chars=30000)

    # Never cross backwards into StartBackgroundWorldPreloader / sStep / DoSendViewRequest / runCameraStreamer
    boundary = max(
        master_lua.rfind("DoSendViewRequest", 0, warm_start),
        master_lua.rfind("StartBackgroundWorldPreloader", 0, warm_start),
        master_lua.rfind("TriggerFullMapLoad", 0, warm_start),
        master_lua.rfind("runCameraStreamer", 0, warm_start),
    )
    search_from = 0 if boundary == -1 else boundary
    helper_positions = []
    for pat in (
        r"_G\._hzPreloadDone\b",
        r"_G\._WarmupState\b",
        r"local\s+function\s+_checkPreloadReadiness\s*\(",
        r"local\s+function\s+_warmXmlTable\s*\(",
    ):
        mh = re.search(pat, master_lua[search_from:warm_start])
        if mh:
            helper_positions.append(search_from + mh.start())
    helper_start = min(helper_positions) if helper_positions else warm_start
    r3_block = master_lua[helper_start:warm_start] + warm_fn
    return warm_fn, r3_block


def _extract_master_lua_code() -> str:
    src = _read_text("daemon/apply widescreen smooth map.py")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "MASTER_LUA_CODE":
                    return ast.literal_eval(node.value)
    raise AssertionError("MASTER_LUA_CODE not found in daemon/apply widescreen smooth map.py")


def _extract_farm_eco_lua_patch() -> str:
    src = _read_text("daemon/lastz auto engine daemon.py")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "FARM_ECO_LUA_PATCH":
                    return ast.literal_eval(node.value)
    raise AssertionError("FARM_ECO_LUA_PATCH not found in daemon/lastz auto engine daemon.py")


def _extract_lua_string_array(lua_src: str, var_name: str) -> list[str]:
    """Extract all quoted string literals from `local <var_name> = { ... }`."""
    m = re.search(rf"\blocal\s+{re.escape(var_name)}\s*=\s*\{{(.*?)\}}", lua_src, flags=re.S)
    if not m:
        return []
    return re.findall(r'["\']([A-Za-z0-9_]+)["\']', m.group(1))


def _lua_to_py(val: Any) -> Any:
    """Recursively convert lupa Lua tables into plain Python dicts/lists for JSON encoding."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if hasattr(val, "items"):
        items = list(val.items())
        if not items:
            return {}
        if all(isinstance(k, int) and k >= 1 for k, _ in items):
            keys = sorted(k for k, _ in items)
            if keys == list(range(1, len(keys) + 1)):
                return [_lua_to_py(val[k]) for k in keys]
        return {str(k): _lua_to_py(v) for k, v in items}
    return str(val)


def _py_to_lua(lua: LuaRuntime, val: Any) -> Any:
    """Recursively convert plain Python dicts/lists into Lua tables."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, list):
        tbl = lua.table()
        for idx, item in enumerate(val, start=1):
            tbl[idx] = _py_to_lua(lua, item)
        return tbl
    if isinstance(val, dict):
        tbl = lua.table()
        for k, v in val.items():
            tbl[k] = _py_to_lua(lua, v)
        return tbl
    return str(val)


def _boot_master_lua_in_lupa(
    master_lua: str,
    *,
    cache_dir: str | None = None,
    active_sid: int = 702,
    pre_lua: str = "",
) -> tuple[LuaRuntime, Any]:
    """Boot the real MASTER_LUA_CODE inside an isolated lupa LuaRuntime with mock Unity/XLua stubs."""
    lua = LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()

    def _rjson_encode(obj: Any) -> str:
        return json.dumps(_lua_to_py(obj))

    def _rjson_decode(raw: str) -> Any:
        return _py_to_lua(lua, json.loads(str(raw)))

    rjson_mod = lua.table_from({"encode": _rjson_encode, "decode": _rjson_decode})
    g["_test_rjson_mod"] = rjson_mod
    g["_test_active_sid"] = int(active_sid)
    if cache_dir is not None:
        g["_MasterCacheDirOverride"] = str(cache_dir).replace("\\", "/")

    lua.execute(
        r"""
        package.loaded.rapidjson = _test_rjson_mod
        TileCountX = 1000
        typeof = function(x) return x end

        local function _makeVec(x, y, z)
            return { x = x or 0, y = y or 0, z = z or 0 }
        end
        local _vecMt = { __call = function(_, x, y, z) return _makeVec(x, y, z) end }
        local Vec2 = setmetatable({ zero = _makeVec(0, 0, 0) }, _vecMt)
        local Vec3 = setmetatable({ one = _makeVec(1, 1, 1), zero = _makeVec(0, 0, 0) }, _vecMt)

        CS = {
            UnityEngine = {
                Application = { targetFrameRate = 60, runInBackground = true, backgroundLoadingPriority = 0 },
                QualitySettings = {
                    vSyncCount = 1, maxQueuedFrames = 2, shadowDistance = 35.0,
                    asyncUploadTimeSlice = 4, asyncUploadBufferSize = 16,
                    realtimeReflectionProbes = true, antiAliasing = 0,
                    anisotropicFiltering = 0, shadows = 0, shadowResolution = 0,
                    masterTextureLimit = 0, lodBias = 1.0,
                },
                AnisotropicFiltering = { ForceEnable = 2 },
                ShadowQuality = { Disable = 0, All = 2 },
                ShadowResolution = { High = 2 },
                ThreadPriority = { High = 4 },
                AnimatorCullingMode = { CullUpdateTransforms = 1 },
                ParticleSystemCullingMode = { Pause = 0 },
                Rendering = {
                    ShadowCastingMode = { Off = 0 },
                    GraphicsSettings = { currentRenderPipeline = nil },
                },
                Camera = { main = nil },
                Renderer = {},
                Animator = {},
                ParticleSystem = {},
                Vector2 = Vec2,
                Vector3 = Vec3,
                Time = { frameCount = 1 },
                Screen = { width = 1920, height = 1080 },
                KeyCode = { F1 = 1, F2 = 2, F3 = 3, F4 = 4, F5 = 5, F6 = 6, Home = 7 },
                Input = { GetKey = function() return false end },
            },
            System = {
                Reflection = { BindingFlags = { Public = 16, NonPublic = 32, Instance = 4 } },
                Convert = { ToInt32 = function(v) return math.floor(tonumber(v) or 0) end },
                Enum = { ToObject = function(_, v) return v end },
            },
            AutoAdjustLod = {},
            SceneManager = { World = nil },
            GameEntry = {},
            ShaderManager = {},
            ResourceManager = { PreloadType = {} },
        }

        _G._testTimerQueue = {}
        local _tmInst = {}
        function _tmInst:DelayInvoke(fn, delay)
            _G._testTimerQueue[#_G._testTimerQueue + 1] = { fn = fn, delay = delay }
        end
        TimerManager = {
            GetInstance = function() return _tmInst end,
        }

        DataCenter = {
            WorldPointManager = {
                aoiServerId = _test_active_sid,
                isInit = false,
                allViewPoints = {},
                allObj = {},
                toBuildSet = {},
                lodLv = 4,
                GetServerLod = function() return 0 end,
            },
        }
        SceneManager = { CurrSceneID = 1, World = nil }
        LuaEntry = {
            m_isStartGame = true,
            isInitDB = true,
            Player = {
                uid = "uid_test_1",
                GetSelfServerId = function() return _test_active_sid end,
            },
        }
        LocalController = {
            instance = function()
                return {
                    HasTableInMem = function() return false end,
                    isTableLoaded = function() return false end,
                    getTable = function(_, name) return { _name = name } end,
                }
            end,
        }
        UIManager = {
            GetInstance = function() return { __cProjectStateReady = true } end,
        }
        TableName = {}
        """
    )
    if pre_lua:
        lua.execute(pre_lua)

    payload = master_lua.replace("__FORCE_FULL_LOAD_FLAG__", "false")
    lua.execute(payload)
    return lua, g


class TestR2HookAndBridgeContracts(unittest.TestCase):
    """R2 Hook, Frida Bridge, Spatial Bucketing, Reflection Cache & GC Contracts."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.daemon_src = _read_text("daemon/lastz auto engine daemon.py")
        cls.flush_src = _read_text("tools/flush game memory.py")
        cls.master_lua = _extract_master_lua_code()

    def test_daemon_attempt_patch_uses_frida_eval_lua(self) -> None:
        """attempt_patch() and attempt_farm_eco_patch() must route via frida_eval_lua (no raw frida.attach)."""
        fn_src = _extract_python_function_src(self.daemon_src, "attempt_patch")
        self.assertTrue(fn_src, "attempt_patch() not found")
        self.assertIn("frida_eval_lua", fn_src)
        self.assertNotIn("frida.attach(", fn_src)

        farm_fn_src = _extract_python_function_src(self.daemon_src, "attempt_farm_eco_patch")
        self.assertTrue(farm_fn_src, "attempt_farm_eco_patch() not found")
        self.assertIn("frida_eval_lua", farm_fn_src)
        self.assertNotIn("frida.attach(", farm_fn_src)

    def test_flush_game_memory_uses_frida_eval_lua(self) -> None:
        """flush_memory() in tools/flush game memory.py must route via frida_eval_lua (no raw frida.attach)."""
        fn_src = _extract_python_function_src(self.flush_src, "flush_memory")
        self.assertTrue(fn_src, "flush_memory() not found")
        self.assertIn("frida_eval_lua", fn_src)
        self.assertNotIn("frida.attach(", fn_src)

    def test_farm_eco_lua_patch_closure_free_and_change_only(self) -> None:
        """FARM_ECO_LUA_PATCH ecoBeat & _ecoTickWork must be closure-free, change-only, and recover FPS drift."""
        eco_block = _extract_lua_block(self.daemon_src, r"local function ecoBeat\s*\(")
        self.assertTrue(eco_block, "ecoBeat() not found in FARM_ECO_LUA_PATCH")
        self.assertNotIn(
            "pcall(function()",
            eco_block,
            "ecoBeat() must not allocate an anonymous pcall(function() ... end) closure every 1.0s tick",
        )
        self.assertIn("pcall(_ecoTickWork)", eco_block, "ecoBeat() must delegate to _ecoTickWork")

        tick_work = _extract_lua_block(self.daemon_src, r"local function _ecoTickWork\s*\(")
        self.assertTrue(tick_work, "_ecoTickWork() not found in FARM_ECO_LUA_PATCH")
        self.assertNotIn(
            "pcall(function()",
            tick_work,
            "_ecoTickWork() must remain closure-free on every 1.0s tick",
        )
        self.assertRegex(
            tick_work,
            re.compile(r"app\.targetFrameRate\s*~=\s*tfps"),
            "_ecoTickWork() must detect in-scene FPS drift via `app.targetFrameRate ~= tfps`",
        )

        apply_block = _extract_lua_block(self.daemon_src, r"local function applyFarmPerfSettings\s*\(")
        self.assertTrue(apply_block, "applyFarmPerfSettings() not found")
        # Verify change-only guards on Application / QualitySettings writes
        self.assertRegex(apply_block, re.compile(r"app\.runInBackground\s*~=\s*true"))
        self.assertRegex(apply_block, re.compile(r"qs\.softParticles\s*~=\s*false"))
        self.assertRegex(apply_block, re.compile(r"qs\.realtimeReflectionProbes\s*~=\s*false"))

        # Behavioral lupa check: external FPS reset is recovered by _ecoTickWork on next ecoBeat
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            r"""
            _G._ecoQueue = {}
            CS = {
                UnityEngine = {
                    Application = { isFocused = true, targetFrameRate = 60, runInBackground = false },
                    Screen = { width = 1280, height = 720 },
                    QualitySettings = {
                        vSyncCount = 1, shadows = 2, antiAliasing = 4,
                        softParticles = true, realtimeReflectionProbes = true,
                    },
                    ShadowQuality = { Disable = 0 },
                },
            }
            SceneManager = { CurrSceneID = 1 }
            LuaEntry = { Player = { uid = "farm_uid_1" } }
            DataCenter = { AllianceHelpDataManager = { GetHelpNum = function() return 0 end } }
            local tm = {}
            function tm:DelayInvoke(fn, delay)
                _G._ecoQueue[#_G._ecoQueue + 1] = fn
            end
            TimerManager = { GetInstance = function() return tm end }
            """
        )
        res = lua.execute(_extract_farm_eco_lua_patch())
        self.assertTrue(str(res).startswith("SUCCESS_FARM_SMART_FPS_"))
        self.assertEqual(lua.eval("CS.UnityEngine.Application.targetFrameRate"), 120)
        # Simulate game engine resetting targetFrameRate in-scene while focus/width/scene stay unchanged
        lua.execute("CS.UnityEngine.Application.targetFrameRate = 30")
        lua.execute("local fn = table.remove(_G._ecoQueue, 1); fn()")
        self.assertEqual(
            lua.eval("CS.UnityEngine.Application.targetFrameRate"),
            120,
            "_ecoTickWork() failed to recover targetFrameRate after in-scene FPS drift",
        )

    def test_master_engine_spatial_bucketing_and_incremental_count(self) -> None:
        """MASTER_LUA_CODE _streamWork must use 50x50 spatial bucketing (not pairs(allViewPoints)) and incremental count."""
        # Spatial bucket size 50 & grid structure
        self.assertRegex(
            self.master_lua,
            re.compile(r"(BUCKET_SIZE|spatialBucket|gridBucket|GridBuckets)\s*=|math\.floor\([^)]*/\s*50\s*\)"),
            "MASTER_LUA_CODE must implement 50x50 spatial grid bucketing",
        )
        streamer_block = _extract_lua_block(self.master_lua, r"local function runCameraStreamer\s*\(")
        self.assertTrue(streamer_block, "runCameraStreamer() not found")
        self.assertIn("pcall(_streamWork)", streamer_block, "runCameraStreamer() must delegate to _streamWork")
        self.assertNotIn("pcall(function()", streamer_block, "runCameraStreamer() must be closure-free")

        stream_work = _extract_lua_block(self.master_lua, r"local function _streamWork\s*\(")
        self.assertTrue(stream_work, "_streamWork() not found in MASTER_LUA_CODE")
        self.assertIn("_MasterSpatialGrid", stream_work, "_streamWork() must iterate _G._MasterSpatialGrid")
        self.assertIn("BUCKET_SIZE", stream_work, "_streamWork() must compute bucket bounds using BUCKET_SIZE")
        self.assertRegex(
            stream_work,
            re.compile(r"pairs\s*\(\s*bucket\s*\)"),
            "_streamWork() must iterate points inside nearby spatial buckets",
        )
        self.assertNotRegex(
            stream_work,
            re.compile(r"pairs\s*\(\s*(?:curMgr|mgr)\.allViewPoints\s*\)"),
            "_streamWork() must iterate nearby spatial buckets instead of scanning all 73k curMgr.allViewPoints",
        )
        overlay_block = _extract_lua_block(self.master_lua, r"function _G\.RefreshMasterOverlayUI\s*\(")
        self.assertTrue(overlay_block, "RefreshMasterOverlayUI() not found")
        self.assertNotIn(
            "SafeTableCount(mgr.allViewPoints)",
            overlay_block,
            "RefreshMasterOverlayUI() must use incremental point count instead of O(73k) SafeTableCount(mgr.allViewPoints)",
        )

    def test_master_engine_no_unconditional_force_stream_rescan_in_sstep(self) -> None:
        """sStep() must not unconditionally set _G._ForceStreamRescan = true on every sector tick."""
        sstep_block = _extract_lua_block(self.master_lua, r"local function sStep\s*\(")
        self.assertTrue(sstep_block, "sStep() not found in MASTER_LUA_CODE")
        # Check inside the active `if sIdx <= #allSectors then ... else` branch (indentation-aware)
        sector_branch = _extract_lua_if_true_branch(sstep_block, r"if\s+sIdx\s*<=\s*#allSectors\s+then")
        self.assertTrue(sector_branch, "if sIdx <= #allSectors then branch not found in sStep()")
        self.assertNotIn(
            "_G._ForceStreamRescan = true",
            sector_branch,
            "sStep() must not force a full rescan on every sector tick",
        )

    def test_master_engine_cached_reflection_material_renderer_and_shadow_reconciled(self) -> None:
        """Verify cached reflection FieldInfo/ints, memoized Material IDs, cached Renderer, and reconciled shadowDistance."""
        # 1. Reflection FieldInfo / boxed int caching (accepts either pre-populated rc.* or nil-guarded lazy-once init)
        expand_block = _extract_lua_block(self.master_lua, r"local function expandAdjuster\s*\(")
        self.assertTrue(expand_block, "expandAdjuster() not found")
        self.assertIn("rc.adjSettingsField", expand_block, "expandAdjuster() must use cached rc.adjSettingsField")
        self.assertIn("boxedInts", expand_block, "expandAdjuster() must reuse cached rc.boxedInts")
        self.assertNotIn("ToInt32", expand_block, "expandAdjuster() must not box Int32s per call")

        has_settings_lookup = bool(
            re.search(r'GetType\s*\(\s*\)\s*:\s*GetField\s*\(\s*["\']settings["\']', expand_block)
        )
        if has_settings_lookup:
            # Lazy-once init inside expandAdjuster must be nil-guarded and stored in rc.adjSettingsField before the loop
            for_pos = expand_block.find("for i = 0")
            settings_pos = expand_block.find('"settings"')
            self.assertTrue(
                for_pos == -1 or settings_pos < for_pos,
                "expandAdjuster() must not call GetField('settings') inside the settings loop",
            )
            self.assertRegex(
                expand_block,
                re.compile(
                    r"if\b[^\n]*(?:==\s*nil|nil\s*==)[^\n]*then.*?GetField\s*\(\s*[\"']settings[\"'].*?rc\.adjSettingsField\s*=",
                    re.S,
                ),
                "expandAdjuster() calls GetField('settings') without a nil-guarded lazy rc.adjSettingsField cache!",
            )
        else:
            # Pre-populated outside expandAdjuster
            self.assertIn("adjSettingsField", self.master_lua)

        if re.search(r'GetField\s*\(\s*["\']targets["\']', expand_block):
            self.assertRegex(
                expand_block,
                re.compile(
                    r"if\b[^\n]*(?:==\s*nil|nil\s*==)[^\n]*then.*?GetField\s*\(\s*[\"']targets[\"'].*?rc\.adjTargetsField\s*=",
                    re.S,
                ),
                "expandAdjuster() calls GetField('targets') without a nil-guarded lazy rc.adjTargetsField cache!",
            )

        # 2. Material instance ID memoization in optimizeInstance
        opt_block = _extract_lua_block(self.master_lua, r"local function optimizeInstance\s*\(")
        self.assertTrue(opt_block, "optimizeInstance() not found")
        self.assertRegex(
            opt_block,
            re.compile(r"GetInstanceID\s*\("),
            "optimizeInstance() must memoize seen Material instance IDs via GetInstanceID()",
        )

        # 3. Cached Renderer in SetProtectRenderVisible (extract from unsliced master_lua to preserve base_indent)
        prot_block = _extract_lua_block(self.master_lua, r"wbo\.SetProtectRenderVisible\s*=\s*function")
        self.assertTrue(prot_block, "SetProtectRenderVisible hook not found")
        self.assertNotIn("fastBuildLodChange", prot_block, "prot_block overflowed past SetProtectRenderVisible")
        self.assertLess(len(prot_block), 4000, "prot_block unexpectedly large; check indentation extraction")
        self.assertRegex(
            prot_block,
            re.compile(r"_cachedProtect(?:Renderer)?|_protectRenderer|_cachedRenderer|_prRenderer|_prMesh|\._renderer\b"),
            "SetProtectRenderVisible must cache the Renderer component on self instead of calling GetComponent every call",
        )

        # 4. Reconciled shadowDistance between ApplyLastZWorldMaster and _hbWork() (plus closure-free hb())
        hb_block = _extract_lua_block(self.master_lua, r"local function hb\s*\(")
        self.assertTrue(hb_block, "hb() not found")
        self.assertIn("pcall(_hbWork)", hb_block, "hb() must delegate to _hbWork")
        self.assertNotIn("pcall(function()", hb_block, "hb() must be closure-free")

        hb_work = _extract_lua_block(self.master_lua, r"local function _hbWork\s*\(")
        self.assertTrue(hb_work, "_hbWork() not found in MASTER_LUA_CODE")
        self.assertIn(
            "shadowDistance = 120.0",
            hb_work,
            "_hbWork() must actively maintain shadowDistance = 120.0",
        )
        self.assertNotIn(
            "shadowDistance = 35.0",
            hb_work,
            "_hbWork() must reconcile shadowDistance with ApplyLastZWorldMaster (120.0), not reset to 35.0",
        )

        # 5. Idempotent SetGraphicQuality wrapper guard (MEDIUM #5)
        self.assertIn("qsu._origSetGraphicQuality", self.master_lua)

    def test_master_engine_throttled_hotkeys_disk_save_and_rapidjson(self) -> None:
        """pollHotkeys must be throttled (>=0.04s), SaveWorldCacheToDisk dirty-throttled, and rapidjson used."""
        hk_block = _extract_lua_block(self.master_lua, r"local function pollHotkeys\s*\(")
        self.assertTrue(hk_block, "pollHotkeys() not found")
        m_delay = re.search(r"DelayInvoke\s*\(\s*pollHotkeys\s*,\s*([0-9.]+)\s*\)", hk_block)
        self.assertIsNotNone(m_delay, "DelayInvoke(pollHotkeys, ...) not found")
        self.assertGreaterEqual(float(m_delay.group(1)), 0.04, "pollHotkeys should be throttled from 40Hz (0.025s) to >= 0.04s")

        save_block = _extract_lua_block(self.master_lua, r"function _G\.SaveWorldCacheToDisk\s*\(")
        self.assertTrue(save_block, "SaveWorldCacheToDisk() not found")
        self.assertRegex(
            save_block,
            re.compile(r"dirty|lastSave|Throttle|SaveInterval", re.I),
            "SaveWorldCacheToDisk must be dirty-gated / throttled",
        )
        self.assertIn("rapidjson", self.master_lua)
        self.assertRegex(
            self.master_lua,
            re.compile(r"\b(?:rjson|rapidjson|rj)\.encode\b"),
            "MASTER_LUA_CODE must encode JSON via rapidjson (rjson/rapidjson/rj.encode)",
        )

    def test_lua_save_world_cache_to_disk_wb_rollback_and_throttle(self) -> None:
        """lupa: SaveWorldCacheToDisk uses 'wb', rolls back on os.rename failure, and enforces 20s throttle."""
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            target_file = cache_dir / "world_map_cache_s702.json"
            original_sentinel = '{"1001":{"pointType":6,"sentinel":"KEEP_ME_INTACT"}}'
            target_file.write_text(original_sentinel, encoding="utf-8")

            lua, g = _boot_master_lua_in_lupa(self.master_lua, cache_dir=str(cache_dir), active_sid=702)

            # Instrument io.open modes, controllable clock, and os.rename fault injection
            lua.execute(
                r"""
                _G._testOpenModes = {}
                _G._testClock = 1000
                _G._testFailTmpRename = false
                _G._testFailBakRename = false
                local _origOpen = io.open
                io.open = function(path, mode)
                    _G._testOpenModes[#_G._testOpenModes + 1] = { path = path, mode = mode }
                    return _origOpen(path, mode)
                end
                os.time = function() return _G._testClock end
                local _origRename = os.rename
                os.rename = function(src, dst)
                    if _G._testFailTmpRename and tostring(src):sub(-4) == ".tmp" then
                        return nil, "locked"
                    end
                    if _G._testFailBakRename and tostring(dst):sub(-4) == ".bak" then
                        return nil, "locked"
                    end
                    return _origRename(src, dst)
                end
                """
            )

            # 1. Backup-rename-restore rollback when tmp -> target os.rename returns (nil, "locked")
            lua.execute(
                r"""
                _G._PersistentWorldPointCacheByServer[702] = {
                    [1001] = { pointType = 6, name = "Alpha_New_Long_Payload_1234567890" },
                    [1002] = { pointType = 6, name = "Beta_New_Long_Payload_1234567890" },
                }
                _G._WorldCacheDirtyCount[702] = 7
                _G._WorldCacheLoadedOk[702] = true
                _G._WorldCacheLastSaveTs[702] = 0
                _G._testFailTmpRename = true
                _G.SaveWorldCacheToDisk(702, true)
                _G._testFailTmpRename = false
                """
            )
            self.assertEqual(
                target_file.read_text(encoding="utf-8"),
                original_sentinel,
                "Original cache file must be restored intact when os.rename(tmp, target) returns (nil, 'locked')",
            )
            leftovers = [p.name for p in cache_dir.iterdir() if p.suffix in (".tmp", ".bak")]
            self.assertEqual(leftovers, [], f"Rollback leaked temporary/backup files: {leftovers}")
            self.assertEqual(
                lua.eval("_G._WorldCacheDirtyCount[702]"),
                7,
                "_WorldCacheDirtyCount must remain dirty after failed rename",
            )
            self.assertEqual(lua.eval("_G._WorldCacheLastSaveTs[702]"), 0)

            # Verify binary "wb" mode was used for tmp write (never text "w")
            write_modes = lua.eval(
                r"""
                (function()
                    local out = {}
                    for i = 1, #_G._testOpenModes do
                        local rec = _G._testOpenModes[i]
                        if tostring(rec.path):sub(-4) == ".tmp" then
                            out[#out + 1] = rec.mode
                        end
                    end
                    return table.concat(out, ",")
                end)()
                """
            )
            self.assertEqual(write_modes, "wb", f"Expected tmp write mode 'wb', got: {write_modes!r}")

            # 2. Failure when moving existing file -> .bak also keeps original intact, cleans .tmp, keeps dirty
            lua.execute(
                r"""
                _G._testFailBakRename = true
                _G.SaveWorldCacheToDisk(702, true)
                _G._testFailBakRename = false
                """
            )
            self.assertEqual(target_file.read_text(encoding="utf-8"), original_sentinel)
            leftovers_bak = [p.name for p in cache_dir.iterdir() if p.suffix in (".tmp", ".bak")]
            self.assertEqual(leftovers_bak, [], f"Failed backup rename leaked files: {leftovers_bak}")
            self.assertEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 7)

            # 3. Clean forced save succeeds at t=1000 and resets dirty count
            lua.execute("_G.SaveWorldCacheToDisk(702, true)")
            self.assertEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 0)
            self.assertEqual(lua.eval("_G._WorldCacheLastSaveTs[702]"), 1000)
            saved_json = json.loads(target_file.read_text(encoding="utf-8"))
            self.assertIn("1001", saved_json)
            self.assertIn("1002", saved_json)
            self.assertEqual([p.name for p in cache_dir.iterdir() if p.suffix in (".tmp", ".bak")], [])

            # 4. 20s minimum interval throttle on non-forced saves (even when dirty >= 150!)
            lua.execute(
                r"""
                _G._PersistentWorldPointCacheByServer[702][1003] = { pointType = 6, name = "Gamma_Throttled" }
                _G._WorldCacheDirtyCount[702] = 500
                _G._testClock = 1010
                _G.SaveWorldCacheToDisk(702, false)
                """
            )
            self.assertEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 500, "Save at +10s must be throttled")
            self.assertEqual(lua.eval("_G._WorldCacheLastSaveTs[702]"), 1000)
            self.assertNotIn("1003", json.loads(target_file.read_text(encoding="utf-8")))

            lua.execute(
                r"""
                _G._testClock = 1019
                _G.SaveWorldCacheToDisk(702, false)
                """
            )
            self.assertEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 500, "Save at +19s must still be throttled")

            lua.execute(
                r"""
                _G._testClock = 1020
                _G.SaveWorldCacheToDisk(702, false)
                """
            )
            self.assertEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 0, "Save at +20s must flush cleanly")
            self.assertEqual(lua.eval("_G._WorldCacheLastSaveTs[702]"), 1020)
            self.assertIn("1003", json.loads(target_file.read_text(encoding="utf-8")))

    def test_lua_resolve_cache_server_id_fallback(self) -> None:
        """lupa: ResolveCacheServerId must fall back nil and 0 to GetActiveWorldServerId() (never staying 0)."""
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            s702_file = cache_dir / "world_map_cache_s702.json"
            s0_file = cache_dir / "world_map_cache.json"

            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=str(cache_dir), active_sid=702)

            # Seed bucket 702 and trigger SaveWorldCacheToDisk(nil, true) & SaveWorldCacheToDisk(0, true)
            lua.execute(
                r"""
                _G._PersistentWorldPointCacheByServer[702] = {
                    [500501] = { pointType = 6, serverId = 702, name = "FallbackNil" }
                }
                _G._WorldCacheDirtyCount[702] = 1
                _G._WorldCacheLoadedOk[702] = true
                _G.SaveWorldCacheToDisk(nil, true)
                """
            )
            self.assertTrue(s702_file.is_file(), "SaveWorldCacheToDisk(nil, true) must resolve to world_map_cache_s702.json")
            self.assertFalse(s0_file.exists(), "SaveWorldCacheToDisk(nil, true) must NOT write world_map_cache.json (sid=0)")

            # Now test serverId = 0 with aoiServerId = 0 so it falls through to LuaEntry.Player:GetSelfServerId() -> 702
            lua.execute(
                r"""
                DataCenter.WorldPointManager.aoiServerId = 0
                _G._PersistentWorldPointCacheByServer[702][500502] = { pointType = 6, serverId = 702, name = "FallbackZero" }
                _G._WorldCacheDirtyCount[702] = 1
                _G.SaveWorldCacheToDisk(0, true)
                """
            )
            self.assertFalse(s0_file.exists(), "SaveWorldCacheToDisk(0, true) must NOT fall back to sid=0")
            saved = json.loads(s702_file.read_text(encoding="utf-8"))
            self.assertIn("500502", saved, "SaveWorldCacheToDisk(0, true) must write to world_map_cache_s702.json")

            # Clear in-memory caches: RestoreWorldMapCache(0) must NOT auto-load stale disk JSON,
            # while explicit LoadWorldCacheFromDisk(0) resolves 0 -> 702 and populates s702 cleanly.
            lua.execute(
                r"""
                _G._PersistentWorldPointCacheByServer = {}
                _G._PersistentDesertCacheByServer = {}
                DataCenter.WorldPointManager.allViewPoints = {}
                _G.RestoreWorldMapCache(0)
                """
            )
            self.assertIsNotNone(lua.eval("_G._PersistentWorldPointCacheByServer[702]"))
            self.assertIsNone(lua.eval("_G._PersistentWorldPointCacheByServer[0]"))
            self.assertIsNone(
                lua.eval("DataCenter.WorldPointManager.allViewPoints[500502]"),
                "RestoreWorldMapCache must NOT auto-load stale disk cache into live WorldPointManager",
            )
            lua.execute(
                r"""
                _G.LoadWorldCacheFromDisk(0)
                _G.RestoreWorldMapCache(0)
                """
            )
            self.assertIsNotNone(lua.eval("DataCenter.WorldPointManager.allViewPoints[500502]"))

    def test_lua_remove_point_info_purge_and_v80_to_v81_hot_upgrade(self) -> None:
        """lupa: v8.0->v8.1 hot-upgrade avoids double-wrap and RemovePointInfo purges ptCache & desertCache."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)

            # Simulate an already-hooked v8.0 prototype + QualitySettingUtil before running v8.1 ApplyLastZWorldMaster
            lua.execute(
                r"""
                _G._baseAddCalls = 0
                _G._baseAddDesertCalls = 0
                _G._baseRemoveCalls = 0
                _G._baseQsuCalls = 0

                local baseAdd = function(self, idx, info)
                    _G._baseAddCalls = _G._baseAddCalls + 1
                    self.allViewPoints[idx] = { pointIndex = idx, pointInfo = info }
                    return "added"
                end
                local baseAddDesert = function(self, idx, info)
                    _G._baseAddDesertCalls = _G._baseAddDesertCalls + 1
                    self.allViewPoints[idx] = self.allViewPoints[idx] or { pointIndex = idx }
                    self.allViewPoints[idx].desertInfo = info
                    return "added_desert"
                end
                local baseClose = function(self) return "closed" end
                local baseStartUp = function(self) return "started" end

                local proto = {
                    _masterCacheLifecycleHooked = true,
                    _masterCacheLifecycleHookedV8 = true,
                    _origAddPointInfoV8 = baseAdd,
                    _origAddDesertInfoV8 = baseAddDesert,
                    _origCloseV8 = baseClose,
                    _origStartUpV8 = baseStartUp,
                    -- Simulate stale v8.0 wrappers that would double-wrap if v8.1 wrapped proto.AddPointInfo directly
                    AddPointInfo = function(self, idx, info)
                        _G._baseAddCalls = _G._baseAddCalls + 100
                        return baseAdd(self, idx, info)
                    end,
                    AddDesertInfo = function(self, idx, info)
                        _G._baseAddDesertCalls = _G._baseAddDesertCalls + 100
                        return baseAddDesert(self, idx, info)
                    end,
                    Close = baseClose,
                    StartUp = baseStartUp,
                }
                local mgr = setmetatable({
                    aoiServerId = 702,
                    isInit = false,
                    allViewPoints = {},
                    allObj = {},
                    toBuildSet = {},
                    lodLv = 4,
                    GetServerLod = function() return 0 end,
                    RemovePointInfo = function(self, idx, forceRemove, isOutOfView)
                        _G._baseRemoveCalls = _G._baseRemoveCalls + 1
                        self.allViewPoints[idx] = nil
                        return "removed"
                    end,
                }, { __index = proto })
                DataCenter.WorldPointManager = mgr
                _G._testProto = proto

                local qsu = {
                    SetGraphicQuality = function(...)
                        _G._baseQsuCalls = _G._baseQsuCalls + 1
                    end,
                }
                package.loaded["Util.QualitySettingUtil"] = qsu
                _G._testQsu = qsu
                """
            )

            # Run v8.1 ApplyLastZWorldMaster TWICE to verify v8.0->v8.1 hot-upgrade & idempotency
            res1 = lua.eval("_G.ApplyLastZWorldMaster()")
            res2 = lua.eval("_G.ApplyLastZWorldMaster()")
            self.assertEqual(res1, "HOOKS_READY_WAITING_FOR_WORLD_VIEW")
            self.assertEqual(res2, "HOOKS_READY_WAITING_FOR_WORLD_VIEW")
            self.assertTrue(lua.eval("_G._testProto._masterCacheLifecycleHookedV81"))

            # Verify zero double-wrapping on AddPointInfo, AddDesertInfo, and SetGraphicQuality
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr:AddPointInfo(100501, { pointType = 6, name = "Base1" })
                mgr:AddDesertInfo(100501, { desertType = 2 })
                mgr:AddPointInfo(100502, { pointType = 6, name = "Base2" })
                _G._testQsu.SetGraphicQuality(2)
                """
            )
            self.assertEqual(lua.eval("_G._baseAddCalls"), 2, "v8.0->v8.1 hot-upgrade double-wrapped AddPointInfo!")
            self.assertEqual(lua.eval("_G._baseAddDesertCalls"), 1, "v8.0->v8.1 hot-upgrade double-wrapped AddDesertInfo!")
            self.assertEqual(lua.eval("_G._baseQsuCalls"), 1, "ApplyLastZWorldMaster double-wrapped SetGraphicQuality!")
            self.assertEqual(lua.eval("_G._MasterViewPointCount"), 2)
            self.assertIsNotNone(lua.eval("_G._PersistentWorldPointCacheByServer[702][100501]"))
            self.assertIsNotNone(lua.eval("_G._PersistentDesertCacheByServer[702][100501]"))

            # Out-of-view culling (forceRemove=false, isOutOfView=true) MUST be blocked
            lua.execute("DataCenter.WorldPointManager:RemovePointInfo(100501, false, true)")
            self.assertEqual(lua.eval("_G._baseRemoveCalls"), 0)
            self.assertIsNotNone(lua.eval("_G._PersistentWorldPointCacheByServer[702][100501]"))
            self.assertIsNotNone(lua.eval("_G._PersistentDesertCacheByServer[702][100501]"))

            # Real server removal (forceRemove=true, isOutOfView=false) MUST purge ptCache & desertCache + unindex + mark dirty
            dirty_before = lua.eval("_G._WorldCacheDirtyCount[702] or 0")
            lua.execute("DataCenter.WorldPointManager:RemovePointInfo(100501, true, false)")
            self.assertEqual(lua.eval("_G._baseRemoveCalls"), 1)
            self.assertIsNone(lua.eval("_G._PersistentWorldPointCacheByServer[702][100501]"))
            self.assertIsNone(lua.eval("_G._PersistentDesertCacheByServer[702][100501]"))
            self.assertEqual(lua.eval("_G._MasterViewPointCount"), 1)
            self.assertGreater(lua.eval("_G._WorldCacheDirtyCount[702] or 0"), dirty_before)

            # String key removal also purges numeric key in ptCache/desertCache
            lua.execute("DataCenter.WorldPointManager:RemovePointInfo('100502', true, false)")
            self.assertIsNone(lua.eval("_G._PersistentWorldPointCacheByServer[702][100502]"))
            self.assertIsNone(lua.eval("_G._PersistentWorldPointCacheByServer[702]['100502']"))

            # Real Last Z 1-arg AddPointInfo(pi) / AddDesertInfo(di) with .id must also index, cache, and mark dirty
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr._origAddPointInfoV8 = function(self, pi)
                    self.allViewPoints[pi.id] = { pointIndex = pi.id, pointInfo = pi }
                end
                mgr._origAddDesertInfoV8 = function(self, di)
                    self.allViewPoints[di.id] = self.allViewPoints[di.id] or { pointIndex = di.id }
                    self.allViewPoints[di.id].desertInfo = di
                end
                _G._testProto._masterCacheLifecycleHookedV82 = false
                _G.ApplyLastZWorldMaster()
                _G._WorldCacheDirtyCount[702] = 0
                mgr:AddPointInfo({ id = 200300, pointType = 6, name = "Real1ArgHQ" })
                mgr:AddDesertInfo({ id = 200300, desertType = 1 })
                """
            )
            self.assertIsNotNone(lua.eval("_G._PersistentWorldPointCacheByServer[702][200300]"))
            self.assertIsNotNone(lua.eval("_G._PersistentDesertCacheByServer[702][200300]"))
            self.assertGreaterEqual(lua.eval("_G._WorldCacheDirtyCount[702]"), 2)
            self.assertIsNotNone(lua.eval("next(_G._MasterDirtyBuckets)"))

    def test_lua_view_and_lod_request_range_return_lod_indexed_tables(self) -> None:
        """lupa: GetViewLevelRange and GetLodRequestRange must return LOD-indexed tables so UpdateViewRequest never throws nil range."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                local ViewLevelRangeLandscape = { [1] = { x = 48, y = 40 }, [2] = { x = 48, y = 40 } }
                local LodRequestRangeLandscape = { [1] = { x = 14, y = 14 }, [2] = { x = 22, y = 22 } }
                DataCenter.WorldPointManager.GetViewLevelRange = function(self)
                    return ViewLevelRangeLandscape
                end
                DataCenter.WorldPointManager.GetLodRequestRange = function(self)
                    return LodRequestRangeLandscape
                end
                _G.ApplyLastZWorldMaster()
                """
            )
            # GetViewLevelRange must return a 1-indexed array of {x=100000, y=100000} (compatible with #ranges and ranges[lodLv])
            self.assertGreaterEqual(lua.eval("#(DataCenter.WorldPointManager:GetViewLevelRange())"), 12)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetViewLevelRange()[1].x"), 100000)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetViewLevelRange()[6].y"), 100000)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetViewLevelRange()[25].x"), 100000)

            # GetLodRequestRange must preserve sane game pan thresholds and NEVER return nil at [svLod + 1]
            self.assertGreaterEqual(lua.eval("#(DataCenter.WorldPointManager:GetLodRequestRange())"), 12)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[1].x"), 14)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[2].y"), 22)
            self.assertIsNotNone(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[4].x"))

            # Even if a previously running session had clobbered LodRequestRange to 100000, fallback must return sane [svLod+1]
            lua.execute(
                r"""
                local clobbered = { [1] = { x = 100000, y = 100000 } }
                DataCenter.WorldPointManager._origGetLodRequestRange = function() return clobbered end
                _G.ApplyLastZWorldMaster()
                """
            )
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[1].x"), 24)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[1].y"), 28)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetLodRequestRange()[4].x"), 24)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetServerLod(6)"), 1)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetServerLod(1)"), 0)

    def test_lua_corner_to_corner_should_build_point_now_100pct_coverage(self) -> None:
        """lupa: ShouldBuildPointNow returns true across all 4 map corners and all point types when toggles are active."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                DataCenter.WorldPointManager.aoiServerId = 702
                DataCenter.WorldPointManager.allViewPoints = {}
                DataCenter.WorldPointManager.AddPointInfo = function(self, idx, info)
                    self.allViewPoints[idx] = { pointIndex = idx, mainIndex = idx, pointType = info.pointType, pointInfo = info }
                end
                _G.ApplyLastZWorldMaster()
                local mgr = DataCenter.WorldPointManager
                mgr:AddPointInfo(1002, { pointType = 4, monsterInfo = { type = 2 } })
                mgr:AddPointInfo(999999, { pointType = 4, monsterInfo = { type = 3 } })
                mgr:AddPointInfo(999002, { pointType = 6, buildInfo = { buildId = 400000 } })
                mgr:AddPointInfo(1999, { pointType = 7, resourceInfo = { resourceId = 1 } })
                mgr:AddPointInfo(500501, { pointType = 22 })
                """
            )
            corners_and_types = [
                (1, 1, 4, 2),
                (999, 999, 4, 3),
                (1, 999, 6, None),
                (999, 1, 7, None),
                (500, 500, 22, None),
            ]
            for px, py, ptype, mtype in corners_and_types:
                idx = py * 1000 + px + 1
                for lod in (1, 3, 7):
                    extra = f", monsterInfo = {{ type = {mtype} }}" if mtype is not None else ""
                    ok = lua.eval(
                        f"_G.ShouldBuildPointNow(DataCenter.WorldPointManager, {idx}, {{ pointType = {ptype}, pointInfo = {{ pointType = {ptype}{extra} }} }}, 500, 500, false)"
                    )
                    self.assertTrue(ok, f"ShouldBuildPointNow returned false at ({px},{py}) pType={ptype} lod={lod}")

            # Verify toggles filter accurately
            lua.execute("_G._MasterToggles.showZombies = false")
            self.assertFalse(
                lua.eval(
                    "_G.ShouldBuildPointNow(DataCenter.WorldPointManager, 1002, { pointType = 4, pointInfo = { pointType = 4, monsterInfo = { type = 2 } } }, 500, 500, false)"
                )
            )
            self.assertTrue(
                lua.eval(
                    "_G.ShouldBuildPointNow(DataCenter.WorldPointManager, 999999, { pointType = 4, pointInfo = { pointType = 4, monsterInfo = { type = 3 } } }, 500, 500, false)"
                )
            )
            lua.execute("_G._MasterToggles.showZombies = true; _G._MasterToggles.showBoomers = false")
            self.assertFalse(
                lua.eval(
                    "_G.ShouldBuildPointNow(DataCenter.WorldPointManager, 999999, { pointType = 4, pointInfo = { pointType = 4, monsterInfo = { type = 3 } } }, 500, 500, false)"
                )
            )
            # Verify spatial grid indexed all 5 corner/center entries
            self.assertEqual(lua.eval("_G._MasterViewPointCount"), 5)

    def test_lua_monster_gpu_instanced_proxy_lod_promotion_click_and_cleanup(self) -> None:
        """lupa: WorldMonsterObject uses GPU proxy at lodLv>=3/far, promotes near-3D at lod<=2, preserves click, and cleans up handles."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._test3DCreates = 0
            _G._test3DDestroys = 0
            _G._testIcons = {}
            _G._testNextIconHandle = 100
            _G._testLabels = {}
            _G._testNextLabelHandle = 500
            _G._testClickedWorldIdx = nil

            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            UIUtil = {
                OnClickWorld = function(_, idx)
                    _G._testClickedWorldIdx = idx
                    return true
                end,
            }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self)
                    _G._test3DCreates = _G._test3DCreates + 1
                    self.instance = { isAsyncReq = true }
                    self.gameObject = {
                        _active = true,
                        SetActive = function(go, v) go._active = v end,
                        GetComponentsInChildren = function() return { Length = 0 } end,
                    }
                end,
                OnCreateGameObject = function(self) end,
                Destroy = function(self)
                    _G._test3DDestroys = _G._test3DDestroys + 1
                    self.gameObject = nil
                    self.instance = nil
                end,
                UpdateGameObject = function(self) end,
                SetIsBattle = function(self, v) self.isInBattle = v end,
                PlayAnim = function(self, name) end,
                RefreshLodType = function(self) end,
            }
            local wimMod = {
                GetInstancedBuildingClickIndex = function(self, tileIdx) return nil end,
                ClickWorld = function(self, tileIdx) return nil end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            package.loaded["Scene.WorldScene.SubModule.WorldInputManager"] = wimMod
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local iconRenderer = {
                    AddIcon = function(self, pos, path, cfg)
                        _G._testNextIconHandle = _G._testNextIconHandle + 1
                        local h = _G._testNextIconHandle
                        _G._testIcons[h] = { pos = pos, path = path }
                        return h
                    end,
                    UpdateIcon = function(self, h, pos, path, cfg)
                        _G._testIcons[h] = { pos = pos, path = path }
                        return h
                    end,
                    RemoveIcon = function(self, h)
                        _G._testIcons[h] = nil
                    end,
                    Clear = function(self)
                        _G._testIcons = {}
                    end,
                    GetCount = function(self)
                        local c = 0
                        for _ in pairs(_G._testIcons) do c = c + 1 end
                        return c
                    end,
                }
                local labelRenderer = {
                    AddLabel = function(self, pos, lv, cfg)
                        _G._testNextLabelHandle = _G._testNextLabelHandle + 1
                        local h = _G._testNextLabelHandle
                        _G._testLabels[h] = { pos = pos, lv = lv }
                        return h
                    end,
                    UpdateLabel = function(self, h, pos, lv, cfg)
                        _G._testLabels[h] = { pos = pos, lv = lv }
                        return h
                    end,
                    RemoveLabel = function(self, h)
                        _G._testLabels[h] = nil
                    end,
                    Clear = function(self)
                        _G._testLabels = {}
                    end,
                }
                DataCenter.MonsterTemplateManager = {
                    GetTableValue = function(self, mid, key) return 15 end,
                }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 7
                mgr.curCameraTarget = { x = 500, y = 0, z = 500, Set = function() end }
                mgr.reqPos = { x = 500, y = 500, Set = function() end }
                mgr.GetIconRenderer = function() return iconRenderer end
                mgr.GetLabelRenderer = function() return labelRenderer end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.OnLodChanged = function(self, lod) self.lodLv = lod end
                mgr.DestroyObject = function(self, idx)
                    local o = self.allObj[idx]
                    if o and o.Destroy then o:Destroy() end
                    self.allObj[idx] = nil
                end
                mgr.RemovePointInfo = function(self, idx, forceRemove, isOutOfView)
                    self:DestroyObject(idx)
                    self.allViewPoints[idx] = nil
                end
                SceneManager.World = {
                    GetCurTarget = function() return 500, 0, 500 end,
                    GetLodLevel = function() return mgr.lodLv end,
                }
                CS.SceneManager.World = SceneManager.World
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                local function spawnMonster(idx, mtype)
                    mgr.allViewPoints[idx] = {
                        pointIndex = idx,
                        mainIndex = idx,
                        pointType = 4,
                        pointInfo = { pointType = 4, monsterInfo = { type = mtype, monsterId = 1001 } },
                    }
                    local obj = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                    obj:CreateGameObject()
                    mgr.allObj[idx] = obj
                    return obj
                end

                _G._nearMon = spawnMonster(500 * 1000 + 505 + 1, 2)
                _G._farMon = spawnMonster(100 * 1000 + 100 + 1, 3)
                """
            )
            # At lodLv = 7: 0 3D GameObjects created, 2 GPU-instanced proxy icons registered
            self.assertEqual(lua.eval("_G._test3DCreates"), 0)
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetIconRenderer():GetCount()"), 2)
            self.assertTrue(lua.eval("_G._nearMon._isProxyMode"))
            self.assertTrue(lua.eval("_G._farMon._isProxyMode"))

            # Click on proxied monster resolves mainIndex and opens UIUtil:OnClickWorld
            near_idx = 500 * 1000 + 505 + 1
            lua.execute(
                f"""
                local wim = require("Scene.WorldScene.SubModule.WorldInputManager")
                _G._clickIdxRes = wim:GetInstancedBuildingClickIndex({near_idx})
                wim:ClickWorld({near_idx})
                """
            )
            self.assertEqual(lua.eval("_G._clickIdxRes"), near_idx)
            self.assertEqual(lua.eval("_G._testClickedWorldIdx"), near_idx)

            # Zoom in to lodLv = 1: nearMon promotes to 3D, farMon stays proxy
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr:OnLodChanged(1)
                _G._nearMon:_ApplyMonsterLodState(mgr:GetPointInfo(_G._nearMon.pointIndex))
                _G._farMon:_ApplyMonsterLodState(mgr:GetPointInfo(_G._farMon.pointIndex))
                """
            )
            self.assertEqual(lua.eval("_G._test3DCreates"), 1)
            self.assertFalse(lua.eval("_G._nearMon._isProxyMode"))
            self.assertTrue(lua.eval("_G._farMon._isProxyMode"))
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetIconRenderer():GetCount()"), 1)

            # Zoom back out to lodLv = 7 via OnLodChanged: nearMon demotes cleanly & destroys 3D GO
            lua.execute("DataCenter.WorldPointManager:OnLodChanged(7)")
            self.assertEqual(lua.eval("_G._test3DDestroys"), 1)
            self.assertTrue(lua.eval("_G._nearMon._isProxyMode"))
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetIconRenderer():GetCount()"), 2)

            # RemovePointInfo removes proxy icon & label cleanly
            lua.execute(f"DataCenter.WorldPointManager:RemovePointInfo({near_idx}, true, false)")
            self.assertEqual(lua.eval("DataCenter.WorldPointManager:GetIconRenderer():GetCount()"), 1)
            self.assertIsNone(lua.eval("_G._MasterNear3DMonsters[_G._nearMon.pointIndex]"))

            # Fallback DrawMeshInstanced path activates when GetIconRenderer() is nil
            lua.execute(
                r"""
                DataCenter.WorldPointManager.GetIconRenderer = function() return nil end
                _G._farMon:_ClearProxyVisual()
                _G._farMon:_EnsureProxyVisual(DataCenter.WorldPointManager:GetPointInfo(_G._farMon.pointIndex))
                """
            )
            self.assertEqual(lua.eval("_G._MasterMonsterFallbackBatch.count"), 1)
            lua.execute("_G._farMon:Destroy()")
            self.assertEqual(lua.eval("_G._MasterMonsterFallbackBatch.count"), 0)

    def test_lua_os_clock_midframe_budgeting_no_realtime_since_startup(self) -> None:
        """lupa + static: IsSyncBusy, IsBusy, and _streamWork use os.clock() (not realtimeSinceStartup) and trip mid-frame."""
        for fn_pat in (r"mgr\.IsBusy\s*=\s*function", r"mgr\.IsSyncBusy\s*=\s*function", r"local function _streamWork\s*\("):
            blk = _extract_lua_block(self.master_lua, fn_pat)
            self.assertTrue(blk, f"Block not found: {fn_pat}")
            self.assertIn("os.clock()", blk, f"{fn_pat} must use os.clock() for mid-frame budgeting")
            self.assertNotIn("realtimeSinceStartup", blk, f"{fn_pat} must NOT rely on Time.realtimeSinceStartup")

        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                _G._mockClock = 10.0
                os.clock = function() return _G._mockClock end
                CS.UnityEngine.Time = { frameCount = 42, realtimeSinceStartup = 100.0 }
                _G.ApplyLastZWorldMaster()
                """
            )
            # First 4 calls stay below budget even in same frame
            self.assertFalse(lua.eval("DataCenter.WorldPointManager:IsSyncBusy()"))
            self.assertFalse(lua.eval("DataCenter.WorldPointManager:IsBusy()"))
            # Advance os.clock() mid-frame while realtimeSinceStartup & frameCount stay frozen!
            lua.execute("_G._mockClock = 10.005")
            for _ in range(4):
                lua.execute("DataCenter.WorldPointManager:IsSyncBusy(); DataCenter.WorldPointManager:IsBusy()")
            self.assertTrue(
                lua.eval("DataCenter.WorldPointManager:IsSyncBusy()"),
                "IsSyncBusy must trip on advancing os.clock() even when Time.realtimeSinceStartup is frozen mid-frame",
            )
            self.assertTrue(
                lua.eval("DataCenter.WorldPointManager:IsBusy()"),
                "IsBusy must trip on advancing os.clock() even when Time.realtimeSinceStartup is frozen mid-frame",
            )

    def test_lua_optimize_instance_handle_resolution_and_nil_guard(self) -> None:
        """lupa + static: OnMainModelLoaded resolves go/model/gameObject (never raw async self.instance) and guards GetComponentsInChildren."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testCompQueries = 0
            local wboCls = {
                OnMainModelLoaded = function(self, go) end,
                SetAutoAdjustLod = function(self, info) end,
                SetProtectRenderVisible = function(self, v) end,
                LodChange = function(self, lod) end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldBuildObject"] = wboCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                _G.ApplyLastZWorldMaster()
                local wbo = require("SlgEngine.DataCenter.WorldPointManager.WorldBuildObject")
                -- Case 1: self.instance is an async InstanceRequest (lacks GetComponentsInChildren) -> must NOT throw!
                local asyncOnlyObj = { instance = { isInstanceRequest = true } }
                wbo.OnMainModelLoaded(asyncOnlyObj, nil)
                wbo.OnMainModelLoaded({ model = nil, gameObject = nil }, nil)

                -- Case 2: valid GameObject passed via go (or self.model) optimizes and memoizes material ID
                _G._testMat = {
                    GetInstanceID = function() return 777 end,
                    shader = { name = "Universal Render Pipeline/Lit" },
                    enableInstancing = false,
                }
                local validGo = {
                    GetComponentsInChildren = function(_, t)
                        _G._testCompQueries = _G._testCompQueries + 1
                        if t == CS.UnityEngine.Renderer then
                            return { Length = 1, [0] = { sharedMaterial = _G._testMat } }
                        end
                        return { Length = 0 }
                    end,
                }
                wbo.OnMainModelLoaded({ instance = { isInstanceRequest = true } }, validGo)
                """
            )
            self.assertEqual(lua.eval("_G._testCompQueries"), 3)
            self.assertTrue(lua.eval("_G._testMat.enableInstancing"))
            self.assertTrue(lua.eval("_G._MasterSeenMaterialIds[777]"))

    def test_lua_hud_and_cache_micro_optimisations(self) -> None:
        """lupa + static: F5 removes SafeTableCount(allObj) from heartbeat, gates SetAsLastSibling, defers sweep save, and short-circuits pollHotkeys."""
        self.assertIn('local _DEFAULT_CACHE_DIR = "./data/cache"', self.master_lua)
        overlay_blk = _extract_lua_block(self.master_lua, r"function _G\.RefreshMasterOverlayUI\s*\(")
        self.assertNotIn("SafeTableCount(mgr.allObj)", overlay_blk)
        self.assertNotIn("SafeTableCount(mgr.allViewPoints)", overlay_blk)

        sstep_blk = _extract_lua_block(self.master_lua, r"local function sStep\s*\(")
        self.assertTrue(sstep_blk)
        self.assertRegex(sstep_blk, re.compile(r"mgr\.isInit\s*~=\s*true|_deferredIdleSave"))

        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testSiblingCalls = 0
            _G._testGetKeyCalls = 0
            local function makeGo()
                local go = { activeSelf = true, layer = 5 }
                go.transform = {
                    SetParent = function() end,
                    SetAsLastSibling = function() _G._testSiblingCalls = _G._testSiblingCalls + 1 end,
                }
                function go:AddComponent()
                    return {
                        anchorMin = CS.UnityEngine.Vector2.zero,
                        anchorMax = CS.UnityEngine.Vector2.one,
                        pivot = CS.UnityEngine.Vector2.zero,
                        anchoredPosition = CS.UnityEngine.Vector2.zero,
                        sizeDelta = CS.UnityEngine.Vector2(1060, 32),
                        offsetMin = CS.UnityEngine.Vector2.zero,
                        offsetMax = CS.UnityEngine.Vector2.zero,
                        color = {},
                        text = "",
                    }
                end
                function go:GetComponent() return { sizeDelta = CS.UnityEngine.Vector2(1060, 32) } end
                function go:SetActive(v) self.activeSelf = v end
                return go
            end
            CS.UnityEngine.GameObject = function() return makeGo() end
            CS.UnityEngine.UI = { Image = {} }
            CS.TMPro = { TextMeshProUGUI = {}, TextAlignmentOptions = { Center = 1 } }
            CS.UnityEngine.Color = function(r,g,b,a) return {r=r,g=g,b=b,a=a} end
            CS.UnityEngine.Input = {
                anyKey = false,
                anyKeyDown = false,
                GetKey = function() _G._testGetKeyCalls = _G._testGetKeyCalls + 1; return false end,
                GetKeyDown = function() _G._testGetKeyCalls = _G._testGetKeyCalls + 1; return false end,
            }
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                UIManager.GetInstance = function()
                    return {
                        __cProjectStateReady = true,
                        m_topCanvas = {
                            gameObject = { layer = 5 },
                            Find = function() return nil end,
                        },
                    }
                end
                _G.RefreshMasterOverlayUI()
                _G.RefreshMasterOverlayUI()
                _G.RefreshMasterOverlayUI()
                -- Run pollHotkeys timer item while Input.anyKey == false and anyKeyDown == false
                for i = 1, #_G._testTimerQueue do
                    local item = _G._testTimerQueue[i]
                    if item and item.delay == 0.05 and item.fn then
                        item.fn()
                        break
                    end
                end
                """
            )
            # SetAsLastSibling called only ONCE on creation, NOT 3 times on repeated refreshes!
            self.assertEqual(lua.eval("_G._testSiblingCalls"), 1)
            # pollHotkeys short-circuited with 0 GetKey calls when idle
            self.assertEqual(lua.eval("_G._testGetKeyCalls"), 0)

    def test_lua_reconcile_promotion_and_budget_continuation_no_livelock(self) -> None:
        """lupa: zooming to lodLv<=2 promotes near proxied monsters without nil errors and budget-yield reconcile finishes 100% of 441 objects."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._test3DCreates = 0
            _G._test3DDestroys = 0
            _G._testReconcileResCalls = 0
            _G._testReconcileResUnique = {}
            _G._testMockClock = 100.0
            os.clock = function() return _G._testMockClock end
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self)
                    _G._test3DCreates = _G._test3DCreates + 1
                    self.gameObject = {
                        _active = true,
                        SetActive = function(go, v) go._active = v end,
                        GetComponentsInChildren = function() return { Length = 0 } end,
                    }
                end,
                Destroy = function(self)
                    _G._test3DDestroys = _G._test3DDestroys + 1
                    self.gameObject = nil
                    self.instance = nil
                end,
            }
            local wroiCls = {
                _class_type = { __cname = "WorldResObjectInstanced" },
                RefreshInstancedModel = function(selfObj)
                    _G._testMockClock = _G._testMockClock + 0.0001
                    _G._testReconcileResCalls = _G._testReconcileResCalls + 1
                    _G._testReconcileResUnique[selfObj.pointIndex] = true
                end,
                RemoveInstancedModel = function() end,
                RefreshInstancedFarIcon = function() end,
                RefreshInstancedLabel = function() end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldResObjectInstanced"] = wroiCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function(_, pos, path, cfg) return 1 end,
                    UpdateIcon = function(_, h) return h end,
                    RemoveIcon = function() end,
                    Clear = function() end,
                }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 7
                mgr.curCameraTarget = { x = 500, y = 0, z = 500, Set = function() end }
                mgr.reqPos = { x = 500, y = 500, Set = function() end }
                mgr.GetIconRenderer = function() return ir end
                mgr.GetLabelRenderer = function() return nil end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.OnLodChanged = function(self, lod) self.lodLv = lod end
                SceneManager.World = {
                    GetCurTarget = function() return 500, 0, 500 end,
                    GetLodLevel = function() return mgr.lodLv end,
                }
                CS.SceneManager.World = SceneManager.World
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                local wroiCls = require("SlgEngine.DataCenter.WorldPointManager.WorldResObjectInstanced")
                local nearIdx = 500 * 1000 + 520 + 1
                local farIdx = 100 * 1000 + 100 + 1
                for _, idx in ipairs({ nearIdx, farIdx }) do
                    local info = { pointType = 4, monsterInfo = { type = 2, monsterId = 101 } }
                    mgr.allViewPoints[idx] = { pointIndex = idx, mainIndex = idx, pointType = 4, pointInfo = info }
                    local o = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                    o:CreateGameObject()
                    mgr.allObj[idx] = o
                end

                -- Add 441 instanced resources in a 21x21 square around (500, 500), each costing 0.1ms
                for dx = -10, 10 do
                    for dy = -10, 10 do
                        local rx, ry = 500 + dx, 500 + dy
                        local rIdx = ry * 1000 + rx + 1
                        local rInfo = { pointType = 7, resourceInfo = { resourceId = 1 } }
                        mgr.allViewPoints[rIdx] = { pointIndex = rIdx, mainIndex = rIdx, pointType = 7, pointInfo = rInfo }
                        mgr.allObj[rIdx] = setmetatable({ pointIndex = rIdx, lodLv = 7 }, { __index = wroiCls })
                    end
                end
                _G.ApplyLastZWorldMaster()

                -- Capture runCameraStreamer callback (3rd 0.05s timer registered at boot)
                local streamerFn = nil
                local seen05 = 0
                for i = 1, #_G._testTimerQueue do
                    local item = _G._testTimerQueue[i]
                    if item and item.delay == 0.05 then
                        seen05 = seen05 + 1
                        if seen05 == 3 then
                            streamerFn = item.fn
                            break
                        end
                    end
                end
                _G._testStreamerFn = streamerFn

                -- Switch to lodLv = 2 and drain streamer ticks (wrapping pcall to catch any internal Lua error)
                _G._testPcallErrors = {}
                local origPcall = pcall
                pcall = function(fn, ...)
                    local ok, r1, r2, r3 = origPcall(fn, ...)
                    if not ok then
                        _G._testPcallErrors[#_G._testPcallErrors + 1] = tostring(r1)
                    end
                    return ok, r1, r2, r3
                end

                mgr:OnLodChanged(2)
                for tick = 1, 25 do
                    _G._testTimerQueue = {}
                    _G._testStreamerFn()
                    for i = 1, #_G._testTimerQueue do
                        _G._testStreamerFn = _G._testTimerQueue[i].fn
                    end
                    if _G._MasterLodDirty ~= true and _G._MasterStreamActive ~= true then
                        break
                    end
                end
                pcall = origPcall

                local uniqueCnt = 0
                for _ in pairs(_G._testReconcileResUnique) do uniqueCnt = uniqueCnt + 1 end
                _G._testUniqueResCount = uniqueCnt
                _G._testNearIsProxy = mgr.allObj[nearIdx]._isProxyMode
                _G._testFarIsProxy = mgr.allObj[farIdx]._isProxyMode
                """
            )
            self.assertEqual(lua.eval("#_G._testPcallErrors"), 0, f"Unexpected pcall errors: {lua.eval('table.concat(_G._testPcallErrors, \" | \")')}")
            self.assertFalse(lua.eval("_G._testNearIsProxy"), "Near monster must promote to 3D at lodLv=2")
            self.assertTrue(lua.eval("_G._testFarIsProxy"), "Far monster must stay proxy at lodLv=2")
            self.assertEqual(lua.eval("_G._test3DCreates"), 1)
            self.assertEqual(lua.eval("_G._testUniqueResCount"), 441, "All 441 resources must finish reconciliation across yield ticks without livelock")
            self.assertEqual(lua.eval("_G._testReconcileResCalls"), 441, "Continuation pass must not repeat already-reconciled resources")
            self.assertFalse(lua.eval("_G._MasterLodDirty"))

            # Zoom back out to lodLv = 7 -> near monster demotes back to proxy
            lua.execute("DataCenter.WorldPointManager:OnLodChanged(7)")
            self.assertEqual(lua.eval("_G._test3DDestroys"), 1)
            self.assertTrue(lua.eval("DataCenter.WorldPointManager.allObj[500 * 1000 + 520 + 1]._isProxyMode"))

    def test_lua_refresh_slice_preserves_instanced_and_async_plus_on_create_race(self) -> None:
        """lupa: _refreshSlice preserves WorldResObjectInstanced and async-pending instance~=nil; wmo.OnCreateGameObject cleans up late async GO if _isProxyMode."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testOptCalls = 0
            _G._testDestroyedGos = 0
            CS.UnityEngine.Object = {
                Destroy = function(go) _G._testDestroyedGos = _G._testDestroyedGos + 1 end,
            }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self) end,
                OnCreateGameObject = function(self, go)
                    self.gameObject = go
                end,
                Destroy = function(self) end,
                UpdateGameObject = function(self) end,
                SetIsBattle = function(self) end,
                PlayAnim = function(self) end,
                RefreshLodType = function(self) end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 4
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.allViewPoints = {
                    [3004] = { pointIndex = 3004, mainIndex = 3004, pointType = 7, pointInfo = { pointType = 7, resourceInfo = { resourceId = 1 } } },
                    [600601] = { pointIndex = 600601, mainIndex = 600601, pointType = 4, pointInfo = { pointType = 4, monsterInfo = { type = 2, monsterId = 1 } } },
                    [600602] = { pointIndex = 600602, mainIndex = 600602, pointType = 4, pointInfo = { pointType = 4, monsterInfo = { type = 2, monsterId = 1 } } },
                    [600603] = { pointIndex = 600603, mainIndex = 600603, pointType = 6, pointInfo = { pointType = 6 } },
                }
                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                mgr.allObj = {
                    [3004] = { pointIndex = 3004, _class_type = { __cname = "WorldResObjectInstanced" }, gameObject = nil },
                    [600601] = setmetatable({ pointIndex = 600601, instance = { asyncPending = true }, gameObject = nil, _isProxyMode = false }, { __index = wmoCls }),
                    [600602] = setmetatable({ pointIndex = 600602, instance = nil, gameObject = nil, _isProxyMode = true }, { __index = wmoCls }),
                    [600603] = { pointIndex = 600603, _class_type = { __cname = "WorldBuildObject" }, instance = nil, gameObject = nil },
                }
                _G.ApplyLastZWorldMaster()

                -- Now simulate late InstantiateAsync completing AFTER monster 600602 was demoted to _isProxyMode = true
                local lateGo = {
                    SetActive = function() end,
                    GetComponentsInChildren = function()
                        _G._testOptCalls = _G._testOptCalls + 1
                        return { Length = 0 }
                    end,
                }
                mgr.allObj[600602]:OnCreateGameObject(lateGo)
                """
            )
            self.assertIsNotNone(lua.eval("DataCenter.WorldPointManager.allObj[3004]"), "WorldResObjectInstanced must NOT be wiped by _refreshSlice")
            self.assertIsNotNone(lua.eval("DataCenter.WorldPointManager.allObj[600601]"), "Async-pending object with instance~=nil must NOT be wiped by _refreshSlice")
            self.assertIsNotNone(lua.eval("DataCenter.WorldPointManager.allObj[600602]"), "Proxied monster must NOT be wiped by _refreshSlice")
            self.assertIsNone(lua.eval("DataCenter.WorldPointManager.allObj[600603]"), "Dead non-instanced non-async GO must still be cleaned")
            self.assertEqual(lua.eval("_G._testDestroyedGos"), 1, "Late async GO for demoted proxy monster must be destroyed")
            self.assertEqual(lua.eval("_G._testOptCalls"), 0, "optimizeInstance must NOT run on late GO for demoted proxy monster")
            self.assertIsNone(lua.eval("DataCenter.WorldPointManager.allObj[600602].gameObject"))
            self.assertIsNone(lua.eval("_G._MasterNear3DMonsters[600602]"))

    def test_lua_fallback_batch_nil_on_precull_hook_and_main_camera_filter(self) -> None:
        """lupa: _MonsterFallbackBatch hooks Camera.onPreCull when it starts nil and only draws on Camera.main."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testDrawCalls = 0
            local mainCam = { name = "MainCamera" }
            local uiCam = { name = "UICamera" }
            _G._testMainCam = mainCam
            _G._testUiCam = uiCam
            CS.UnityEngine.Camera = { main = mainCam, onPreCull = nil }
            CS.UnityEngine.Mesh = function()
                local m = { RecalculateBounds = function() end }
                return m
            end
            CS.UnityEngine.Shader = { Find = function(n) return { name = n } end }
            CS.UnityEngine.Material = function(s) return { shader = s, enableInstancing = false } end
            CS.UnityEngine.MaterialPropertyBlock = function() return {} end
            CS.UnityEngine.Color = function(r, g, b, a) return { r = r, g = g, b = b, a = a } end
            CS.UnityEngine.Quaternion = { Euler = function() return {} end }
            CS.UnityEngine.Matrix4x4 = { TRS = function(p, r, s) return { p = p, r = r, s = s } end }
            CS.UnityEngine.Graphics = {
                DrawMeshInstanced = function(mesh, sub, mat, mats, len, mpb)
                    _G._testDrawCalls = _G._testDrawCalls + 1
                end,
            }
            CS.System.Array = { CreateInstance = function(_, n) return {} end }
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                DataCenter.WorldPointManager.isInit = true
                _G.ApplyLastZWorldMaster()
                _G._MasterMonsterFallbackBatch.Set(1002, { x = 1, y = 0, z = 1 })
                -- Non-main camera must be ignored
                CS.UnityEngine.Camera.onPreCull(_G._testUiCam)
                _G._drawsAfterUiCam = _G._testDrawCalls
                -- Main camera must render
                CS.UnityEngine.Camera.onPreCull(_G._testMainCam)
                _G._drawsAfterMainCam = _G._testDrawCalls
                """
            )
            self.assertTrue(lua.eval("_G._MasterMonsterFallbackBatch.hookedCamera"))
            self.assertIsNotNone(lua.eval("CS.UnityEngine.Camera.onPreCull"))
            self.assertEqual(lua.eval("_G._drawsAfterUiCam"), 0)
            self.assertEqual(lua.eval("_G._drawsAfterMainCam"), 1)

    def test_lua_click_world_1arg_vector3_and_no_double_fire(self) -> None:
        """lupa: ClickWorld(1) resolves Vector3 click pos, GetInstancedBuildingClickIndex accepts Vector3, and void origClickWorld never double-fires UIUtil.OnClickWorld."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testOnClickWorldCalls = {}
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileIndex = function(pos, _)
                    if not pos or pos.x == nil or pos.z == nil then return 0 end
                    return math.floor(pos.z) * 1000 + math.floor(pos.x) + 1
                end,
            }
            ForceChangeScene = { World = 1 }
            UIUtil = {
                OnClickWorld = function(_, idx)
                    _G._testOnClickWorldCalls[#_G._testOnClickWorldCalls + 1] = idx
                    return true
                end,
            }
            local wimMod = {
                curClickPos = nil,
                GetInstancedBuildingClickIndex = function(self, posOrIdx) return nil end,
                ClickWorld = function(self, optArg)
                    if self._mode == "void_via_getidx" then
                        local idx = self:GetInstancedBuildingClickIndex(self.curClickPos)
                        if idx and idx > 0 then
                            UIUtil:OnClickWorld(idx)
                        end
                        return nil
                    end
                    return nil
                end,
                OnInputClick = function(self, a1, a2, a3)
                    return self:ClickWorld()
                end,
            }
            package.loaded["Scene.WorldScene.SubModule.WorldInputManager"] = wimMod
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                local mIdx = 20 * 1000 + 30 + 1
                mgr.allViewPoints = { [mIdx] = { pointIndex = mIdx, mainIndex = mIdx, pointType = 4 } }
                mgr.allObj = { [mIdx] = { pointIndex = mIdx, _isProxyMode = true } }
                _G.ApplyLastZWorldMaster()

                local wim = require("Scene.WorldScene.SubModule.WorldInputManager")
                -- 1. GetInstancedBuildingClickIndex accepts Vector3 world pos
                _G._vecClickIdx = wim:GetInstancedBuildingClickIndex({ x = 30.0, y = 0.0, z = 20.0 })

                -- 2. Void origClickWorld that resolved via GetInstancedBuildingClickIndex must fire UIUtil:OnClickWorld ONLY ONCE
                wim._mode = "void_via_getidx"
                wim.curClickPos = { x = 30.0, y = 0.0, z = 20.0 }
                wim:ClickWorld()
                _G._callsAfterVoidGetIdx = #_G._testOnClickWorldCalls

                -- 3. 1-arg ClickWorld(self) when origClickWorld returns nil without calling GetInstancedBuildingClickIndex resolves curClickPos
                _G._testOnClickWorldCalls = {}
                wim._mode = "direct_nil"
                wim.curClickPos = { x = 30.0, y = 0.0, z = 20.0 }
                wim:ClickWorld()
                _G._callsAfter1ArgClick = #_G._testOnClickWorldCalls
                _G._resolved1ArgIdx = _G._testOnClickWorldCalls[1]
                """
            )
            expected_idx = 20 * 1000 + 30 + 1
            self.assertEqual(lua.eval("_G._vecClickIdx"), expected_idx)
            self.assertEqual(lua.eval("_G._callsAfterVoidGetIdx"), 1, "Void origClickWorld must NOT double-fire UIUtil:OnClickWorld")
            self.assertEqual(lua.eval("_G._callsAfter1ArgClick"), 1, "1-arg ClickWorld() must resolve proxied monster from curClickPos")
            self.assertEqual(lua.eval("_G._resolved1ArgIdx"), expected_idx)

    def test_lua_monster_update_game_object_refreshes_type_level_and_sync_count(self) -> None:
        """lupa: wmo.UpdateGameObject refreshes monsterInfo/icon/level, GetMonsterCategory handles nil pointInfo, and _syncMasterObjCount resets on in-place clear."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testIcons = {}
            _G._testLabels = {}
            _G._testNextH = 10
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self) end,
                Destroy = function(self) end,
                UpdateGameObject = function(self) end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function(_, pos, path, cfg)
                        _G._testNextH = _G._testNextH + 1
                        _G._testIcons[_G._testNextH] = { path = path }
                        return _G._testNextH
                    end,
                    UpdateIcon = function(_, h, pos, path, cfg)
                        _G._testIcons[h] = { path = path }
                        return h
                    end,
                    RemoveIcon = function(_, h) _G._testIcons[h] = nil end,
                }
                local lr = {
                    AddLabel = function(_, pos, lv, cfg)
                        _G._testNextH = _G._testNextH + 1
                        _G._testLabels[_G._testNextH] = { lv = lv }
                        return _G._testNextH
                    end,
                    RemoveLabel = function(_, h) _G._testLabels[h] = nil end,
                    UpdateLabel = function(_, h, pos, lv)
                        _G._testLabels[h] = { lv = lv }
                        return h
                    end,
                }
                DataCenter.MonsterTemplateManager = {
                    GetTableValue = function(_, mid, key)
                        if mid == 105 then return 99 end
                        return 15
                    end,
                }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 4
                mgr.GetIconRenderer = function() return ir end
                mgr.GetLabelRenderer = function() return lr end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.CreateObject = function(self, idx)
                    self.allObj[idx] = { pointIndex = idx }
                end
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                local idx = 999 * 1000 + 999 + 1
                mgr.allViewPoints[idx] = {
                    pointIndex = idx,
                    mainIndex = idx,
                    pointType = 4,
                    pointInfo = { pointType = 4, monsterInfo = { type = 3, monsterId = 102 } },
                }
                local obj = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                obj:CreateGameObject()
                mgr.allObj[idx] = obj

                _G._beforePath = obj._proxyIconPath
                _G._beforeLv = obj._proxyLabelLv

                -- Mutate monsterInfo in place to BOSS mid=105 lv=99 and call UpdateGameObject
                mgr.allViewPoints[idx].pointInfo.monsterInfo = { type = 14, monsterId = 105 }
                obj:UpdateGameObject()
                _G._afterPath = obj._proxyIconPath
                _G._afterLv = obj._proxyLabelLv

                -- Test _ShouldUseNear3D with nil pointInfo (even when GetPointInfo returns nil) and self.monsterInfo.type=14
                mgr.allViewPoints[idx] = nil
                _G._MasterToggles.showBoomers = false
                _G._nilPiMode = obj:_ShouldUseNear3D(nil)
                _G._MasterToggles.showBoomers = true

                -- Test _syncMasterObjCount reset on in-place DestroyAll clear (same table ref, next(allObj) == nil)
                local sameRef = mgr.allObj
                mgr:CreateObject(1001)
                mgr:CreateObject(1002)
                _G._countBeforeClear = _G._MasterObjCount
                for k in pairs(sameRef) do sameRef[k] = nil end
                mgr:CreateObject(1003)
                _G._countAfterRecreate = _G._MasterObjCount
                """
            )
            self.assertEqual(lua.eval("_G._beforePath"), "Assets/Main/Sprites/LodIcon/G_Sj_iocnboss_1.png")
            self.assertEqual(lua.eval("_G._beforeLv"), 15)
            self.assertEqual(lua.eval("_G._afterPath"), "Assets/Main/Sprites/LodIcon/UIworld_img_boss.png")
            self.assertEqual(lua.eval("_G._afterLv"), 99)
            self.assertEqual(lua.eval("_G._nilPiMode"), "HIDDEN")
            self.assertGreaterEqual(lua.eval("_G._countBeforeClear"), 2)
            self.assertEqual(lua.eval("_G._countAfterRecreate"), 1, "_syncMasterObjCount must reset count when same allObj table is cleared in place")

    def test_lua_proxy_monster_labels_cleared_at_lod5_and_budget_drain(self) -> None:
        """lupa: zooming to lodLv>=5 clears all active proxy monster labels both immediately and across LABELS budget ticks."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testMockClock = 100.0
            os.clock = function() return _G._testMockClock end
            _G._testLabels = {}
            _G._testNextLblH = 0
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self)
                    self.gameObject = {
                        _active = true,
                        SetActive = function(go, v) go._active = v end,
                        GetComponentsInChildren = function() return { Length = 0 } end,
                    }
                end,
                Destroy = function(self)
                    self.gameObject = nil
                    self.instance = nil
                end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function(_, pos, path, cfg) return 1 end,
                    UpdateIcon = function(_, h) return h end,
                    RemoveIcon = function() end,
                    Clear = function() end,
                }
                local lr = {
                    AddLabel = function(_, pos, lv, cfg)
                        _G._testNextLblH = _G._testNextLblH + 1
                        local h = _G._testNextLblH
                        _G._testLabels[h] = lv
                        return h
                    end,
                    RemoveLabel = function(_, h)
                        _G._testLabels[h] = nil
                        if _G._testAdvanceClockOnRemove then
                            _G._testMockClock = _G._testMockClock + 0.0002
                        end
                    end,
                    Clear = function() _G._testLabels = {} end,
                }
                local function countLabels()
                    local c = 0
                    for _ in pairs(_G._testLabels) do c = c + 1 end
                    return c
                end
                DataCenter.MonsterTemplateManager = { GetTableValue = function() return 15 end }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 4
                mgr.curCameraTarget = { x = 500, y = 0, z = 500, Set = function() end }
                mgr.GetIconRenderer = function() return ir end
                mgr.GetLabelRenderer = function() return lr end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.OnLodChanged = function(self, lod) self.lodLv = lod end
                SceneManager.World = {
                    GetCurTarget = function() return 500, 0, 500 end,
                    GetLodLevel = function() return mgr.lodLv end,
                }
                CS.SceneManager.World = SceneManager.World
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                local function spawnAt(x, y)
                    local idx = y * 1000 + x + 1
                    mgr.allViewPoints[idx] = {
                        pointIndex = idx,
                        mainIndex = idx,
                        pointType = 4,
                        pointInfo = { pointType = 4, monsterInfo = { type = 2, monsterId = 101 } },
                    }
                    local o = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                    o:CreateGameObject()
                    mgr.allObj[idx] = o
                end

                -- Part A: 500 proxied monsters at lodLv=4 -> OnLodChanged(7) clears all 500 labels
                for i = 0, 499 do
                    spawnAt(10 + (i % 40), 10 + math.floor(i / 40))
                end
                _G._lblCountAtLod4 = countLabels()
                mgr:OnLodChanged(7)
                _G._lblCountAfterLod4To7 = countLabels()

                -- Part B: lodLv=7 -> 2 at (500,500) -> pan (10,10) -> pan (990,990) -> pan (500,500) -> OnLodChanged(7)
                -- with os.clock advancing per RemoveLabel so OnLodChanged hits budget and LABELS phase finishes drain
                for i = 0, 59 do
                    spawnAt(490 + (i % 10), 490 + math.floor(i / 10))
                    spawnAt(10 + (i % 10), 10 + math.floor(i / 10))
                end
                _G.ApplyLastZWorldMaster()
                local streamerFn = nil
                local seen05 = 0
                for i = 1, #_G._testTimerQueue do
                    local item = _G._testTimerQueue[i]
                    if item and item.delay == 0.05 then
                        seen05 = seen05 + 1
                        if seen05 == 3 then streamerFn = item.fn; break end
                    end
                end
                local function drainStreamer(maxTicks)
                    for _ = 1, (maxTicks or 40) do
                        _G._testTimerQueue = {}
                        streamerFn()
                        for i = 1, #_G._testTimerQueue do
                            streamerFn = _G._testTimerQueue[i].fn
                        end
                        if _G._MasterLodDirty ~= true and _G._MasterStreamActive ~= true then
                            break
                        end
                    end
                end

                mgr:OnLodChanged(2)
                drainStreamer(20)
                SceneManager.World.GetCurTarget = function() return 10, 0, 10 end
                drainStreamer(20)
                SceneManager.World.GetCurTarget = function() return 990, 0, 990 end
                drainStreamer(20)
                SceneManager.World.GetCurTarget = function() return 500, 0, 500 end
                drainStreamer(20)

                _G._testAdvanceClockOnRemove = true
                mgr:OnLodChanged(7)
                _G._lblCountMidBudget = countLabels()
                drainStreamer(40)
                _G._testAdvanceClockOnRemove = false
                _G._lblCountAfterDrain = countLabels()
                _G._remainingTrackedLabels = 0
                for _ in pairs(_G._MasterProxyMonsterLabels) do
                    _G._remainingTrackedLabels = _G._remainingTrackedLabels + 1
                end
                """
            )
            self.assertEqual(lua.eval("_G._lblCountAtLod4"), 500)
            self.assertEqual(lua.eval("_G._lblCountAfterLod4To7"), 0)
            self.assertGreater(lua.eval("_G._lblCountMidBudget"), 0, "Expected budget break before all labels drained")
            self.assertLess(lua.eval("_G._lblCountMidBudget"), 500, "OnLodChanged(7) should start draining within 2ms budget")
            self.assertEqual(lua.eval("_G._lblCountAfterDrain"), 0, "LABELS phase must drain 100% of remaining proxy labels")
            self.assertEqual(lua.eval("_G._remainingTrackedLabels"), 0)

    def test_lua_incremental_5tile_pan_updates_world_res_instanced_labels(self) -> None:
        """lupa: 5-tile and 2-tile incremental camera pans trigger WorldResObjectInstanced label show/hide without starvation."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testCamX = 500
            _G._testCamY = 500
            _G._testMockClock = 100.0
            os.clock = function() return _G._testMockClock end
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            TableName = TableName or {}
            TableName.GatherResource = "GatherResource"
            GetTableData = function() return 1 end
            local wroiCls = {
                _class_type = { __cname = "WorldResObjectInstanced" },
                RefreshInstancedModel = function() end,
                RemoveInstancedModel = function() end,
                RefreshInstancedFarIcon = function() end,
                RefreshInstancedLabel = function(self, info)
                    self._labelShown = self:_ShouldShowInstancedLabel(info)
                end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldResObjectInstanced"] = wroiCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function() return 1 end,
                    UpdateIcon = function(_, h) return h end,
                    RemoveIcon = function() end,
                }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 2
                mgr.curCameraTarget = { x = 500, y = 0, z = 500, Set = function() end }
                mgr.GetIconRenderer = function() return ir end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                SceneManager.World = {
                    GetCurTarget = function() return _G._testCamX, 0, _G._testCamY end,
                    GetLodLevel = function() return mgr.lodLv end,
                }
                CS.SceneManager.World = SceneManager.World
                local wroiCls = require("SlgEngine.DataCenter.WorldPointManager.WorldResObjectInstanced")
                local idx500 = 500 * 1000 + 500 + 1
                local idx600 = 500 * 1000 + 600 + 1
                for _, idx in ipairs({ idx500, idx600 }) do
                    local info = { pointType = 7, resourceInfo = { resourceId = 1 } }
                    mgr.allViewPoints[idx] = { pointIndex = idx, mainIndex = idx, pointType = 7, pointInfo = info }
                    mgr.allObj[idx] = setmetatable({ pointIndex = idx, lodLv = 2 }, { __index = wroiCls })
                end
                _G.ApplyLastZWorldMaster()

                local streamerFn = nil
                local seen05 = 0
                for i = 1, #_G._testTimerQueue do
                    local item = _G._testTimerQueue[i]
                    if item and item.delay == 0.05 then
                        seen05 = seen05 + 1
                        if seen05 == 3 then streamerFn = item.fn; break end
                    end
                end
                local function drain()
                    for _ = 1, 10 do
                        _G._testTimerQueue = {}
                        streamerFn()
                        for i = 1, #_G._testTimerQueue do
                            streamerFn = _G._testTimerQueue[i].fn
                        end
                        if _G._MasterLodDirty ~= true and _G._MasterStreamActive ~= true then
                            break
                        end
                    end
                end

                drain()
                _G._r500Before = mgr.allObj[idx500]._labelShown
                _G._r600Before = mgr.allObj[idx600]._labelShown

                -- 5-tile incremental pan from (500,500) to (600,500)
                for cx = 505, 600, 5 do
                    _G._testCamX = cx
                    drain()
                end
                _G._r500After5 = mgr.allObj[idx500]._labelShown
                _G._r600After5 = mgr.allObj[idx600]._labelShown

                -- 2-tile incremental pan back from (600,500) to (500,500)
                for cx = 598, 500, -2 do
                    _G._testCamX = cx
                    drain()
                end
                _G._r500AfterBack2 = mgr.allObj[idx500]._labelShown
                _G._r600AfterBack2 = mgr.allObj[idx600]._labelShown
                """
            )
            self.assertTrue(lua.eval("_G._r500Before"))
            self.assertFalse(lua.eval("_G._r600Before"))
            self.assertFalse(lua.eval("_G._r500After5"), "(500,500) resource label must hide after 5-tile incremental pan to (600,500)")
            self.assertTrue(lua.eval("_G._r600After5"), "(600,500) resource label must show after 5-tile incremental pan to (600,500)")
            self.assertTrue(lua.eval("_G._r500AfterBack2"))
            self.assertFalse(lua.eval("_G._r600AfterBack2"))

    def test_lua_void_update_icon_and_non_table_click_guard(self) -> None:
        """lupa: void ir.UpdateIcon updates _proxyIconPath and GetInstancedBuildingClickIndex(true) returns nil safely."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(x, z, _) return math.floor(x), math.floor(z) end,
            }
            ForceChangeScene = { World = 1 }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function() end,
                Destroy = function() end,
                UpdateGameObject = function() end,
            }
            local wimMod = {
                GetInstancedBuildingClickIndex = function() return nil end,
                ClickWorld = function() return nil end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            package.loaded["Scene.WorldScene.SubModule.WorldInputManager"] = wimMod
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function(_, pos, path, cfg) return 42 end,
                    UpdateIcon = function(_, h, pos, path, cfg)
                        -- Void UpdateIcon (mutates in place, returns nil)
                        _G._lastVoidUpdatePath = path
                        return nil
                    end,
                    RemoveIcon = function() end,
                }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 7
                mgr.GetIconRenderer = function() return ir end
                mgr.GetLabelRenderer = function() return nil end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                local idx = 500 * 1000 + 500 + 1
                mgr.allViewPoints[idx] = {
                    pointIndex = idx,
                    mainIndex = idx,
                    pointType = 4,
                    pointInfo = { pointType = 4, monsterInfo = { type = 3, monsterId = 102 } },
                }
                local obj = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                obj:CreateGameObject()
                mgr.allObj[idx] = obj

                _G._handleBefore = obj._proxyIconHandle
                _G._pathBefore = obj._proxyIconPath

                mgr.allViewPoints[idx].pointInfo.monsterInfo = { type = 14, monsterId = 105 }
                obj:UpdateGameObject()
                _G._handleAfter = obj._proxyIconHandle
                _G._pathAfter = obj._proxyIconPath

                local wim = require("Scene.WorldScene.SubModule.WorldInputManager")
                _G._okBoolClick, _G._resBoolClick = pcall(wim.GetInstancedBuildingClickIndex, wim, true)
                _G._okStrClick, _G._resStrClick = pcall(wim.GetInstancedBuildingClickIndex, wim, "bad_input")
                """
            )
            self.assertEqual(lua.eval("_G._handleBefore"), 42)
            self.assertEqual(lua.eval("_G._pathBefore"), "Assets/Main/Sprites/LodIcon/G_Sj_iocnboss_1.png")
            self.assertEqual(lua.eval("_G._handleAfter"), 42, "Void UpdateIcon must preserve existing _proxyIconHandle")
            self.assertEqual(lua.eval("_G._pathAfter"), "Assets/Main/Sprites/LodIcon/UIworld_img_boss.png", "Void UpdateIcon must update _proxyIconPath")
            self.assertTrue(lua.eval("_G._okBoolClick"), "GetInstancedBuildingClickIndex(true) must not throw")
            self.assertIsNone(lua.eval("_G._resBoolClick"))
            self.assertTrue(lua.eval("_G._okStrClick"), "GetInstancedBuildingClickIndex('bad_input') must not throw")
            self.assertIsNone(lua.eval("_G._resStrClick"))

    def test_lua_background_world_preloader_covers_row_999_and_col_999(self) -> None:
        """lupa: StartBackgroundWorldPreloader svLod=1 grid covers 100% of 0..999 tiles including x=999 and y=999."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                _G._sentSectors = {}
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.DoSendViewRequest = function(self, cx, cy, svLod, sid)
                    _G._sentSectors[#_G._sentSectors + 1] = { x = cx, y = cy, lod = svLod }
                end
                _G._testTimerQueue = {}
                _G.StartBackgroundWorldPreloader(true)

                local guard = 0
                while guard < 200 and #_G._testTimerQueue > 0 do
                    guard = guard + 1
                    local q = _G._testTimerQueue
                    _G._testTimerQueue = {}
                    local progressed = false
                    for i = 1, #q do
                        local item = q[i]
                        if item and item.delay <= 0.15 and item.fn then
                            item.fn()
                            progressed = true
                        end
                    end
                    if not progressed then break end
                end
                """
            )
            sectors = _lua_to_py(lua.eval("_G._sentSectors"))
            self.assertGreater(len(sectors), 0)
            xs_sent = {int(s["x"]) for s in sectors}
            ys_sent = {int(s["y"]) for s in sectors}
            # svLod = 1 returns 71x101 box (half-width 35, half-height 50)
            for tx in range(1000):
                self.assertTrue(any(abs(tx - cx) <= 35 for cx in xs_sent), f"Tile x={tx} is uncovered by StartBackgroundWorldPreloader xs={sorted(xs_sent)}")
            for ty in range(1000):
                self.assertTrue(any(abs(ty - cy) <= 50 for cy in ys_sent), f"Tile y={ty} is uncovered by StartBackgroundWorldPreloader ys={sorted(ys_sent)}")
            self.assertGreaterEqual(max(ys_sent), 949, f"Expected max(ys) >= 949 so y=999 is covered, got {max(ys_sent)}")

    def test_lua_refresh_master_overlay_ui_re_layers_on_child_count_change(self) -> None:
        """lupa: RefreshMasterOverlayUI re-calls SetAsLastSibling when m_topCanvas.childCount changes in same scene and skips when unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testSiblingCalls = 0
            _G._testCanvasChildCount = 2
            _G._testBarSibIdx = 1
            local function makeGo()
                local go = { activeSelf = true, layer = 5 }
                go.transform = {
                    parent = nil,
                    SetParent = function(self, p) self.parent = p end,
                    GetSiblingIndex = function() return _G._testBarSibIdx end,
                    SetAsLastSibling = function()
                        _G._testSiblingCalls = _G._testSiblingCalls + 1
                        _G._testBarSibIdx = _G._testCanvasChildCount - 1
                    end,
                }
                function go:AddComponent()
                    return {
                        anchorMin = CS.UnityEngine.Vector2.zero,
                        anchorMax = CS.UnityEngine.Vector2.one,
                        pivot = CS.UnityEngine.Vector2.zero,
                        anchoredPosition = CS.UnityEngine.Vector2.zero,
                        sizeDelta = CS.UnityEngine.Vector2(1060, 32),
                        offsetMin = CS.UnityEngine.Vector2.zero,
                        offsetMax = CS.UnityEngine.Vector2.zero,
                        color = {},
                        text = "",
                    }
                end
                function go:GetComponent() return { sizeDelta = CS.UnityEngine.Vector2(1060, 32) } end
                function go:SetActive(v) self.activeSelf = v end
                return go
            end
            CS.UnityEngine.GameObject = function() return makeGo() end
            CS.UnityEngine.UI = { Image = {} }
            CS.TMPro = { TextMeshProUGUI = {}, TextAlignmentOptions = { Center = 1 } }
            CS.UnityEngine.Color = function(r,g,b,a) return {r=r,g=g,b=b,a=a} end
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local topCanvas = setmetatable({
                    gameObject = { layer = 5 },
                    Find = function() return nil end,
                }, {
                    __index = function(_, k)
                        if k == "childCount" then return _G._testCanvasChildCount end
                    end,
                })
                UIManager.GetInstance = function()
                    return {
                        __cProjectStateReady = true,
                        m_topCanvas = topCanvas,
                    }
                end
                SceneManager.CurrSceneID = 2

                -- 1. Creation (childCount=2) -> calls SetAsLastSibling (1)
                _G.RefreshMasterOverlayUI()
                _G._callsAfterCreate = _G._testSiblingCalls

                -- 2. Repeated idle refreshes in same scene with same childCount -> skips SetAsLastSibling (still 1)
                _G.RefreshMasterOverlayUI()
                _G.RefreshMasterOverlayUI()
                _G._callsAfterIdle = _G._testSiblingCalls

                -- 3. New popup added to m_topCanvas in same scene (childCount: 2 -> 3) -> re-calls SetAsLastSibling (2)
                _G._testCanvasChildCount = 3
                _G.RefreshMasterOverlayUI()
                _G._callsAfterChildAdded = _G._testSiblingCalls

                -- 4. Idle refresh with childCount=3 -> skips (still 2)
                _G.RefreshMasterOverlayUI()
                _G._callsAfterChildIdle = _G._testSiblingCalls

                -- 5. Sibling reordered in front without changing childCount -> re-calls SetAsLastSibling (3)
                _G._testBarSibIdx = 1
                _G.RefreshMasterOverlayUI()
                _G._callsAfterReordered = _G._testSiblingCalls
                """
            )
            self.assertEqual(lua.eval("_G._callsAfterCreate"), 1)
            self.assertEqual(lua.eval("_G._callsAfterIdle"), 1)
            self.assertEqual(lua.eval("_G._callsAfterChildAdded"), 2)
            self.assertEqual(lua.eval("_G._callsAfterChildIdle"), 2)
            self.assertEqual(lua.eval("_G._callsAfterReordered"), 3)

    def test_lua_zoom_back_restores_proxy_monster_labels_mid_and_post_drain(self) -> None:
        """lupa: zooming back lodLv>=5->4 mid-LABELS drain or post-full drain restores 100% of proxy monster labels without icon churn."""
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testMockClock = 100.0
            os.clock = function() return _G._testMockClock end
            _G._testLabels = {}
            _G._testNextLblH = 0
            _G._testIconAdds = 0
            _G._testIconUpdates = 0
            _G._testAdvanceClockOnLabelOp = false
            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            local wmoCls = {
                _class_type = { __cname = "WorldMonsterObject" },
                CreateGameObject = function(self)
                    self.gameObject = {
                        _active = true,
                        SetActive = function(go, v) go._active = v end,
                        GetComponentsInChildren = function() return { Length = 0 } end,
                    }
                end,
                Destroy = function(self)
                    self.gameObject = nil
                    self.instance = nil
                end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject"] = wmoCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local ir = {
                    AddIcon = function(_, pos, path, cfg)
                        _G._testIconAdds = _G._testIconAdds + 1
                        return _G._testIconAdds
                    end,
                    UpdateIcon = function(_, h)
                        _G._testIconUpdates = _G._testIconUpdates + 1
                        return h
                    end,
                    RemoveIcon = function() end,
                    Clear = function() end,
                }
                local lr = {
                    AddLabel = function(_, pos, lv, cfg)
                        _G._testNextLblH = _G._testNextLblH + 1
                        local h = _G._testNextLblH
                        _G._testLabels[h] = lv
                        if _G._testAdvanceClockOnLabelOp then
                            _G._testMockClock = _G._testMockClock + 0.0002
                        end
                        return h
                    end,
                    RemoveLabel = function(_, h)
                        _G._testLabels[h] = nil
                        if _G._testAdvanceClockOnLabelOp then
                            _G._testMockClock = _G._testMockClock + 0.0002
                        end
                    end,
                    Clear = function() _G._testLabels = {} end,
                }
                local function countTbl(t)
                    local c = 0
                    for _ in pairs(t or {}) do c = c + 1 end
                    return c
                end
                DataCenter.MonsterTemplateManager = { GetTableValue = function() return 15 end }
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 4
                mgr.curCameraTarget = { x = 500, y = 0, z = 500, Set = function() end }
                mgr.GetIconRenderer = function() return ir end
                mgr.GetLabelRenderer = function() return lr end
                mgr.GetPointInfo = function(self, idx)
                    local vp = self.allViewPoints[idx]
                    return vp and vp.pointInfo or nil
                end
                mgr.OnLodChanged = function(self, lod) self.lodLv = lod end
                SceneManager.World = {
                    GetCurTarget = function() return 500, 0, 500 end,
                    GetLodLevel = function() return mgr.lodLv end,
                }
                CS.SceneManager.World = SceneManager.World
                _G.ApplyLastZWorldMaster()

                local wmoCls = require("SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
                for i = 0, 499 do
                    local x = 10 + (i % 40)
                    local y = 10 + math.floor(i / 40)
                    local idx = y * 1000 + x + 1
                    mgr.allViewPoints[idx] = {
                        pointIndex = idx,
                        mainIndex = idx,
                        pointType = 4,
                        pointInfo = { pointType = 4, monsterInfo = { type = 2, monsterId = 101 } },
                    }
                    local o = setmetatable({ pointIndex = idx }, { __index = wmoCls })
                    o:CreateGameObject()
                    mgr.allObj[idx] = o
                end
                _G.ApplyLastZWorldMaster()

                local streamerFn = nil
                local seen05 = 0
                for i = 1, #_G._testTimerQueue do
                    local item = _G._testTimerQueue[i]
                    if item and item.delay == 0.05 then
                        seen05 = seen05 + 1
                        if seen05 == 3 then streamerFn = item.fn; break end
                    end
                end
                local function stepStreamer()
                    _G._testTimerQueue = {}
                    streamerFn()
                    for i = 1, #_G._testTimerQueue do
                        streamerFn = _G._testTimerQueue[i].fn
                    end
                end
                local function drainStreamer(maxTicks)
                    for _ = 1, (maxTicks or 80) do
                        stepStreamer()
                        if _G._MasterLodDirty ~= true and _G._MasterStreamActive ~= true then
                            break
                        end
                    end
                end

                _G._testPcallErrors = {}
                local origPcall = pcall
                pcall = function(fn, ...)
                    local ok, r1, r2, r3 = origPcall(fn, ...)
                    if not ok then
                        _G._testPcallErrors[#_G._testPcallErrors + 1] = tostring(r1)
                    end
                    return ok, r1, r2, r3
                end

                _G._initLbl = countTbl(_G._testLabels)
                _G._initProxy = countTbl(_G._MasterProxyMonsters)

                -- Scenario A: 4 -> 7 mid-LABELS drain -> 4 + drain
                _G._testAdvanceClockOnLabelOp = true
                mgr:OnLodChanged(7)
                stepStreamer()
                _G._midDrainPhase = _G._MasterReconcilePass and _G._MasterReconcilePass.phase or "NONE"
                _G._midDrainLbl = countTbl(_G._testLabels)

                mgr:OnLodChanged(4)
                drainStreamer(80)
                _G._afterMidZoomBackLbl = countTbl(_G._testLabels)
                _G._afterMidZoomBackMap = countTbl(_G._MasterProxyMonsterLabels)

                -- Scenario B: 4 -> 7 full drain to 0 -> 4 + drain
                mgr:OnLodChanged(7)
                drainStreamer(80)
                _G._afterFullDrainLbl = countTbl(_G._testLabels)
                _G._afterFullDrainMap = countTbl(_G._MasterProxyMonsterLabels)

                mgr:OnLodChanged(4)
                drainStreamer(80)
                _G._afterPostZoomBackLbl = countTbl(_G._testLabels)
                _G._afterPostZoomBackMap = countTbl(_G._MasterProxyMonsterLabels)

                -- Verify proto.Close resets _MasterProxyMonsters
                mgr:Close()
                _G._afterCloseProxy = countTbl(_G._MasterProxyMonsters)

                pcall = origPcall
                """
            )
            self.assertEqual(lua.eval("#_G._testPcallErrors"), 0)
            self.assertEqual(lua.eval("_G._initLbl"), 500)
            self.assertEqual(lua.eval("_G._initProxy"), 500)
            self.assertEqual(lua.eval("_G._midDrainPhase"), "LABELS")
            self.assertGreater(lua.eval("_G._midDrainLbl"), 0)
            self.assertLess(lua.eval("_G._midDrainLbl"), 500)
            self.assertEqual(lua.eval("_G._afterMidZoomBackLbl"), 500)
            self.assertEqual(lua.eval("_G._afterMidZoomBackMap"), 500)
            self.assertEqual(lua.eval("_G._afterFullDrainLbl"), 0)
            self.assertEqual(lua.eval("_G._afterFullDrainMap"), 0)
            self.assertEqual(lua.eval("_G._afterPostZoomBackLbl"), 500)
            self.assertEqual(lua.eval("_G._afterPostZoomBackMap"), 500)
            self.assertEqual(lua.eval("_G._testIconAdds"), 500)
            self.assertEqual(lua.eval("_G._testIconUpdates"), 0)
            self.assertEqual(lua.eval("_G._afterCloseProxy"), 0)

    def test_lua_background_world_preloader_tiny_map_50x50_and_1000x1000(self) -> None:
        """lupa: StartBackgroundWorldPreloader handles tiny 50x50 maps (1 sector, 0 errors) and preserves 192 sectors on 1000x1000."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                local function runPreload(w, h)
                    _G.TileCountX = w
                    _G.TileCountY = h
                    _G._sentSectors = {}
                    mgr.DoSendViewRequest = function(self, cx, cy, svLod, sid)
                        _G._sentSectors[#_G._sentSectors + 1] = { x = cx, y = cy, lod = svLod }
                    end
                    _G._testTimerQueue = {}
                    local ok, res = pcall(_G.StartBackgroundWorldPreloader, true)
                    if not ok then return ok, tostring(res), {} end
                    local guard = 0
                    while guard < 200 and #_G._testTimerQueue > 0 do
                        guard = guard + 1
                        local q = _G._testTimerQueue
                        _G._testTimerQueue = {}
                        local progressed = false
                        for i = 1, #q do
                            local item = q[i]
                            if item and item.delay <= 0.15 and item.fn then
                                item.fn()
                                progressed = true
                            end
                        end
                        if not progressed then break end
                    end
                    return true, res, _G._sentSectors
                end
                _G._ok50, _G._res50, _G._sec50 = runPreload(50, 50)
                _G._ok1000, _G._res1000, _G._sec1000 = runPreload(1000, 1000)
                """
            )
            self.assertTrue(lua.eval("_G._ok50"), f"50x50 preloader errored: {lua.eval('_G._res50')}")
            sec50 = _lua_to_py(lua.eval("_G._sec50"))
            self.assertEqual(len(sec50), 1)
            for tx in range(50):
                self.assertTrue(any(abs(tx - int(s["x"])) <= 35 for s in sec50))
            for ty in range(50):
                self.assertTrue(any(abs(ty - int(s["y"])) <= 50 for s in sec50))

            self.assertTrue(lua.eval("_G._ok1000"), f"1000x1000 preloader errored: {lua.eval('_G._res1000')}")
            sec1000 = _lua_to_py(lua.eval("_G._sec1000"))
            self.assertEqual(len(sec1000), 192)

    def test_lua_no_stale_disk_autoload_and_clean_cache_overwrites_bloat(self) -> None:
        """lupa: Boot/RestoreWorldMapCache never auto-load disk ghosts; SaveWorldCacheToDisk overwrites bloated files and skips monsters."""
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            target_file = cache_dir / "world_map_cache_s702.json"
            bloated_payload = {
                str(500000 + i): {
                    "pointType": 6,
                    "mainIndex": 500000 + i,
                    "serverId": 702,
                    "buildInfo": {"buildId": 400000, "ownerUid": f"stale_{i}", "name": "StaleGhostHQ" * 6},
                }
                for i in range(1, 200)
            }
            target_file.write_text(json.dumps(bloated_payload), encoding="utf-8")
            self.assertGreater(target_file.stat().st_size, 15000)

            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=str(cache_dir), active_sid=702)
            # Boot must NOT have auto-loaded stale disk cache
            self.assertEqual(lua.eval("next(_G._PersistentWorldPointCacheByServer[702] or {})"), None)
            lua.execute("_G.RestoreWorldMapCache(702)")
            self.assertEqual(lua.eval("next(DataCenter.WorldPointManager.allViewPoints or {})"), None)

            # Save a small clean live cache (plus a monster pt=4 that must be excluded from disk)
            lua.execute(
                r"""
                _G._PersistentWorldPointCacheByServer[702] = {
                    [500501] = { pointType = 6, mainIndex = 500501, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "live_1", name = "LiveHQ" } },
                    [500510] = { pointType = 4, mainIndex = 500510, serverId = 702, monsterInfo = { type = 1 } },
                }
                _G._WorldCacheDirtyCount[702] = 2
                _G._WorldCacheLastSaveTs[702] = 0
                _G.SaveWorldCacheToDisk(702, true)
                """
            )
            saved = json.loads(target_file.read_text(encoding="utf-8"))
            self.assertIn("500501", saved)
            self.assertNotIn("500510", saved, "Ephemeral monsters (pointType == 4) must NOT be saved to disk cache")
            self.assertNotIn("500001", saved, "Bloated stale disk cache must be cleanly overwritten by smaller live cache")

    def test_lua_hq_move_2x2_clash_and_live_aoi_reconciliation(self) -> None:
        """lupa: AddPointInfo purges moved/clashing HQs & footprint RSS; ReconcileAoiPoints purges inner-box vacated entities and preserves outside."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 3
                mgr.reqPos = { x = 500, y = 500 }
                mgr.allViewPoints = {}
                mgr.allObj = {}
                mgr.toBuildSet = {}
                mgr.AddPointInfo = function(self, idx, info)
                    self.allViewPoints[idx] = { pointIndex = idx, mainIndex = info.mainIndex or idx, pointType = info.pointType, pointInfo = info }
                    self.allObj[idx] = { pointIndex = idx }
                end
                mgr.RemovePointInfo = function(self, idx, forceRemove, isOutOfView)
                    if forceRemove == true and isOutOfView ~= true then
                        self.allViewPoints[idx] = nil
                        self.allObj[idx] = nil
                    end
                end
                mgr.HandleViewPointsReply = function(self, msg) return true end
                _G.ApplyLastZWorldMaster()

                local function idxOf(x, y) return y * 1000 + x + 1 end
                _G._tIdxHqA1 = idxOf(500, 500)
                _G._tIdxHqA2 = idxOf(520, 520)
                _G._tIdxHqClash = idxOf(521, 520)
                _G._tIdxRssUnder = idxOf(521, 521)
                _G._tIdxNpcDead = idxOf(505, 505)
                _G._tIdxRssDead = idxOf(506, 505)
                _G._tIdxHqVacated = idxOf(510, 505)
                _G._tIdxOutside = idxOf(800, 800)

                -- 1. Place HQ A at (500, 500) -> verify freshness tag
                mgr:AddPointInfo(_G._tIdxHqA1, { pointType = 6, mainIndex = _G._tIdxHqA1, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "uid_A", name = "PlayerA" } })
                -- 2. Place HQ B at (521, 520) and RSS at (521, 521)
                mgr:AddPointInfo(_G._tIdxHqClash, { pointType = 6, mainIndex = _G._tIdxHqClash, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "uid_B", name = "PlayerB" } })
                mgr:AddPointInfo(_G._tIdxRssUnder, { pointType = 7, mainIndex = _G._tIdxRssUnder, serverId = 702, resourceInfo = { resourceId = 408 } })
                -- 3. Move HQ A to (520, 520): must purge old (500, 500), clashing HQ B at (521, 520), AND RSS at (521, 521)
                mgr:AddPointInfo(_G._tIdxHqA2, { pointType = 6, mainIndex = _G._tIdxHqA2, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "uid_A", name = "PlayerA" } })

                _G._afterMoveOldA = mgr.allViewPoints[_G._tIdxHqA1]
                _G._afterMoveNewA = mgr.allViewPoints[_G._tIdxHqA2]
                _G._afterMoveClashB = mgr.allViewPoints[_G._tIdxHqClash]
                _G._afterMoveRssUnder = mgr.allViewPoints[_G._tIdxRssUnder]
                _G._seenAtA = _G._afterMoveNewA and _G._afterMoveNewA._liveSeenAt or 0
                _G._sessIdMatch = (_G._afterMoveNewA and _G._afterMoveNewA._liveSessionId == _G._MasterLiveSessionId)

                -- 4. Verify SkipWorldPointForContinuesAoiVersion NEVER skips live updates
                _G._skipPt = mgr:SkipWorldPointForContinuesAoiVersion(_G._tIdxHqA2)
                _G._skipDes = mgr:SkipDesertForContinuesAoiVersion(_G._tIdxHqA2)

                -- 4b. Verify BuildManager.RemoveOneWorldBuildInView nil-id guard during World -> City DestroyAll
                DataCenter.BuildManager = {
                    inViewWorldBuild = { ["b1"] = true },
                    RemoveOneWorldBuildInView = function(selfBm, id)
                        selfBm.inViewWorldBuild[id] = nil
                    end,
                }
                _G.ApplyLastZWorldMaster()
                _G._nilRemOk = pcall(function()
                    DataCenter.BuildManager:RemoveOneWorldBuildInView(nil)
                    DataCenter.BuildManager:RemoveOneWorldBuildInView("b1")
                end)
                _G._b1Cleared = (DataCenter.BuildManager.inViewWorldBuild["b1"] == nil)

                -- 4c. Verify StartUp re-asserts aoiReconcileEnabled=true after vanilla resets it, and OnClickWorld uses dot-call
                mgr._masterCacheLifecycleHookedV86 = nil
                mgr._masterCacheLifecycleHookedV85 = nil
                mgr._origStartUpV8 = function(self) self.aoiReconcileEnabled = false; self.outOfViewOffX = 10 end
                mgr.StartUp = mgr._origStartUpV8
                _G.ApplyLastZWorldMaster()
                mgr:StartUp()
                _G._reconcileAfterStartUp = mgr.aoiReconcileEnabled
                _G._offXAfterStartUp = mgr.outOfViewOffX

                -- 4d. Verify 1-arg compiled-style UIUtil.OnClickWorld receives numeric index (NOT UIUtil table)
                local _dotArgType = nil
                UIUtil = {
                    OnClickWorld = function(curIndex)
                        _dotArgType = type(curIndex)
                        return true
                    end,
                }
                local wimMod = {
                    curClickPos = { x = 10, y = 0, z = 10 },
                    GetInstancedBuildingClickIndex = function() return nil end,
                    ClickWorld = function() return nil end,
                }
                package.loaded["Scene.WorldScene.SubModule.WorldInputManager"] = wimMod
                SceneUtils = { WorldToTileIndex = function() return 10011 end }
                ForceChangeScene = { World = 1 }
                mgr.allViewPoints[10011] = { pointIndex = 10011, mainIndex = 10011, pointType = 4 }
                mgr.allObj[10011] = { pointIndex = 10011, _isProxyMode = true }
                _G.ApplyLastZWorldMaster()
                wimMod:ClickWorld()
                _G._dotCallArgType = _dotArgType

                -- 5. Add NPC, RSS, vacated HQ inside (500,500) AOI box + an HQ outside at (800,800)
                mgr:AddPointInfo(_G._tIdxNpcDead, { pointType = 4, mainIndex = _G._tIdxNpcDead, serverId = 702, monsterInfo = { type = 2 } })
                mgr:AddPointInfo(_G._tIdxRssDead, { pointType = 7, mainIndex = _G._tIdxRssDead, serverId = 702, resourceInfo = { resourceId = 408 } })
                mgr:AddPointInfo(_G._tIdxHqVacated, { pointType = 6, mainIndex = _G._tIdxHqVacated, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "uid_Vacated", name = "Vacated" } })
                mgr:AddPointInfo(_G._tIdxOutside, { pointType = 6, mainIndex = _G._tIdxOutside, serverId = 702, buildInfo = { buildId = 400000, ownerUid = "uid_Out", name = "Outside" } })

                -- 6. Server reply for (500, 500, svLod=1) returns ONLY HQ A2 as live
                mgr:HandleViewPointsReply({ x = 500, y = 500, viewLvl = 1, serverId = 702, pointsIds = { _G._tIdxHqA2 } })
                mgr:ReconcileAoiPoints({ [_G._tIdxHqA2] = true }, 1)

                _G._afterRecHqA2 = mgr.allViewPoints[_G._tIdxHqA2]
                _G._afterRecNpcDead = mgr.allViewPoints[_G._tIdxNpcDead]
                _G._afterRecRssDead = mgr.allViewPoints[_G._tIdxRssDead]
                _G._afterRecHqVacated = mgr.allViewPoints[_G._tIdxHqVacated]
                _G._afterRecOutside = mgr.allViewPoints[_G._tIdxOutside]

                -- Collect removed UIDs from _MasterLiveRemovedRing
                local rUids = {}
                for _, item in pairs(_G._MasterLiveRemovedRing or {}) do
                    if type(item) == "table" and item.uid and item.uid ~= "" then
                        rUids[item.uid] = true
                    end
                end
                _G._removedB = (rUids["uid_B"] == true)
                _G._removedVacated = (rUids["uid_Vacated"] == true)
                _G._removedRssDead = (rUids["rss:702:" .. tostring(_G._tIdxRssDead)] == true)
                """
            )
            self.assertIsNone(lua.eval("_G._afterMoveOldA"), "Moved HQ old tile must be purged")
            self.assertIsNotNone(lua.eval("_G._afterMoveNewA"), "Moved HQ new tile must exist")
            self.assertIsNone(lua.eval("_G._afterMoveClashB"), "2x2 overlapping stale HQ must be purged")
            self.assertIsNone(lua.eval("_G._afterMoveRssUnder"), "Stale RSS under HQ 2x2 footprint must be purged")
            self.assertGreater(lua.eval("_G._seenAtA"), 0, "AddPointInfo must stamp _liveSeenAt")
            self.assertTrue(lua.eval("_G._sessIdMatch"), "AddPointInfo must stamp _liveSessionId")
            self.assertFalse(lua.eval("_G._skipPt"), "SkipWorldPointForContinuesAoiVersion must return false")
            self.assertFalse(lua.eval("_G._skipDes"), "SkipDesertForContinuesAoiVersion must return false")
            self.assertTrue(lua.eval("_G._nilRemOk"), "BuildManager.RemoveOneWorldBuildInView(nil) must not throw")
            self.assertTrue(lua.eval("_G._b1Cleared"), "BuildManager.RemoveOneWorldBuildInView(validId) must still remove entry")
            self.assertTrue(lua.eval("_G._reconcileAfterStartUp"), "proto.StartUp must re-assert aoiReconcileEnabled=true")
            self.assertEqual(lua.eval("_G._offXAfterStartUp"), 100000, "proto.StartUp must re-assert outOfViewOffX=100000")
            self.assertEqual(lua.eval("_G._dotCallArgType"), "number", "invokeUIOnClickWorld must dot-call UIUtil.OnClickWorld(curIndex)")
            self.assertIsNotNone(lua.eval("_G._afterRecHqA2"), "Live HQ inside AOI must remain")
            self.assertIsNone(lua.eval("_G._afterRecNpcDead"), "Dead NPC absent from AOI must be purged")
            self.assertIsNone(lua.eval("_G._afterRecRssDead"), "Depleted RSS absent from AOI must be purged")
            self.assertIsNone(lua.eval("_G._afterRecHqVacated"), "Vacated HQ absent from AOI must be purged")
            self.assertIsNotNone(lua.eval("_G._afterRecOutside"), "HQ outside queried AOI box must remain loaded")
            self.assertTrue(lua.eval("_G._removedB"), "Clashing HQ uid_B must appear in _MasterLiveRemovedRing")
            self.assertTrue(lua.eval("_G._removedVacated"), "Vacated HQ uid_Vacated must appear in _MasterLiveRemovedRing")
            self.assertTrue(lua.eval("_G._removedRssDead"), "Depleted RSS uid must appear in _MasterLiveRemovedRing")

    def test_lua_canyon_clash_instanced_battlefield_never_caches_or_duplicates_hqs(self) -> None:
        """lupa: During Canyon Clash (serverType=8 / sid=9044), HQs are never cached and teleporting destroys old 3D HQ."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=9044)
            lua.execute(
                r"""
                _G._bfRemoved = {}
                _G._bfDestroyed = {}
                _G._bfDeletedOov = 0
                LuaEntry.Player.serverId = 702
                LuaEntry.Player.checkServerId = 9044
                LuaEntry.Player.serverType = 8
                SlgCanyonUtil = { IsInCanyonActivity = function() return true end }

                local mgr = DataCenter.WorldPointManager
                mgr.aoiServerId = 9044
                mgr.allObj = {}
                mgr._masterCacheLifecycleHookedV86 = nil
                mgr._origAddPointInfoV8 = function(self, idx, pi)
                    self.allViewPoints[idx] = { pointIndex = idx, mainIndex = pi.mainIndex or idx, pointInfo = pi }
                    self.allObj[idx] = { pointIndex = idx, pointInfo = pi }
                end
                mgr.AddPointInfo = mgr._origAddPointInfoV8
                mgr._origDestroyObjectV8 = function(self, idx)
                    _G._bfDestroyed[idx] = true
                    self.allObj[idx] = nil
                end
                mgr.DestroyObject = mgr._origDestroyObjectV8
                mgr._origRemovePointInfo = function(self, idx, forceRemove, isOutOfView)
                    _G._bfRemoved[idx] = { force = forceRemove, oov = isOutOfView }
                    self.allViewPoints[idx] = nil
                    self.allObj[idx] = nil
                end
                mgr.RemovePointInfo = mgr._origRemovePointInfo
                mgr._origDeleteOutOfView = function(self) _G._bfDeletedOov = _G._bfDeletedOov + 1 end
                mgr.DeleteOutOfView = mgr._origDeleteOutOfView

                _G.ApplyLastZWorldMaster()
                _G._isBf9044 = _G.IsInstancedBattlefieldWorld(9044, mgr)
                _G._sweepStarted = _G.StartBackgroundWorldPreloader(true)

                -- Player teleports HQ from tile 465479 -> 470500 during Canyon Clash
                mgr:AddPointInfo(465479, { pointType = 6, mainIndex = 465479, serverId = 9044, buildInfo = { buildId = 400000, ownerUid = "u_tele", name = "Teleporter" } })
                mgr:AddPointInfo(470500, { pointType = 6, mainIndex = 470500, serverId = 9044, buildInfo = { buildId = 400000, ownerUid = "u_tele", name = "Teleporter" } })

                -- Out-of-view removal passes straight through natively on Canyon Clash
                mgr:RemovePointInfo(470500, false, true)
                mgr:DeleteOutOfView()

                local c9044 = _G._PersistentWorldPointCacheByServer and _G._PersistentWorldPointCacheByServer[9044]
                local cn = 0
                if type(c9044) == "table" then for _ in pairs(c9044) do cn = cn + 1 end end
                _G._cache9044Cnt = cn
                _G._oldObjGone = (mgr.allObj[465479] == nil)
                _G._oldObjDestroyed = (_G._bfDestroyed[465479] == true)
                _G._oovPassedThrough = (_G._bfRemoved[470500] ~= nil and _G._bfRemoved[470500].oov == true)
                """
            )
            self.assertTrue(lua.eval("_G._isBf9044"))
            self.assertFalse(lua.eval("_G._sweepStarted"))
            self.assertEqual(lua.eval("_G._cache9044Cnt"), 0)
            self.assertTrue(lua.eval("_G._oldObjGone"))
            self.assertTrue(lua.eval("_G._oldObjDestroyed"))
            self.assertTrue(lua.eval("_G._oovPassedThrough"))
            self.assertGreaterEqual(lua.eval("_G._bfDeletedOov"), 1)

    def test_hub_map_rip_2x2_overlap_and_live_removed_uids_eviction(self) -> None:
        """Python: _get_world_map_index and _merge_live_map_points evict 2x2-clashing ghosts, removed_uids, and update rss_by_server."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("hub_mod_v2", str(PROJECT_ROOT / "launcher" / "heinzhubweb.py"))
        hub_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hub_mod)

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            idx_old = 500 * 1000 + 500 + 1
            idx_new = 500 * 1000 + 501 + 1
            idx_far = 600 * 1000 + 600 + 1
            raw = {
                str(idx_old): {
                    "pointType": 6, "serverId": 702, "mainIndex": idx_old, "aoiVersion": 10,
                    "buildInfo": {"buildId": 400000, "ownerUid": "u_old_ghost", "name": "OldGhost", "alAbbr": "OLD", "level": 30, "lastHpTime": 100},
                },
                str(idx_new): {
                    "pointType": 6, "serverId": 702, "mainIndex": idx_new, "aoiVersion": 50,
                    "buildInfo": {"buildId": 400000, "ownerUid": "u_live", "name": "LiveBase", "alAbbr": "WARG", "level": 32, "lastHpTime": 200},
                },
                str(idx_far): {
                    "pointType": 6, "serverId": 702, "mainIndex": idx_far, "aoiVersion": 50,
                    "buildInfo": {"buildId": 400000, "ownerUid": "u_far", "name": "FarBase", "alAbbr": "LUVO", "level": 28, "lastHpTime": 200},
                },
            }
            (cache_dir / "world_map_cache_s702.json").write_text(json.dumps(raw), encoding="utf-8")

            with hub_mod._MAP_INDEX_LOCK:
                hub_mod._WORLD_MAP_INDEX_CACHE.clear()
            idx_obj = hub_mod._get_world_map_index(tmp, dedup_by_uid=True)
            uids_after_parse = {h["uid"] for h in idx_obj["dedup_hqs"]}
            self.assertIn("u_live", uids_after_parse)
            self.assertIn("u_far", uids_after_parse)
            self.assertNotIn("u_old_ghost", uids_after_parse, "Strictly older 2x2-overlapping ghost HQ must be evicted during parse")

            # Now simulate live delta: new HQ lands at (601, 600) clashing u_far, new RSS arrives, and u_live is removed
            removed_out: list[str] = []
            rss_idx = 400 * 1000 + 400 + 1
            hub_mod.HubBackend._merge_live_map_points(
                tmp,
                raw_pts=[
                    {"pt": 6, "idx": 600 * 1000 + 601 + 1, "x": 601, "y": 600, "srv": 702, "uid": "u_invader", "name": "Invader", "tag": "KING", "lv": 35},
                    {"pt": 7, "idx": rss_idx, "x": 400, "y": 400, "srv": 702, "rid": 408, "occ": False},
                ],
                now_ts=1795906000.0,
                removed_items=[{"srv": 702, "x": 501, "y": 500, "pt": 6, "uid": "u_live", "reason": "aoi_reconcile"}],
                out_removed_uids=removed_out,
            )
            uids_after_merge = {h["uid"] for h in idx_obj["dedup_hqs"]}
            self.assertIn("u_invader", uids_after_merge)
            self.assertNotIn("u_far", uids_after_merge, "2x2 overlapping HQ must be evicted on live merge")
            self.assertNotIn("u_live", uids_after_merge, "Removed HQ from _MasterLiveRemovedRing must be evicted on live merge")
            self.assertIn("u_far", removed_out)
            self.assertIn("u_live", removed_out)
            self.assertTrue(
                any(r.get("uid") == f"rss:702:{rss_idx}" for r in idx_obj["rss_by_server"].get(702, [])),
                "Live RSS must also be indexed into rss_by_server",
            )
            with hub_mod._MAP_INDEX_LOCK:
                hub_mod._WORLD_MAP_INDEX_CACHE.clear()

    def test_jump_to_target_vector2_cross_server_and_no_foreign_bleed(self) -> None:
        """lupa: jump to target.py resolves Vector2.New/CS.UnityEngine.Vector2, passes 5th serverId arg, and never bleeds foreign points."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("jump_target_mod", str(PROJECT_ROOT / "tools" / "jump to target.py"))
        jmod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(jmod)

        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            r"""
            _G._gotoCalls = {}
            _G._viewReqs = {}
            _G._changeToWorldArgs = {}
            Vector3 = { New = function(x, y, z) return { x = x, y = y, z = z, _src = "Vector3.New" } end }
            Vector2 = { New = function(x, y) return { x = x, y = y, _src = "Vector2.New" } end }
            SceneManager = {
                IsInWorld = function() return false end,
                ChangeToWorld = function(a1) _G._changeToWorldArgs[#_G._changeToWorldArgs + 1] = type(a1) end,
                World = { Camera = {}, Lookat = function() end, TileXYToWorld = function(x, y) return { x = x, y = y } end },
            }
            GoToUtil = {
                GotoWorldPos = function(pos, zoom, t, cb, srvId)
                    _G._gotoCalls[#_G._gotoCalls + 1] = { x = pos.x, y = pos.y, src = pos._src, zoom = zoom, srvId = srvId }
                end,
            }
            DataCenter = {
                WorldPointManager = {
                    aoiServerId = 702,
                    GetShowServerId = function(self) return self._showSid or 702 end,
                    DoSendViewRequest = function(self, tx, ty, lod, sid)
                        _G._viewReqs[#_G._viewReqs + 1] = { x = tx, y = ty, lod = lod, sid = sid }
                    end,
                },
            }
            """
        )
        # 1. Cross-server jump to #694 while showServerId stays 702: GotoWorldPos gets 5th arg 694, DoSendViewRequest MUST NOT inject 694 onto 702!
        res_cross = lua.execute(jmod.build_jump_lua(142, 906, 694))
        self.assertIn("JUMP_OK: 142, 906 (Server 694)", str(res_cross))
        self.assertEqual(lua.eval("_G._changeToWorldArgs[1]"), "nil", "ChangeToWorld must use dot-call with nil arg1")
        self.assertEqual(lua.eval("_G._gotoCalls[1].src"), "Vector3.New")
        self.assertEqual(lua.eval("_G._gotoCalls[1].x"), 142)
        self.assertEqual(lua.eval("_G._gotoCalls[1].y"), 906)
        self.assertEqual(lua.eval("_G._gotoCalls[1].srvId"), 694)
        self.assertEqual(lua.eval("#_G._viewReqs"), 0, "Must NOT send raw DoSendViewRequest(694) while showServerId is 702")

        # 2. Same-server jump on #702 using CS.UnityEngine.Vector2 fallback (when Vector3/Vector2 globals are nil): DoSendViewRequest DOES fire with 702
        lua.execute(
            r"""
            Vector3 = nil
            Vector2 = nil
            CS = { UnityEngine = { Vector2 = function(x, y) return { x = x, y = y, _src = "CS.Vector2" } end } }
            _G._gotoCalls = {}
            _G._viewReqs = {}
            """
        )
        res_same = lua.execute(jmod.build_jump_lua(444, 500, 702))
        self.assertIn("JUMP_OK: 444, 500 (Server 702)", str(res_same))
        self.assertEqual(lua.eval("_G._gotoCalls[1].src"), "CS.Vector2")
        self.assertEqual(lua.eval("_G._gotoCalls[1].srvId"), 702)
        self.assertEqual(lua.eval("#_G._viewReqs"), 1)
        self.assertEqual(lua.eval("_G._viewReqs[1].sid"), 702)

    def test_lua_eagle_eye_booting_wait_biir_ceiling_adjuster_maxlod_and_hq_proxies(self) -> None:
        """lupa: top BOOTING_WAIT guard, biir LOD_VISIBLE_MAX 7->20, lowercase 'icon' adjuster 3..12, maxLodDict 4->12, and far-HQ proxies."""
        # 1. Top BOOTING_WAIT guard on empty / '0' / nil LuaEntry.Player.uid
        for bad_uid_lua in ('""', '"0"', "nil"):
            lua_boot = LuaRuntime(unpack_returned_tuples=True)
            lua_boot.execute(
                f"""
                DataCenter = {{}}
                SceneManager = {{}}
                TimerManager = {{ GetInstance = function() return {{ DelayInvoke = function() end }} end }}
                LuaEntry = {{ Player = {{ uid = {bad_uid_lua} }} }}
                """
            )
            boot_res = lua_boot.execute(self.master_lua.replace("__FORCE_FULL_LOAD_FLAG__", "false"))
            self.assertEqual(boot_res, "BOOTING_WAIT", f"Expected BOOTING_WAIT for uid={bad_uid_lua}")

        # 2-5. Eagle-eye patches inside ApplyLastZWorldMaster
        with tempfile.TemporaryDirectory() as tmp:
            pre_lua = r"""
            _G._testHqIcons = {}
            _G._testRemovedHandles = {}
            _G._testNextHqH = 100
            _G._testOrigCreateMainCalls = 0

            SceneUtils = {
                TileIndexToWorld = function(idx, _)
                    local z = idx - 1
                    local py = math.floor(z / 1000)
                    local px = z - py * 1000
                    return { x = px * 1.0, y = 0.0, z = py * 1.0 }
                end,
                WorldToTileXZ = function(wx, wz, _)
                    return math.floor(wx), math.floor(wz)
                end,
            }
            ForceChangeScene = { World = 1 }
            LuaEntry.Player.allianceId = "ally_1"

            local LOD_VISIBLE_MAX = 7
            local biirMod = {
                Render = function(self, curLod)
                    if curLod > LOD_VISIBLE_MAX then return "CULLED" end
                    return "RENDERED:" .. tostring(LOD_VISIBLE_MAX)
                end,
                _AddToBatch = function(self, curLod)
                    if curLod > LOD_VISIBLE_MAX then return false end
                    return true
                end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.BuildIconInstanceRenderer"] = biirMod

            DataCenter.WorldLodManager = {
                maxLodDict = { [1003] = 4, [2001] = 4, [2002] = 4, [6000] = 4 },
                templateDict = {
                    t_icon = { lodStart = 3, path = "Icon", lodEnd = 4 },
                    t_model = { lodStart = 1, path = "ModelGo", lodEnd = 2 },
                },
            }

            local function makeList(arr)
                local items = {}
                for i, v in ipairs(arr or {}) do items[i] = v end
                return {
                    Clear = function(self) items = {} end,
                    Add = function(self, v) items[#items + 1] = v end,
                    _items = function(self) return items end,
                }
            end
            local showLodsLowerIcon = makeList({ 3, 4 })
            local settingElem = {
                targets = { Length = 1, [0] = { name = "icon" } },
                showLods = showLodsLowerIcon,
            }
            local settingsArr = {
                Length = 1,
                [0] = settingElem,
                GetType = function()
                    return {
                        GetElementType = function()
                            return {
                                GetField = function(_, fname)
                                    return {
                                        GetValue = function(_, obj)
                                            return obj[fname]
                                        end
                                    }
                                end
                            }
                        end
                    }
                end,
            }
            local mockAdjuster = {
                GetType = function()
                    return {
                        GetField = function(_, fname)
                            if fname == "settings" then
                                return { GetValue = function() return settingsArr end }
                            end
                            return nil
                        end
                    }
                end,
                UpdateLod = function(self, lod) self._updatedLod = lod end,
            }
            _G._testMockAdj = mockAdjuster
            _G._testShowLodsLowerIcon = showLodsLowerIcon

            WorldPointObject = {
                SetAutoAdjustLod = function(self) end,
            }

            local wboCls = {
                _class_type = { __cname = "WorldBuildObject" },
                CreateMain = function(self, info)
                    _G._testOrigCreateMainCalls = _G._testOrigCreateMainCalls + 1
                end,
            }
            package.loaded["SlgEngine.DataCenter.WorldPointManager.WorldBuildObject"] = wboCls
            """
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702, pre_lua=pre_lua)
            lua.execute(
                r"""
                local mgr = DataCenter.WorldPointManager
                mgr.isInit = true
                mgr.lodLv = 6
                mgr.GetIconRenderer = function()
                    return {
                        AddIcon = function(self, pos, path, cfg)
                            _G._testNextHqH = _G._testNextHqH + 1
                            local h = _G._testNextHqH
                            _G._testHqIcons[h] = { path = path, pos = pos }
                            return h
                        end,
                        UpdateIcon = function(self, h, pos, path, cfg)
                            _G._testHqIcons[h] = { path = path, pos = pos }
                            return h
                        end,
                        RemoveIcon = function(self, h)
                            _G._testRemovedHandles[h] = true
                            _G._testHqIcons[h] = nil
                        end,
                    }
                end

                _G.ApplyLastZWorldMaster()

                -- Check biir LOD_VISIBLE_MAX upvalue raised to 20
                local biir = require("SlgEngine.DataCenter.WorldPointManager.BuildIconInstanceRenderer")
                _G._biirRenderLod10 = biir:Render(10)
                _G._biirAddLod10 = biir:_AddToBatch(10)

                -- Check expandAdjuster lowercase "icon" match expanded to 3..12
                local wpoInst = { adjuster = _G._testMockAdj }
                WorldPointObject.SetAutoAdjustLod(wpoInst)
                _G._adjExpandedFlag = _G._testMockAdj._masterExpanded
                local expandedLods = _G._testShowLodsLowerIcon:_items()
                _G._adjLodCount = #expandedLods
                _G._adjLodMin = expandedLods[1]
                _G._adjLodMax = expandedLods[#expandedLods]

                -- Check WorldLodManager.maxLodDict & templateDict
                local wlm = DataCenter.WorldLodManager
                _G._maxLod1003 = wlm.maxLodDict[1003]
                _G._maxLod2001 = wlm.maxLodDict[2001]
                _G._maxLod2002 = wlm.maxLodDict[2002]
                _G._maxLod6000 = wlm.maxLodDict[6000]
                _G._tplIconEnd = wlm.templateDict.t_icon.lodEnd
                _G._tplModelEnd = wlm.templateDict.t_model.lodEnd

                -- Check HQ_LOD_ICON far-HQ proxy creation & cleanup
                local wbo = require("SlgEngine.DataCenter.WorldPointManager.WorldBuildObject")
                local farIdx = 300 * 1000 + 300 + 1
                local futureShield = os.time() + 3600
                mgr.allViewPoints[farIdx] = {
                    pointIndex = farIdx,
                    pointType = 6,
                    buildInfo = { buildId = 400000, ownerUid = "enemy_9", allianceId = "enemy_ally", protectEndTime = futureShield },
                }
                local hqObj = { pointIndex = farIdx, pointType = 6 }
                setmetatable(hqObj, { __index = wbo })
                hqObj:CreateMain(mgr.allViewPoints[farIdx])
                _G._farIsProxy = hqObj._isProxyMode
                _G._farIconPath = hqObj._proxyIconPath
                _G._farIconHandle = hqObj._proxyIconHandle
                _G._farShieldHandle = hqObj._proxyShieldHandle
                _G._farShieldPath = hqObj._proxyShieldHandle and _G._testHqIcons[hqObj._proxyShieldHandle] and _G._testHqIcons[hqObj._proxyShieldHandle].path or nil
                _G._farOrigCalls = _G._testOrigCreateMainCalls

                -- Cleanup via _ClearProxyVisual
                hqObj:_ClearProxyVisual()
                _G._clearedIconHandle = hqObj._proxyIconHandle
                _G._clearedShieldHandle = hqObj._proxyShieldHandle
                _G._removedIconRecorded = (_G._testRemovedHandles[_G._farIconHandle] == true)
                _G._removedShieldRecorded = (_G._testRemovedHandles[_G._farShieldHandle] == true)
                """
            )
            self.assertEqual(lua.eval("_G._biirRenderLod10"), "RENDERED:20")
            self.assertTrue(lua.eval("_G._biirAddLod10"))
            self.assertTrue(lua.eval("_G._adjExpandedFlag"))
            self.assertEqual(lua.eval("_G._adjLodCount"), 10)
            self.assertEqual(lua.eval("_G._adjLodMin"), 3)
            self.assertEqual(lua.eval("_G._adjLodMax"), 12)
            self.assertEqual(lua.eval("_G._maxLod1003"), 12)
            self.assertEqual(lua.eval("_G._maxLod2001"), 12)
            self.assertEqual(lua.eval("_G._maxLod2002"), 12)
            self.assertEqual(lua.eval("_G._maxLod6000"), 12)
            self.assertEqual(lua.eval("_G._tplIconEnd"), 12)
            self.assertEqual(lua.eval("_G._tplModelEnd"), 2)
            self.assertTrue(lua.eval("_G._farIsProxy"))
            self.assertEqual(lua.eval("_G._farIconPath"), "Assets/Main/Sprites/LodIcon/G_chengshisuolue_05.png")
            self.assertEqual(lua.eval("_G._farShieldPath"), "Assets/Main/Sprites/LodIcon/map_huzhao.png")
            self.assertEqual(lua.eval("_G._farOrigCalls"), 0)
            self.assertIsNone(lua.eval("_G._clearedIconHandle"))
            self.assertIsNone(lua.eval("_G._clearedShieldHandle"))
            self.assertTrue(lua.eval("_G._removedIconRecorded"))
            self.assertTrue(lua.eval("_G._removedShieldRecorded"))



class TestR3MegamindPreloadContracts(unittest.TestCase):
    """R3 Read-Only Pre-Loading Specification & Live Manifest Verification Against megamind/."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_dir = PROJECT_ROOT / "megamind" / "raw"
        cls.dc_managers = json.loads((cls.raw_dir / "datacenter managers.json").read_text(encoding="utf-8"))
        cls.callgraph_data = json.loads((cls.raw_dir / "datacenter callgraph and protocols.json").read_text(encoding="utf-8"))
        cls.enums_data = json.loads((cls.raw_dir / "enums complete.json").read_text(encoding="utf-8"))
        cls.xml_manifest = json.loads((cls.raw_dir / "xml tables manifest.json").read_text(encoding="utf-8"))
        cls.csharp_data = json.loads((cls.raw_dir / "csharp and http endpoints.json").read_text(encoding="utf-8"))
        cls.master_lua = _extract_master_lua_code()

    def test_megamind_offline_corpus_integrity_and_r3_specs(self) -> None:
        """Offline megamind/ corpus must validate TableName, XML manifest, exclusions, and read-only TemplateManagers."""
        table_names = self.enums_data.get("enums", {}).get("TableName", {})
        self.assertGreaterEqual(len(table_names), 250, "Expected >= 250 TableName entries in enums complete.json")
        xml_tables = self.xml_manifest.get("xml_tables", {})
        self.assertGreaterEqual(len(xml_tables), 350, "Expected >= 350 XML tables in xml tables manifest.json")

        callgraphs = self.callgraph_data.get("callgraphs", {})
        dc_dict = self.dc_managers.get("datacenter", {})

        # Verify HotUpdatePrefetchManager is known and NOT a read-only TemplateManager
        self.assertIn("HotUpdatePrefetchManager", dc_dict)
        self.assertIn("DataCenter.HotUpdatePrefetchManager", callgraphs)

        # Verify GuideManager has InGuide method
        self.assertIn("GuideManager", dc_dict)
        guide_methods = {m.get("name") for m in dc_dict["GuideManager"].get("methods", [])}
        self.assertIn("InGuide", guide_methods)

        # Verify core TemplateManagers in R3 spec have msgs == [] and events == [] across ALL methods
        core_tms = [
            "ScienceTemplateManager",
            "HeroTemplateManager",
            "HeroLevelUpTemplateManager",
            "HeroEquipTemplateManager",
            "CarChipTemplateManager",
            "ItemTemplateManager",
            "VIPTemplateManager",
            "DetectEventTemplateManager",
            "DecorationTemplateManager",
            "NationTemplateManager",
            "GovernmentTemplateManager",
            "MailGroupTemplateManager",
            "MailShowTemplateManager",
        ]
        for tm in core_tms:
            self.assertIn(tm, dc_dict, f"{tm} missing from datacenter managers.json")
            fq = f"DataCenter.{tm}"
            self.assertIn(fq, callgraphs, f"{fq} missing from datacenter callgraph and protocols.json")
            for mname, minfo in callgraphs[fq].get("methods", {}).items():
                self.assertEqual(minfo.get("msgs", []), [], f"{fq}.{mname} has network msgs: {minfo.get('msgs')}")
                self.assertEqual(minfo.get("events", []), [], f"{fq}.{mname} has events: {minfo.get('events')}")

    def test_master_lua_preload_manifest_strictly_read_only_against_megamind(self) -> None:
        """Every preloaded TableName.* and DataCenter.*TemplateManager in MASTER_LUA_CODE must pass megamind/ proofs."""
        warm_fn, r3_block = _extract_r3_warmup_code(self.master_lua)
        self.assertTrue(warm_fn, "function _G.WarmReadOnlyEngineCaches(...) not found in MASTER_LUA_CODE")
        self.assertTrue(r3_block, "Could not extract R3 warmup block from MASTER_LUA_CODE")

        # Strip Lua comments before scanning tables, managers, exclusions, and GuideManager
        warm_clean = _strip_lua_comments(warm_fn)
        r3_clean = _strip_lua_comments(r3_block)

        # 1. Verify TableName.* (and local aliases + {"EnumKey", "xml_name"} pairs) against enums complete.json & xml tables manifest.json
        table_enum = self.enums_data.get("enums", {}).get("TableName", {})
        xml_tables = self.xml_manifest.get("xml_tables", {})
        all_xml_table_keys: set[str] = set()
        for tmeta in xml_tables.values():
            for tk in tmeta.get("table_keys", []):
                all_xml_table_keys.add(tk)

        tn_aliases = ["TableName"] + re.findall(
            r"\blocal\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*TableName\b",
            warm_clean,
        )
        preloaded_enum_keys: set[str] = set()
        for alias in tn_aliases:
            preloaded_enum_keys.update(re.findall(rf"\b{re.escape(alias)}\.([A-Za-z0-9_]+)\b", warm_clean))

        # Also extract string-keyed coreEnumKeys & mainEnumKeys arrays (nil-hole-safe iteration)
        core_enum_keys = _extract_lua_string_array(warm_clean, "coreEnumKeys")
        main_enum_keys = _extract_lua_string_array(warm_clean, "mainEnumKeys")
        self.assertGreaterEqual(len(core_enum_keys), 15, f"Expected >= 15 entries in coreEnumKeys, got {len(core_enum_keys)}")
        self.assertGreaterEqual(len(main_enum_keys), 8, f"Expected >= 8 entries in mainEnumKeys, got {len(main_enum_keys)}")
        preloaded_enum_keys.update(core_enum_keys)
        preloaded_enum_keys.update(main_enum_keys)

        # Also extract {"EnumKey", "xml_table_name"} fallback pairs used in WarmReadOnlyEngineCaches
        preloaded_pairs = re.findall(
            r'\{\s*["\']([A-Za-z0-9_]+)["\']\s*,\s*["\']([a-z0-9_]+)["\']\s*\}',
            warm_clean,
        )
        # Also extract direct string table names passed to _warmXmlTable(lc, "table_name", ...)
        direct_xml_strs = re.findall(
            r'_warmXmlTable\s*\([^,]+,\s*["\']([a-z0-9_]+)["\']',
            warm_clean,
        )

        total_tables = len(preloaded_enum_keys) + len(preloaded_pairs) + len(direct_xml_strs)
        self.assertGreaterEqual(total_tables, 30, "Expected >= 30 XML table entries across coreEnumKeys/mainEnumKeys/pairs")

        heavy_excluded = {"Barrel_Monster", "LW_Monster_Born", "PVELevelOld", "PVETriggerOld", "QuestXml"}
        heavy_excluded_xml = {table_enum[k] for k in heavy_excluded if k in table_enum} | {
            "barrel_monster",
            "lw_monster_born",
            "pve_level_old",
            "pve_trigger_old",
            "quest_xml",
        }

        for tbl_key in sorted(preloaded_enum_keys):
            self.assertNotIn(tbl_key, heavy_excluded, f"Heavy excluded table TableName.{tbl_key} must NOT be preloaded")
            self.assertTrue(
                (tbl_key in table_enum) or (f"TableName.{tbl_key}" in all_xml_table_keys),
                f"TableName.{tbl_key} does not exist in megamind/raw/enums complete.json or xml tables manifest.json",
            )
            if tbl_key in table_enum:
                mapped_name = table_enum[tbl_key]
                self.assertTrue(
                    (mapped_name in xml_tables) or (f"TableName.{tbl_key}" in all_xml_table_keys),
                    f"TableName.{tbl_key} ({mapped_name}) not found in megamind/raw/xml tables manifest.json",
                )

        for enum_key, fallback_xml in preloaded_pairs:
            self.assertNotIn(enum_key, heavy_excluded, f"Heavy excluded table {enum_key} must NOT be preloaded")
            self.assertNotIn(fallback_xml, heavy_excluded_xml, f"Heavy excluded XML {fallback_xml} must NOT be preloaded")
            self.assertTrue(
                (enum_key in table_enum) or (f"TableName.{enum_key}" in all_xml_table_keys),
                f"Table pair key TableName.{enum_key} not found in enums complete.json or xml tables manifest.json",
            )
            self.assertIn(
                fallback_xml,
                xml_tables,
                f"Fallback XML table '{fallback_xml}' for {enum_key} not found in xml tables manifest.json",
            )

        for xml_name in direct_xml_strs:
            self.assertNotIn(xml_name, heavy_excluded_xml, f"Heavy excluded XML {xml_name} must NOT be preloaded")
            self.assertIn(xml_name, xml_tables, f"Direct XML table '{xml_name}' not found in xml tables manifest.json")

        # 2. Verify DataCenter.*TemplateManager entries against datacenter managers.json & callgraph
        dc_dict = self.dc_managers.get("datacenter", {})
        callgraphs = self.callgraph_data.get("callgraphs", {})

        preloaded_tms = set(re.findall(r"\b([A-Za-z0-9_]+TemplateManager)\b", warm_clean))
        self.assertGreaterEqual(len(preloaded_tms), 1, "Expected >= 1 DataCenter.*TemplateManager in WarmReadOnlyEngineCaches")

        for tm_name in sorted(preloaded_tms):
            self.assertIn(tm_name, dc_dict, f"{tm_name} not found in megamind/raw/datacenter managers.json")
            fq = f"DataCenter.{tm_name}"
            self.assertIn(fq, callgraphs, f"{fq} not found in megamind/raw/datacenter callgraph and protocols.json")
            for mname, minfo in callgraphs[fq].get("methods", {}).items():
                self.assertEqual(
                    minfo.get("msgs", []),
                    [],
                    f"Preloaded {fq}.{mname} is NOT read-only (msgs={minfo.get('msgs')})",
                )
                self.assertEqual(
                    minfo.get("events", []),
                    [],
                    f"Preloaded {fq}.{mname} broadcasts events (events={minfo.get('events')})",
                )

        # 3. Strict exclusion list checks inside comment-stripped R3 warmup code
        for forbidden in (
            "HotUpdatePrefetchManager",
            "GuideNeedLoadManager",
            "OpenWindow",
            "DoSendViewRequest",
            "Global.Cache.Init",
            "StringLookupTable.Init",
            "rm.CacheTime",
            "rm.MaxInstancePerFrame",
            "SetMaxUnusedPoolCount",
        ):
            self.assertNotIn(forbidden, r3_clean, f"Forbidden non-read-only or excluded call '{forbidden}' found in R3 preload code!")

        self.assertNotRegex(
            r3_clean,
            re.compile(r"\.(?:CacheTime|MaxInstancePerFrame)\s*="),
            "R3 preload code must not mutate ResourceManager.CacheTime or MaxInstancePerFrame",
        )
        self.assertNotRegex(
            r3_clean,
            re.compile(r"PreloadType\.Cache\s+or\s+0\b|\bpType\s*=\s*0\b"),
            "R3 preload code must not fall back to raw integer 0 for ResourceManager.PreloadType",
        )
        self.assertRegex(
            r3_clean,
            re.compile(r"if\s+pType\s*~=\s*nil\s+then.*?PreloadAsset", re.S),
            "R3 PreloadAsset call must be gated on resolved CS.ResourceManager.PreloadType.Cache ~= nil",
        )

        # 4. Cross-check Tier 3 C# classes/methods against megamind/raw/csharp and http endpoints.json
        ac_types = self.csharp_data.get("csharp_reflected_types", {}).get("Assembly-CSharp", {})
        for cls_name, expected_methods in (
            ("ShaderManager", ("IsInitDone", "IsWarmUpDone", "GetCurWarmUpQueueCount", "StartWarmupByFrame")),
            ("ResourceManager", ("IsAssetDownloaded", "HasAsset", "PreloadAsset")),
            ("ParticleTemplateManager", ("IsWarmed", "Warm")),
        ):
            self.assertIn(cls_name, ac_types, f"{cls_name} missing from csharp and http endpoints.json")
            method_names = {m.split("(", 1)[0] for m in ac_types[cls_name].get("methods", [])}
            for mname in expected_methods:
                self.assertIn(mname, method_names, f"{cls_name}.{mname} not verified in megamind Assembly-CSharp")
        preload_enum_fields = {f.split(":", 1)[0] for f in ac_types.get("ResourceManager+PreloadType", {}).get("fields", [])}
        self.assertIn("Cache", preload_enum_fields, "ResourceManager+PreloadType.Cache missing from megamind")

        # GuideManager may ONLY appear in the negative InGuide() readiness check, never as an init/warm target
        guide_lines = [ln.strip() for ln in r3_clean.splitlines() if "GuideManager" in ln]
        for gln in guide_lines:
            self.assertIn("InGuide", gln, f"GuideManager referenced outside InGuide() readiness check: {gln}")

    def test_master_lua_preload_readiness_gate_and_warmup_state(self) -> None:
        """_G.WarmReadOnlyEngineCaches must enforce all 7+ readiness conditions and expose _G._WarmupState."""
        warm_fn, r3_block = _extract_r3_warmup_code(self.master_lua)
        self.assertTrue(warm_fn, "function _G.WarmReadOnlyEngineCaches(...) not found")
        r3_clean = _strip_lua_comments(r3_block)

        for cond in (
            "m_isStartGame",
            "isInitDB",
            "Player",
            "uid",
            "CurrSceneID",
            "__cProjectStateReady",
            "InGuide",
            "_needReleaseCache",
        ):
            self.assertIn(cond, r3_clean, f"Readiness gate missing required check: {cond}")

        self.assertIn("_WarmupState", r3_clean)
        for field in (
            "started",
            "done",
            "role",
            "uid",
            "tablesWarmed",
            "managersWarmed",
            "shadersStarted",
            "assetsWarmed",
            "skippedReason",
            "errors",
        ):
            self.assertIn(field, r3_clean, f"_G._WarmupState missing telemetry field: {field}")

    def test_lua_warm_read_only_engine_caches_behavior(self) -> None:
        """lupa: WarmReadOnlyEngineCaches enforces readiness gates, idempotency, nil-safe enum keys, & isolated pcalls."""
        with tempfile.TemporaryDirectory() as tmp:
            lua, _ = _boot_master_lua_in_lupa(self.master_lua, cache_dir=tmp, active_sid=702)

            # 1. Verify every readiness gate rejects with the exact skippedReason
            readiness_cases = [
                ("LuaEntry.m_isStartGame = false", "LuaEntry.m_isStartGame = true", "not_started_or_db_uninit"),
                ("LuaEntry.isInitDB = false", "LuaEntry.isInitDB = true", "not_started_or_db_uninit"),
                ("local _p = LuaEntry.Player; _G._savedP = _p; LuaEntry.Player = nil", "LuaEntry.Player = _G._savedP", "no_player"),
                ("LuaEntry.Player.uid = '0'", "LuaEntry.Player.uid = 'uid_ready_1'", "invalid_uid"),
                ("SceneManager.CurrSceneID = 99", "SceneManager.CurrSceneID = 1", "unsupported_scene"),
                ("UIManager.GetInstance = function() return { __cProjectStateReady = false } end",
                 "UIManager.GetInstance = function() return { __cProjectStateReady = true } end", "ui_not_ready"),
                ("DataCenter.GuideManager = { InGuide = function() return true end }",
                 "DataCenter.GuideManager = { InGuide = function() return false end }", "in_guide"),
                ("DataCenter.MemoryPolicyManager = { _needReleaseCache = true }",
                 "DataCenter.MemoryPolicyManager = { _needReleaseCache = false }", "low_memory_policy"),
            ]
            for setup_bad, restore_ok, expected_reason in readiness_cases:
                lua.execute(setup_bad)
                res = lua.eval("_G.WarmReadOnlyEngineCaches({ role = 'main' })")
                self.assertEqual(res, f"SKIPPED:{expected_reason}", f"Readiness gate failed for {expected_reason}")
                self.assertEqual(lua.eval("_G._WarmupState.skippedReason"), expected_reason)
                lua.execute(restore_ok)

            # 2. Verify nil-safe enum key iteration + isolated pcalls + PreloadType.Cache guard + idempotency
            lua.execute(
                r"""
                _G._testTimerQueue = {}
                _G._warmedTables = {}
                _G._preloadedAssets = {}
                _G._tmInits = 0

                -- Deliberately insert nil holes in the middle of coreEnumKeys and mainEnumKeys
                TableName = {
                    GoodsTab = "goods",
                    Resource = nil,
                    DailyQuest = "daily_quest",
                    CollectResource = "collect_resource",
                    Monster = "monster",
                    WorldCity = nil,
                    SidebarType = "sidebar_type",
                }
                LocalController = {
                    instance = function()
                        return {
                            HasTableInMem = function() return false end,
                            isTableLoaded = function() return false end,
                            getTable = function(_, name)
                                _G._warmedTables[name] = (_G._warmedTables[name] or 0) + 1
                                return { ok = true }
                            end,
                        }
                    end,
                }
                DataCenter.HeroTemplateManager = {
                    templateIds = {},
                    InitAllTemplate = function(self)
                        self.templateIds = { 101 }
                        _G._tmInits = _G._tmInits + 1
                    end,
                }
                -- Throw inside ShaderManager.IsInitDone to verify isolated pcall doesn't break later tasks
                CS.GameEntry.Shader = {
                    IsInitDone = function() error("simulated_shader_fault") end,
                }
                -- Throw on 1 icon out of 5 while 4 succeed
                CS.ResourceManager.PreloadType = { Cache = "CACHE_ENUM_TOKEN" }
                CS.GameEntry.Resource = {
                    IsAssetDownloaded = function(_, path)
                        if tostring(path):find("mine_lod_wood") then
                            error("simulated_icon_fault")
                        end
                        return true
                    end,
                    HasAsset = function() return true end,
                    PreloadAsset = function(_, path, pType)
                        _G._preloadedAssets[#_G._preloadedAssets + 1] = { path = path, pType = pType }
                    end,
                }
                """
            )

            # First call schedules warmup; immediate second call returns IN_PROGRESS (idempotent)
            sched_res = lua.eval("_G.WarmReadOnlyEngineCaches({ role = 'main' })")
            self.assertTrue(str(sched_res).startswith("WARMUP_SCHEDULED:"), f"Unexpected schedule result: {sched_res}")
            self.assertEqual(lua.eval("_G.WarmReadOnlyEngineCaches({ role = 'main' })"), "IN_PROGRESS")

            # Drain all scheduled TimerManager slices
            lua.execute(
                r"""
                local guard = 0
                while #_G._testTimerQueue > 0 and guard < 200 do
                    guard = guard + 1
                    local item = table.remove(_G._testTimerQueue, 1)
                    item.fn()
                end
                """
            )

            self.assertTrue(lua.eval("_G._WarmupState.done"), "Warmup must complete despite isolated faults")
            # Tables AFTER nil holes in TableName must have been warmed
            self.assertEqual(lua.eval("_G._warmedTables['goods']"), 1)
            self.assertEqual(lua.eval("_G._warmedTables['daily_quest']"), 1)
            self.assertEqual(lua.eval("_G._warmedTables['collect_resource']"), 1)
            self.assertEqual(lua.eval("_G._warmedTables['monster']"), 1)
            self.assertEqual(lua.eval("_G._warmedTables['sidebar_type']"), 1)
            # TemplateManager warmed cleanly despite ShaderManager fault
            self.assertEqual(lua.eval("_G._tmInits"), 1)
            self.assertEqual(lua.eval("_G._WarmupState.managersWarmed"), 1)
            # 4 of 5 icons warmed, 1 isolated icon fault + 1 shader fault recorded in errors
            self.assertEqual(lua.eval("_G._WarmupState.assetsWarmed"), 4)
            self.assertEqual(lua.eval("#_G._preloadedAssets"), 4)
            self.assertEqual(lua.eval("_G._preloadedAssets[1].pType"), "CACHE_ENUM_TOKEN")
            err_joined = lua.eval("table.concat(_G._WarmupState.errors, ' | ')")
            self.assertIn("simulated_shader_fault", err_joined)
            self.assertIn("simulated_icon_fault", err_joined)

            # Subsequent call returns ALREADY_DONE without re-running tasks
            self.assertEqual(lua.eval("_G.WarmReadOnlyEngineCaches({ role = 'main' })"), "ALREADY_DONE")
            self.assertEqual(lua.eval("_G._tmInits"), 1)

            # Verify PreloadAsset is NOT called when CS.ResourceManager.PreloadType.Cache is nil (no raw 0 fallback)
            lua.execute(
                r"""
                _G._testTimerQueue = {}
                _G._preloadedAssets = {}
                CS.ResourceManager.PreloadType = {}
                _G.WarmReadOnlyEngineCaches({ role = 'main', force = true })
                local guard = 0
                while #_G._testTimerQueue > 0 and guard < 200 do
                    guard = guard + 1
                    local item = table.remove(_G._testTimerQueue, 1)
                    item.fn()
                end
                """
            )
            self.assertEqual(
                lua.eval("#_G._preloadedAssets"),
                0,
                "PreloadAsset must NOT be called when CS.ResourceManager.PreloadType.Cache is nil",
            )


class TestR4GuardrailContracts(unittest.TestCase):
    """R4 Guardrail Verification: zero prohibited terms in modified/added project files."""

    def test_r4_no_prohibited_terms_in_modified_and_added_files(self) -> None:
        """Scan all modified/added .py, .html, .bat, .spec files for R4 prohibited terms."""
        # Dynamically construct patterns so literal terms never appear in this file
        term1_re = re.compile(r"\bcom" + r"mander\b", re.I)
        term2_re = re.compile(r"cour" + r"age\s+bad" + r"ges?", re.I)

        candidates: set[Path] = {
            PROJECT_ROOT / "launcher" / "web" / "index.html",
            PROJECT_ROOT / "launcher" / "heinzhubweb.py",
            PROJECT_ROOT / "tools" / "multi client bot.py",
            PROJECT_ROOT / "tools" / "bot actions.py",
            PROJECT_ROOT / "tools" / "client discovery.py",
            PROJECT_ROOT / "tools" / "flush game memory.py",
            PROJECT_ROOT / "daemon" / "lastz auto engine daemon.py",
            PROJECT_ROOT / "daemon" / "apply widescreen smooth map.py",
            PROJECT_ROOT / "tests" / "testPerformanceOptimisations.py",
            PROJECT_ROOT / "tests" / "testR2R3PreloadContracts.py",
            PROJECT_ROOT / "tests" / "run all tests.py",
        }
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if len(line) >= 4:
                        rel = line[3:].strip().strip('"')
                        if " -> " in rel:
                            rel = rel.split(" -> ", 1)[1].strip('"')
                        p = PROJECT_ROOT / rel
                        if p.is_file() and p.suffix.lower() in {".py", ".html", ".bat", ".spec"}:
                            candidates.add(p)
        except Exception:
            pass

        violations: list[str] = []
        for path in sorted(candidates):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), start=1):
                if term1_re.search(line) or term2_re.search(line):
                    violations.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}")

        self.assertEqual(violations, [], f"R4 prohibited term matches found at: {violations}")

    def test_r4_no_personal_paths_or_em_en_dashes_in_m1_files(self) -> None:
        """All 5 M1 files must contain zero personal user paths, zero em/en dashes, and zero HTML dash entities."""
        em_dash = "\u2014"
        en_dash = "\u2013"
        mdash_ent = "&" + "mdash;"
        ndash_ent = "&" + "ndash;"
        # Dynamically construct pattern so no literal personal path appears in test source
        user_path_re = re.compile(r"[A-Za-z]:[/\\]Users[/\\][^/\\]+")
        m1_files = [
            PROJECT_ROOT / "daemon" / "apply widescreen smooth map.py",
            PROJECT_ROOT / "daemon" / "lastz auto engine daemon.py",
            PROJECT_ROOT / "tools" / "client discovery.py",
            PROJECT_ROOT / "tests" / "testR2R3PreloadContracts.py",
            PROJECT_ROOT / "tests" / "testPerformanceOptimisations.py",
        ]
        issues: list[str] = []
        for path in m1_files:
            text = path.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), start=1):
                if em_dash in line or en_dash in line or mdash_ent in line or ndash_ent in line:
                    issues.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}:dash")
                if user_path_re.search(line):
                    issues.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}:user_path")
        self.assertEqual(issues, [], f"R4 hygiene violations in M1 files: {issues}")


if __name__ == "__main__":
    unittest.main()
