import importlib.util
import json
import os
import sys
import time
import traceback
import psutil
from datetime import datetime

if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

_ENV_DATA_DIR = os.environ.get("HEINZ_DATA_DIR", "").strip()
LOG_FILE = (
    os.path.join(_ENV_DATA_DIR, "logs", "lastz_auto_engine.log")
    if _ENV_DATA_DIR
    else os.path.join(os.path.dirname(os.path.abspath(__file__)), "lastz_auto_engine.log")
)


_LOG_DIR_READY = False
_CLIENT_DISCOVERY_MOD = None
_LIVE_TRANSLATOR_MOD = None
_SYNC_FARM_CLIENTS_MOD = None
_TRANSLATOR_PROBE_INTERVAL_SEC = 30.0
_PATCH_BACKOFF_SCHEDULE = (2.0, 4.0, 8.0, 15.0)
_DEFAULT_PATCH_RETRY_COUNTS: dict[int, int] = {}
_SESSION_HEALTH_PROBE_INTERVAL_SEC = 12.0
_SESSION_HEALTH_LUA = r"""
local p = LuaEntry and LuaEntry.Player
local uid = p and (p.uid or (p.GetUid and p:GetUid())) or ""
local uidStr = tostring(uid or "")
local loggedIn = (p ~= nil and uidStr ~= "" and uidStr ~= "nil")
local sid = 0
if loggedIn then
    sid = tonumber((p.GetCurServerId and p:GetCurServerId()) or p.serverId or 0) or 0
end
local sc = tonumber(SceneManager and SceneManager.CurrSceneID or 0) or 0
local mp = (_G._MasterAppliedForThisWorldSession == true)
local fe = (_G._FarmEcoMode == true)
return string.format(
    '{"loggedIn":%s,"uid":"%s","serverId":%d,"sceneId":%d,"masterPatched":%s,"farmEco":%s}',
    tostring(loggedIn),
    uidStr:gsub('\\', '\\\\'):gsub('"', '\\"'),
    sid, sc, tostring(mp), tostring(fe)
)
"""
_DEFAULT_TRANSLATOR_CFG: dict = {
    "enabled": True,
    "target_lang": "auto",
    "auto_translate_chat": True,
}
_TRANSLATOR_CFG_CACHE: dict = {}


def _load_sync_farm_clients():
    """Load tools/sync farm clients.py cleanly for periodic Farm launcher auto-heal guard (non-fatal)."""
    global _SYNC_FARM_CLIENTS_MOD
    if _SYNC_FARM_CLIENTS_MOD is not None:
        return _SYNC_FARM_CLIENTS_MOD
    try:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sfc_path = os.path.join(repo_root, "tools", "sync farm clients.py")
        if not os.path.isfile(sfc_path):
            return None
        spec = importlib.util.spec_from_file_location("daemon_sync_farm_clients", sfc_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _SYNC_FARM_CLIENTS_MOD = mod
        return mod
    except Exception as exc:
        log(f"[!] Farm launcher auto-heal module unavailable (non-fatal): {exc}")
        return None


def run_farm_launcher_guard(sfc_mod=None):
    """Run Farm launcher auto-heal guard quietly; log only when files are restored, backed up, or warned."""
    mod = sfc_mod if sfc_mod is not None else _load_sync_farm_clients()
    if mod is None or not hasattr(mod, "heal_all_farm_launchers"):
        return None
    try:
        rep = mod.heal_all_farm_launchers(dry_run=False, force=False)
        if not isinstance(rep, dict):
            return None
        if rep.get("healed_count", 0) > 0 or rep.get("failed_count", 0) > 0:
            details = "; ".join(
                str(r.get("message") or "")
                for r in (rep.get("results") or [])
                if r.get("healed") or not r.get("ok")
            )
            log(f"[+] Farm Launcher Auto-Heal Guard: {rep.get('summary')} ({details})")
        elif rep.get("backed_up_count", 0) > 0:
            log(f"[+] Farm Launcher Auto-Heal Guard: {rep.get('summary')}")
        return rep
    except Exception as exc:
        log(f"[!] Farm Launcher Auto-Heal Guard skipped (non-fatal): {exc}")
        return None


def log(msg):
    global _LOG_DIR_READY
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted = f"[{timestamp}] {msg}"
    print(formatted, flush=True)
    try:
        if not _LOG_DIR_READY:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            _LOG_DIR_READY = True
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(formatted + "\n")
    except Exception:
        pass


def _load_master_engine_module():
    master_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apply widescreen smooth map.py")
    spec = importlib.util.spec_from_file_location("lastz_master_engine", master_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load master engine script at {master_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MASTER_MOD = _load_master_engine_module()
MASTER_LUA_CODE = _MASTER_MOD.MASTER_LUA_CODE
FRIDA_JS = _MASTER_MOD.FRIDA_JS
PRELOAD_TRIGGER_LUA = getattr(
    _MASTER_MOD,
    "PRELOAD_TRIGGER_LUA",
    r"""
if _G.WarmReadOnlyEngineCaches then
    return _G.WarmReadOnlyEngineCaches({ role = "__ROLE__" })
end
if _G._FarmEcoMode then
    return "SKIPPED:farm_eco_mode"
end
return "PRELOAD_HOOK_NOT_INSTALLED"
""",
)


def _load_client_discovery():
    global _CLIENT_DISCOVERY_MOD
    if _CLIENT_DISCOVERY_MOD is not None:
        return _CLIENT_DISCOVERY_MOD
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cd_path = os.path.join(repo_root, "tools", "client discovery.py")
    spec = importlib.util.spec_from_file_location("client_discovery", cd_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load client discovery script at {cd_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _CLIENT_DISCOVERY_MOD = mod
    return mod


_ACCOUNT_VAULT_MOD = None


def _load_account_vault():
    global _ACCOUNT_VAULT_MOD
    if _ACCOUNT_VAULT_MOD is not None:
        return _ACCOUNT_VAULT_MOD
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    vp = os.path.join(repo_root, "tools", "account launcher vault.py")
    if not os.path.isfile(vp):
        return None
    try:
        spec = importlib.util.spec_from_file_location("account_launcher_vault", vp)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ACCOUNT_VAULT_MOD = mod
        return mod
    except Exception:
        return None


def _maybe_schedule_auto_pin_for_pid(pid: int, pinfo: dict, started_pids: set[int]) -> None:
    """Trigger local DPAPI auto-PIN once per newly discovered game PID if enabled in vault."""
    if pid in started_pids:
        return
    started_pids.add(pid)
    vm = _load_account_vault()
    if vm is None or not hasattr(vm, "load_vault") or not hasattr(vm, "get_account_security_pin_for_launch"):
        return
    try:
        vault = vm.load_vault()
        accounts = list(vault.get("accounts") or [])
        if not accounts:
            return
        exe_norm = os.path.normcase(os.path.abspath(str(pinfo.get("exe_path") or ""))) if pinfo.get("exe_path") else ""
        prof_norm = str(pinfo.get("profile") or "").strip().lower()
        role_norm = str(pinfo.get("role") or "main").strip().lower()
        matched = None
        for acc in accounts:
            if not isinstance(acc, dict) or not acc.get("auto_enter_pin"):
                continue
            acc_prof = str(acc.get("unity_profile") or acc.get("id") or "").strip().lower()
            acc_exe = ""
            if acc.get("exe_path"):
                acc_exe = os.path.normcase(os.path.abspath(str(acc.get("exe_path"))))
            if (exe_norm and acc_exe and exe_norm == acc_exe) or (prof_norm and acc_prof and prof_norm == acc_prof):
                matched = acc
                break
        if matched is None and role_norm == "main":
            for acc in accounts:
                if isinstance(acc, dict) and acc.get("auto_enter_pin") and str(acc.get("id") or "").lower() == "lastz":
                    matched = acc
                    break
        if matched is None:
            return
        aid = str(matched.get("id") or "").strip().lower()
        pin = vm.get_account_security_pin_for_launch(aid)
        if pin and hasattr(vm, "_schedule_enhanced_auto_pin"):
            vm._schedule_enhanced_auto_pin(int(pid), pin)
            log(f"[+] Auto-PIN watcher armed for PID {pid} ({aid})")
    except Exception as exc:
        log(f"[!] Auto-PIN watcher check skipped for PID {pid}: {exc}")


def _load_live_translator():
    """Load tools/live translator server.py cleanly (non-fatal if missing)."""
    global _LIVE_TRANSLATOR_MOD
    if _LIVE_TRANSLATOR_MOD is not None:
        return _LIVE_TRANSLATOR_MOD
    try:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        tr_path = os.path.join(repo_root, "tools", "live translator server.py")
        if not os.path.isfile(tr_path):
            return None
        spec = importlib.util.spec_from_file_location("live_translator_server", tr_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _LIVE_TRANSLATOR_MOD = mod
        return mod
    except Exception as exc:
        log(f"[!] Live translator module unavailable (non-fatal): {exc}")
        return None


def sync_translator_hook(cd, pid, tr_mod, port, cfg):
    """Inject or update the idempotent live translator Lua hook on a running Last Z client."""
    try:
        disc = cd if cd is not None else _load_client_discovery()
        if hasattr(disc, "_xlua_loaded") and not disc._xlua_loaded(pid):
            return False, "BOOTING_WAIT"
        lua_hook = tr_mod.build_translator_lua_hook(
            port=int(port),
            enabled=bool(cfg.get("enabled", True)),
            target_lang=str(cfg.get("target_lang") or "auto"),
            auto_translate_chat=bool(cfg.get("auto_translate_chat", True)),
        )
        ok, res = disc.frida_eval_lua(pid, lua_hook, timeout=5.0, retries=0)
        return ok, (res or "").strip() if ok else res
    except Exception as e:
        return False, str(e)


def attempt_patch(pid, cd=None):
    cache_dir = ""
    try:
        env_data_dir = os.environ.get("HEINZ_DATA_DIR", "").strip()
        cache_dir = (
            os.path.join(env_data_dir, "cache")
            if env_data_dir
            else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "cache")
        )
        os.makedirs(cache_dir, exist_ok=True)
    except Exception:
        pass

    try:
        psutil.Process(pid).nice(psutil.HIGH_PRIORITY_CLASS)
    except Exception:
        pass

    try:
        disc = cd if cd is not None else _load_client_discovery()
        if not disc._xlua_loaded(pid):
            return False, "BOOTING_WAIT"
        base_lua = MASTER_LUA_CODE.replace("__FORCE_FULL_LOAD_FLAG__", "false")
        norm_cache = str(cache_dir or "").replace("\\", "/").rstrip("/")
        payload = (
            f"_G._MasterCacheDirOverride = {json.dumps(norm_cache)}\n" + base_lua
            if norm_cache
            else base_lua
        )
        ok, res = disc.frida_eval_lua(pid, payload, timeout=10.0, retries=1)
        if not ok:
            return False, res
        detail = (res or "").strip() or "SUCCESS_SCHEDULED_MAIN_THREAD_V8"
        return True, detail
    except Exception as e:
        return False, str(e)


def trigger_readonly_preload(cd, pid, role="main"):
    """Trigger R3 strictly read-only cache warm-up via lightweight Lua hook."""
    try:
        disc = cd if cd is not None else _load_client_discovery()
        if hasattr(disc, "_xlua_loaded") and not disc._xlua_loaded(pid):
            return False, "BOOTING_WAIT"
        safe_role = "farm" if str(role).lower() == "farm" else "main"
        lua = PRELOAD_TRIGGER_LUA.replace("__ROLE__", safe_role)
        ok, res = disc.frida_eval_lua(pid, lua, timeout=5.0, retries=0)
        return ok, (res or "").strip() if ok else res
    except Exception as e:
        return False, str(e)


FARM_ECO_LUA_PATCH = r"""
if not DataCenter or not LuaEntry or not LuaEntry.Player then
    return "BOOTING_WAIT"
end
local uid = tostring(LuaEntry.Player.uid or "")
if uid == "" or uid == "0" then
    return "BOOTING_WAIT"
end

local unity = CS and CS.UnityEngine
local app = unity and unity.Application
local qs = unity and unity.QualitySettings
local scr = unity and unity.Screen
local shadowDisable = unity and unity.ShadowQuality and unity.ShadowQuality.Disable
local tm = TimerManager and TimerManager:GetInstance()

local lastTargetFps = nil
local lastFocused = nil
local lastWidth = nil
local lastScene = nil
local perfInitApplied = false

local function computeFarmTargetFps()
    if not app then return 60, false, 0 end
    local focused = (app.isFocused == true)
    local w = scr and scr.width or 1280
    if focused then
        return 120, true, w
    end
    if w > 0 and w <= 720 then
        return 15, false, w
    end
    return 30, false, w
end

local function applyFarmPerfSettings(targetFps)
    if app then
        if app.targetFrameRate ~= targetFps then
            app.targetFrameRate = targetFps
        end
        if app.runInBackground ~= true then
            app.runInBackground = true
        end
    end
    if qs and not perfInitApplied then
        if qs.vSyncCount ~= 0 then qs.vSyncCount = 0 end
        if shadowDisable and qs.shadows ~= shadowDisable then
            qs.shadows = shadowDisable
        end
        if qs.antiAliasing ~= 0 then qs.antiAliasing = 0 end
        if qs.softParticles ~= false then qs.softParticles = false end
        if qs.realtimeReflectionProbes ~= false then qs.realtimeReflectionProbes = false end
        perfInitApplied = true
    end
end

local initFps, initFocused, initWidth = computeFarmTargetFps()
lastTargetFps = initFps
lastFocused = initFocused
lastWidth = initWidth
lastScene = SceneManager and SceneManager.CurrSceneID
pcall(applyFarmPerfSettings, initFps)

_G._MasterAppliedForThisWorldSession = true
_G._FarmEcoMode = true

local ecoToken = (_G._farmEcoToken or 0) + 1
_G._farmEcoToken = ecoToken
local ecoBeatCount = 0

local function _doFarmAllianceHelp()
    local ah = DataCenter and DataCenter.AllianceHelpDataManager
    if ah and ah.GetHelpNum and ah:GetHelpNum() > 0 then
        if SFSNetwork and MsgDefines and MsgDefines.AlHelpAll then
            SFSNetwork.SendMessage(MsgDefines.AlHelpAll)
        elseif ah.TryAutoHelp then
            ah:TryAutoHelp()
        end
    end
end

local function _ecoTickWork()
    local tfps, focused, w = computeFarmTargetFps()
    local curScene = SceneManager and SceneManager.CurrSceneID
    if curScene ~= lastScene then
        lastScene = curScene
        perfInitApplied = false
    end
    local fpsDrifted = (app ~= nil and app.targetFrameRate ~= tfps)
    if fpsDrifted or tfps ~= lastTargetFps or focused ~= lastFocused or w ~= lastWidth or not perfInitApplied then
        lastTargetFps = tfps
        lastFocused = focused
        lastWidth = w
        applyFarmPerfSettings(tfps)
    end
    if (ecoBeatCount % 5) == 0 then
        _doFarmAllianceHelp()
        collectgarbage("step", 24)
    end
end

if tm then
    local function ecoBeat()
        if _G._farmEcoToken ~= ecoToken then return end
        ecoBeatCount = ecoBeatCount + 1
        pcall(_ecoTickWork)
        tm:DelayInvoke(ecoBeat, 1.0)
    end
    tm:DelayInvoke(ecoBeat, 1.0)
end

return "SUCCESS_FARM_SMART_FPS_" .. tostring(initFps)
"""


def attempt_farm_eco_patch(cd, pid):
    """Apply responsive smart-FPS eco/smooth patch and passive help loop to a farm or alt client."""
    try:
        if not cd._xlua_loaded(pid):
            return False, "BOOTING_WAIT"
        ok, res = cd.frida_eval_lua(pid, FARM_ECO_LUA_PATCH, timeout=8.0, retries=1)
        if not ok:
            return False, res
        return True, res.strip() or "SUCCESS_FARM_SMART_FPS"
    except Exception as e:
        return False, str(e)


def _parse_parent_pid() -> int:
    for idx, arg in enumerate(sys.argv):
        if arg == "--parent-pid" and idx + 1 < len(sys.argv):
            try:
                return int(sys.argv[idx + 1])
            except ValueError:
                return 0
        if arg.startswith("--parent-pid="):
            try:
                return int(arg.split("=", 1)[1])
            except ValueError:
                return 0
    return 0


def _is_live_daemon_process(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if not psutil.pid_exists(pid):
        return False
    try:
        p = psutil.Process(pid)
        if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
            return False
        try:
            cmd = " ".join(p.cmdline() or []).lower()
        except psutil.AccessDenied:
            try:
                pname = (p.name() or "").lower()
                return ("python" in pname) or ("heinz" in pname)
            except Exception:
                return True
        return ("lastz auto engine daemon" in cmd) or ("lastz_auto_engine_daemon" in cmd)
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    except Exception:
        return False


def _capture_parent_create_time(parent_pid: int) -> tuple[bool, float | None]:
    """Capture (alive, create_time) for parent_pid at startup to defeat Windows PID reuse."""
    if parent_pid <= 0:
        return True, None
    try:
        p = psutil.Process(parent_pid)
        if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
            return False, None
        return True, float(p.create_time())
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False, None
    except psutil.AccessDenied:
        return psutil.pid_exists(parent_pid), None
    except Exception:
        return psutil.pid_exists(parent_pid), None


def _is_parent_alive(parent_pid: int, expected_create_time: float | None) -> bool:
    """Verify parent_pid is still the exact same process instance (matching PID and create_time)."""
    if parent_pid <= 0:
        return True
    if not psutil.pid_exists(parent_pid):
        return False
    try:
        p = psutil.Process(parent_pid)
        if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
            return False
        if expected_create_time is not None:
            cur_ct = float(p.create_time())
            if abs(cur_ct - expected_create_time) > 0.01:
                return False
        return True
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    except psutil.AccessDenied:
        return psutil.pid_exists(parent_pid)
    except Exception:
        return psutil.pid_exists(parent_pid)


def _acquire_daemon_pid_lock(lock_path: str | None = None) -> str | None:
    """Atomically acquire the daemon PID lockfile with stale-PID cleanup retry.

    Returns the acquired lock_path on success, or None if another daemon holds the
    lock or the lock cannot be acquired safely (never falls through unlocked).
    """
    if not lock_path:
        lock_dir = os.path.dirname(LOG_FILE)
        lock_path = os.path.join(lock_dir, "lastz_auto_engine.pid")
    else:
        lock_dir = os.path.dirname(os.path.abspath(lock_path))

    try:
        os.makedirs(lock_dir, exist_ok=True)
    except OSError:
        return None

    for attempt in range(5):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raw = ""
            file_age = 0.0
            try:
                file_age = max(0.0, time.time() - os.path.getmtime(lock_path))
            except OSError:
                file_age = 0.0
            try:
                with open(lock_path, "r", encoding="utf-8") as fh:
                    raw = fh.read().strip()
            except FileNotFoundError:
                continue
            except OSError:
                if attempt < 4:
                    time.sleep(0.05)
                    continue
                return None

            if not raw:
                # Creator may still be flushing its PID; wait briefly before treating empty file as stale.
                if attempt < 3 and file_age < 2.0:
                    time.sleep(0.05)
                    continue
                try:
                    os.remove(lock_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    if attempt < 4:
                        time.sleep(0.05)
                        continue
                    return None
                continue

            try:
                old_pid = int(raw.splitlines()[0].strip())
            except ValueError:
                old_pid = 0

            if old_pid > 0 and _is_live_daemon_process(old_pid):
                return None

            try:
                os.remove(lock_path)
            except FileNotFoundError:
                pass
            except OSError:
                if attempt < 4:
                    time.sleep(0.05)
                    continue
                return None
            continue
        except OSError:
            if attempt < 4:
                time.sleep(0.05)
                continue
            return None

        fh = None
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.remove(lock_path)
            except OSError:
                pass
            return None

        try:
            with fh:
                fh.write(str(os.getpid()))
                fh.flush()
            return lock_path
        except Exception:
            try:
                os.remove(lock_path)
            except OSError:
                pass
            return None

    return None


def _normalize_translator_cfg(raw: dict | None) -> dict:
    cfg = dict(_DEFAULT_TRANSLATOR_CFG)
    if isinstance(raw, dict):
        if "enabled" in raw:
            cfg["enabled"] = bool(raw["enabled"])
        if "auto_translate_chat" in raw:
            cfg["auto_translate_chat"] = bool(raw["auto_translate_chat"])
        if "target_lang" in raw:
            tl = str(raw["target_lang"] or "auto").strip() or "auto"
            cfg["target_lang"] = tl
    return cfg


def _load_translator_config_cached(
    tr_mod=None,
    cache_state: dict | None = None,
    config_path: str | os.PathLike | None = None,
) -> dict:
    """Load translator config keyed by (path, st_mtime_ns, st_size) to avoid per-tick disk I/O."""
    cache = cache_state if cache_state is not None else _TRANSLATOR_CFG_CACHE
    cfg_path = config_path
    if cfg_path is None and tr_mod is not None and hasattr(tr_mod, "get_config_path"):
        try:
            cfg_path = tr_mod.get_config_path()
        except Exception:
            cfg_path = None

    if cfg_path is None:
        if tr_mod is not None and hasattr(tr_mod, "load_translator_config"):
            try:
                return _normalize_translator_cfg(tr_mod.load_translator_config())
            except Exception:
                return dict(_DEFAULT_TRANSLATOR_CFG)
        return dict(_DEFAULT_TRANSLATOR_CFG)

    path_str = str(cfg_path)
    try:
        st = os.stat(path_str)
        sig = (path_str, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        if config_path is None and tr_mod is not None and not hasattr(tr_mod, "get_config_path") and hasattr(tr_mod, "load_translator_config"):
            try:
                return _normalize_translator_cfg(tr_mod.load_translator_config())
            except Exception:
                return dict(_DEFAULT_TRANSLATOR_CFG)
        sig = (path_str, None)
        if cache.get("sig") == sig and isinstance(cache.get("cfg"), dict):
            return dict(cache["cfg"])
        defaults = dict(_DEFAULT_TRANSLATOR_CFG)
        cache["sig"] = sig
        cache["cfg"] = dict(defaults)
        return defaults

    if cache.get("sig") == sig and isinstance(cache.get("cfg"), dict):
        return dict(cache["cfg"])

    raw: dict = {}
    try:
        with open(path_str, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            raw = loaded
    except (OSError, ValueError, TypeError):
        raw = {}

    cfg = _normalize_translator_cfg(raw)
    cache["sig"] = sig
    cache["cfg"] = dict(cfg)
    return dict(cfg)


def _prune_dead_pid_state(
    current_pids: set[int],
    patched_pids: dict,
    patch_next_retry_at: dict,
    preload_state: dict,
    translator_hook_sig: dict,
    translator_retry_after: dict,
    patch_retry_counts: dict | None = None,
    session_state: dict | None = None,
) -> None:
    """Prune exited PIDs from all daemon state dictionaries (patched and unpatched)."""
    dead_patched = set(patched_pids.keys()) - current_pids
    for dp in dead_patched:
        info = patched_pids.pop(dp, {})
        preload_state.pop(dp, None)
        translator_hook_sig.pop(dp, None)
        translator_retry_after.pop(dp, None)
        patch_next_retry_at.pop(dp, None)
        if patch_retry_counts is not None:
            patch_retry_counts.pop(dp, None)
        if session_state is not None:
            session_state.pop(dp, None)
        log(f"[-] {info.get('exe_name', 'Client')} (PID {dp}) terminated. Resetting monitor state.")

    state_maps = [patch_next_retry_at, preload_state, translator_hook_sig, translator_retry_after, _DEFAULT_PATCH_RETRY_COUNTS]
    if patch_retry_counts is not None:
        state_maps.append(patch_retry_counts)
    if session_state is not None:
        state_maps.append(session_state)
    for state_map in state_maps:
        for dp in [k for k in state_map.keys() if k not in current_pids]:
            state_map.pop(dp, None)


def _process_pending_client_patches(
    cd,
    current_map: dict,
    patched_pids: dict,
    patch_next_retry_at: dict,
    preload_state: dict,
    once: bool = False,
    now_mono: float | None = None,
    patch_main_fn=None,
    patch_farm_fn=None,
    patch_retry_counts: dict | None = None,
) -> bool:
    """Non-blocking per-PID patch pass using per-PID next-retry backoff instead of time.sleep."""
    main_patcher = patch_main_fn if patch_main_fn is not None else attempt_patch
    farm_patcher = patch_farm_fn if patch_farm_fn is not None else attempt_farm_eco_patch
    now = time.monotonic() if now_mono is None else float(now_mono)
    retry_counts = patch_retry_counts if patch_retry_counts is not None else _DEFAULT_PATCH_RETRY_COUNTS
    has_pending = False

    for pid, pinfo in current_map.items():
        if pid in patched_pids:
            continue
        has_pending = True
        if now < patch_next_retry_at.get(pid, 0.0):
            continue
        if not cd._xlua_loaded(pid):
            patch_next_retry_at[pid] = now + 1.0
            continue
        role = pinfo.get("role", "farm")
        exe_name = pinfo.get("exe_name", "Client")
        label = pinfo.get("label", exe_name)
        if role == "main":
            ok, detail = main_patcher(pid, cd=cd)
        else:
            ok, detail = farm_patcher(cd, pid)
        if ok and detail != "BOOTING_WAIT":
            patch_next_retry_at.pop(pid, None)
            retry_counts.pop(pid, None)
            mode_tag = "Master Overhaul v8.5" if role == "main" else "Farm Smart Engine (120/30/15 FPS)"
            log(f"[+] {mode_tag} attached to {label} ({exe_name}, PID {pid})")
            log(f"    Mode: {detail}")
            patched_pids[pid] = pinfo
            if role == "main" and not once:
                preload_state[pid] = {"done": False, "attempts": 0, "next_at": now + 25.0}
        else:
            attempt_idx = int(retry_counts.get(pid, 0) or 0)
            cooldown = _PATCH_BACKOFF_SCHEDULE[min(attempt_idx, len(_PATCH_BACKOFF_SCHEDULE) - 1)]
            retry_counts[pid] = attempt_idx + 1
            patch_next_retry_at[pid] = now + cooldown

    return has_pending


def _check_patched_sessions(
    cd,
    current_map: dict,
    patched_pids: dict,
    patch_next_retry_at: dict,
    preload_state: dict,
    translator_hook_sig: dict,
    translator_retry_after: dict,
    patch_retry_counts: dict | None = None,
    session_state: dict | None = None,
    now_mono: float | None = None,
    probe_interval_sec: float = _SESSION_HEALTH_PROBE_INTERVAL_SEC,
) -> list[int]:
    """Throttled read-only health check (B-07) to invalidate patched PIDs on Lua/account/role reset."""
    if cd is None or not patched_pids or not hasattr(cd, "frida_eval_lua"):
        return []
    now = time.monotonic() if now_mono is None else float(now_mono)
    sess_map = session_state if session_state is not None else {}
    invalidated: list[int] = []

    def _invalidate(pid_val: int, pinfo_val: dict, reason_str: str) -> None:
        patched_pids.pop(pid_val, None)
        preload_state.pop(pid_val, None)
        translator_hook_sig.pop(pid_val, None)
        translator_retry_after.pop(pid_val, None)
        patch_next_retry_at.pop(pid_val, None)
        if patch_retry_counts is not None:
            patch_retry_counts.pop(pid_val, None)
        sess_map.pop(pid_val, None)
        invalidated.append(pid_val)
        lbl = pinfo_val.get("label", pinfo_val.get("exe_name", "Client"))
        log(f"[!] Session reset detected on {lbl} (PID {pid_val}): {reason_str}. Re-queuing patch.")

    for pid, pinfo in list(patched_pids.items()):
        cur_info = current_map.get(pid)
        if cur_info is None:
            continue
        role = pinfo.get("role", "farm")
        if role != cur_info.get("role"):
            _invalidate(pid, pinfo, "role_changed")
            continue

        rec = sess_map.setdefault(pid, {})
        last_probe = float(rec.get("last_probe_at", 0.0) or 0.0)
        if last_probe > 0.0 and (now - last_probe) < probe_interval_sec:
            continue
        rec["last_probe_at"] = now

        if hasattr(cd, "_xlua_loaded") and not cd._xlua_loaded(pid):
            _invalidate(pid, pinfo, "xlua_unloaded")
            continue

        try:
            ok, raw = cd.frida_eval_lua(int(pid), _SESSION_HEALTH_LUA, timeout=3.0, retries=0)
        except Exception:
            continue
        if not ok or not raw:
            continue

        try:
            st = json.loads(str(raw))
        except (ValueError, TypeError):
            continue
        if not isinstance(st, dict):
            continue

        reason = None
        cur_logged_in = bool(st.get("loggedIn"))
        cur_uid = str(st.get("uid") or "")
        cur_scene_id = int(st.get("sceneId") or 0)
        prev_uid = str(rec.get("uid") or "")
        prev_logged_in = rec.get("logged_in")
        prev_scene_id = rec.get("scene_id")

        if st.get("masterPatched") is not True:
            reason = "lua_reset_or_unpatched"
        elif role == "farm" and st.get("farmEco") is not True:
            reason = "farm_eco_reset"
        elif role == "main" and st.get("farmEco") is True:
            reason = "farm_to_main_role_mismatch"
        elif prev_uid and cur_uid and cur_uid != prev_uid:
            reason = "uid_changed"
        elif prev_logged_in is True and cur_logged_in is False:
            reason = "logged_out"
        elif prev_logged_in is False and cur_logged_in is True:
            reason = "logged_in_transition"
        elif prev_scene_id == 0 and cur_scene_id in (1, 2) and not prev_uid:
            reason = "entered_game_scene"

        if reason:
            _invalidate(pid, pinfo, reason)
            continue

        rec["uid"] = cur_uid
        rec["logged_in"] = cur_logged_in
        rec["scene_id"] = cur_scene_id
        rec["server_id"] = int(st.get("serverId") or 0)

    return invalidated


def _sync_translator_tick(
    cd,
    tr_mod,
    current_pids: set[int],
    patched_pids: dict,
    translator_hook_sig: dict,
    translator_retry_after: dict,
    tr_state: dict,
    cfg_cache: dict,
    now_mono: float | None = None,
    probe_interval_sec: float = _TRANSLATOR_PROBE_INTERVAL_SEC,
) -> None:
    """Throttled translator health probe + config-cached hook sync."""
    if tr_mod is None:
        return
    try:
        now = time.monotonic() if now_mono is None else float(now_mono)
        tr_cfg = _load_translator_config_cached(tr_mod, cache_state=cfg_cache)
        tr_enabled = bool(tr_cfg.get("enabled", True))
        last_probe = float(tr_state.get("last_probe_at", 0.0) or 0.0)
        prev_enabled = bool(tr_state.get("prev_enabled", True))
        cur_port = int(tr_state.get("port", 0) or 0)

        need_probe = (
            last_probe <= 0.0
            or (now - last_probe) >= probe_interval_sec
            or (tr_enabled and not prev_enabled)
            or (tr_enabled and cur_port <= 0 and (now - last_probe) >= 5.0)
        )
        tr_state["prev_enabled"] = tr_enabled

        if need_probe:
            tr_state["last_probe_at"] = now
            tr_info = tr_mod.ensure_server_running()
            if tr_info and tr_info.get("running"):
                cur_port = int(tr_info.get("port") or cur_port or 18765)
                tr_state["port"] = cur_port
                if not tr_info.get("external", False):
                    tr_state["started_here"] = True
            else:
                cur_port = 0
                tr_state["port"] = 0

        if cur_port > 0 and patched_pids:
            hook_ver = int(getattr(tr_mod, "TRANSLATOR_HOOK_VERSION", 1) or 1)
            tr_sig = (
                hook_ver,
                cur_port,
                tr_enabled,
                str(tr_cfg.get("target_lang") or "auto"),
                bool(tr_cfg.get("auto_translate_chat", True)),
            )
            for pid, pinfo in list(patched_pids.items()):
                if pid not in current_pids:
                    continue
                prev_sig = translator_hook_sig.get(pid)
                if prev_sig == tr_sig:
                    if need_probe and tr_enabled and cd is not None and hasattr(tr_mod, "build_translator_diag_lua"):
                        try:
                            diag_lua = str(tr_mod.build_translator_diag_lua() or "")
                            if diag_lua:
                                ok_d, raw_d = cd.frida_eval_lua(int(pid), diag_lua, timeout=3.0, retries=0)
                                if ok_d and raw_d:
                                    diag_obj = json.loads(str(raw_d))
                                    if isinstance(diag_obj, dict) and diag_obj.get("hooked") is False:
                                        translator_hook_sig.pop(pid, None)
                                        prev_sig = None
                        except Exception:
                            pass
                if prev_sig == tr_sig:
                    continue
                if not tr_enabled and prev_sig is None:
                    continue
                if now < translator_retry_after.get(pid, 0.0):
                    continue
                ok_tr, res_tr = sync_translator_hook(cd, pid, tr_mod, cur_port, tr_cfg)
                res_str = str(res_tr or "").strip()
                if ok_tr and (
                    res_str.startswith("TRANSLATOR_HOOK_ENABLED")
                    or res_str == "TRANSLATOR_HOOK_DISABLED"
                ):
                    translator_hook_sig[pid] = tr_sig
                    translator_retry_after.pop(pid, None)
                    lbl = pinfo.get("label", pinfo.get("exe_name", "Client"))
                    log(f"[+] Live Translator hook synced on {lbl} (PID {pid}): {res_str}")
                else:
                    translator_retry_after[pid] = now + 5.0
    except Exception:
        tr_state["port"] = 0


def main():
    once = "--once" in sys.argv
    parent_pid = _parse_parent_pid()
    parent_alive_at_start, parent_create_time = _capture_parent_create_time(parent_pid)
    if parent_pid > 0 and not parent_alive_at_start:
        log(f"- Parent Hub (PID {parent_pid}) already exited before watcher startup; exiting cleanly. -")
        return

    lock_path = None
    if not once:
        lock_path = _acquire_daemon_pid_lock()
        if not lock_path:
            log("- Another auto-engine watcher daemon is already active (or PID lock unavailable); exiting duplicate instance. -")
            return

    cd = _load_client_discovery()
    tr_mod = _load_live_translator()
    translator_port = 0
    translator_started_here = False
    if tr_mod is not None:
        try:
            tr_info = tr_mod.ensure_server_running()
            if tr_info and tr_info.get("running"):
                translator_port = int(tr_info.get("port") or 18765)
                translator_started_here = not bool(tr_info.get("external", False))
                log(f"[+] Live Translator bridge ready on http://127.0.0.1:{translator_port}/client.php")
        except Exception as tr_exc:
            log(f"[!] Live Translator server startup skipped (non-fatal): {tr_exc}")

    log("- Last Z multi-client auto-engine watcher daemon (v8.1) -")
    log("- Monitoring for Main and Farm/Alt Last Z launches (adaptive idle sleep) -")

    sfc_mod = _load_sync_farm_clients()
    if sfc_mod is not None:
        run_farm_launcher_guard(sfc_mod)
    last_launcher_guard_at = time.monotonic()
    launcher_guard_interval_sec = 300.0

    patched_pids = {}
    patch_next_retry_at = {}
    patch_retry_counts = {}
    auto_pin_started_pids = set()
    session_state = {}
    preload_state = {}
    translator_hook_sig = {}
    translator_retry_after = {}
    tr_state = {
        "port": translator_port,
        "started_here": translator_started_here,
        "last_probe_at": time.monotonic() if translator_port > 0 else 0.0,
        "prev_enabled": True,
    }
    tr_cfg_cache = {}
    idle_since = time.monotonic()
    last_loop_err_sig = ""
    last_loop_err_at = 0.0

    try:
        while True:
            try:
                if parent_pid > 0 and not _is_parent_alive(parent_pid, parent_create_time):
                    log(f"- Parent Hub (PID {parent_pid}) exited; stopping watcher daemon cleanly. -")
                    break

                procs = cd.find_running_processes()
                current_map = {p["pid"]: p for p in procs}
                current_pids = set(current_map.keys())
                auto_pin_started_pids.intersection_update(current_pids)
                if not once:
                    for pid, pinfo in current_map.items():
                        _maybe_schedule_auto_pin_for_pid(int(pid), pinfo, auto_pin_started_pids)

                _prune_dead_pid_state(
                    current_pids,
                    patched_pids,
                    patch_next_retry_at,
                    preload_state,
                    translator_hook_sig,
                    translator_retry_after,
                    patch_retry_counts=patch_retry_counts,
                    session_state=session_state,
                )

                if not once:
                    _check_patched_sessions(
                        cd,
                        current_map,
                        patched_pids,
                        patch_next_retry_at,
                        preload_state,
                        translator_hook_sig,
                        translator_retry_after,
                        patch_retry_counts=patch_retry_counts,
                        session_state=session_state,
                    )

                has_pending = _process_pending_client_patches(
                    cd,
                    current_map,
                    patched_pids,
                    patch_next_retry_at,
                    preload_state,
                    once=once,
                    patch_retry_counts=patch_retry_counts,
                )

                _sync_translator_tick(
                    cd,
                    tr_mod,
                    current_pids,
                    patched_pids,
                    translator_hook_sig,
                    translator_retry_after,
                    tr_state,
                    tr_cfg_cache,
                )
                translator_started_here = bool(tr_state.get("started_here", translator_started_here))

                if not once and preload_state:
                    now_mono = time.monotonic()
                    for pid, pst in list(preload_state.items()):
                        if pid not in current_pids or pst["done"] or now_mono < pst["next_at"]:
                            continue
                        ok_p, res_p = trigger_readonly_preload(cd, pid, role="main")
                        res_str = str(res_p or "").strip()
                        if ok_p and res_str in ("ALREADY_DONE", "SKIPPED:farm_eco_mode", "PRELOAD_HOOK_NOT_INSTALLED"):
                            pst["done"] = True
                            if res_str == "ALREADY_DONE":
                                log(f"[+] R3 read-only preload confirmed complete for PID {pid}")
                        elif ok_p and (res_str == "IN_PROGRESS" or res_str.startswith("WARMUP_SCHEDULED")):
                            pst["attempts"] += 1
                            if res_str.startswith("WARMUP_SCHEDULED"):
                                log(f"[+] R3 read-only preload fallback scheduled for PID {pid}: {res_str}")
                            pst["done"] = pst["attempts"] >= 10
                            pst["next_at"] = now_mono + 10.0
                        else:
                            pst["attempts"] += 1
                            pst["done"] = pst["attempts"] >= 10
                            pst["next_at"] = now_mono + 30.0

                if not once and sfc_mod is not None:
                    now_guard = time.monotonic()
                    if (now_guard - last_launcher_guard_at) >= launcher_guard_interval_sec:
                        last_launcher_guard_at = now_guard
                        run_farm_launcher_guard(sfc_mod)

                if once:
                    break

                # Adaptive polling cadence: fast when booting (1.5s), steady when clients running (3.0s), deep idle when 0 clients (5.0s)
                if current_pids:
                    idle_since = time.monotonic()
                    sleep_sec = 1.5 if has_pending else 3.0
                else:
                    sleep_sec = 5.0 if (time.monotonic() - idle_since) >= 15.0 else 2.5
                time.sleep(sleep_sec)
            except Exception as exc:
                now_err = time.monotonic()
                err_sig = f"{type(exc).__name__}:{exc}"
                if once or err_sig != last_loop_err_sig or (now_err - last_loop_err_at) >= 30.0:
                    last_loop_err_sig = err_sig
                    last_loop_err_at = now_err
                    tb_frames = " ; ".join(
                        ln.strip()
                        for ln in traceback.format_exc().rstrip().splitlines()[:-1]
                        if ln.strip()
                    )
                    log(f"[!] Watcher loop error: {err_sig} | {tb_frames}")
                if once:
                    break
                time.sleep(3.0)
    finally:
        if tr_mod is not None and translator_started_here:
            try:
                tr_mod.stop_server()
            except Exception:
                pass
        if lock_path and os.path.exists(lock_path):
            try:
                with open(lock_path, "r", encoding="utf-8") as fh:
                    cur = fh.read().strip()
                if cur == str(os.getpid()):
                    os.remove(lock_path)
            except Exception:
                pass


if __name__ == "__main__":
    main()
