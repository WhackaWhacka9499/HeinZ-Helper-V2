import argparse
import importlib.util
import os
import sys
import time
import json

if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

MASTER_LUA_CODE = r"""
-- Last Z master engine overhaul v8.5 (Eagle-Eye full-map zoom, GPU-instanced HQ/monster proxies, live AOI sector reconciliation)
if not DataCenter or not SceneManager or not TimerManager or type(TimerManager.GetInstance) ~= "function" or not LuaEntry or not LuaEntry.Player then
    return "BOOTING_WAIT"
end
do
    local _okTm, _tmInst = pcall(TimerManager.GetInstance, TimerManager)
    if not _okTm or not _tmInst then
        return "BOOTING_WAIT"
    end
    local _bootUid = tostring(LuaEntry.Player.uid or "")
    if _bootUid == "" or _bootUid == "0" or _bootUid == "nil" then
        return "BOOTING_WAIT"
    end
end

local function IsNull(o)
    if o == nil then return true end
    if type(o) == "userdata" then
        return o:Equals(nil)
    end
    return false
end

local function SafeTableCount(t)
    if type(t) ~= "table" then return 0 end
    local c = 0
    for _ in pairs(t) do c = c + 1 end
    return c
end
if type(table.count) ~= "function" then
    table.count = SafeTableCount
end

local _cachedRjson = nil
local function GetRapidJson()
    if _cachedRjson ~= nil then
        return _cachedRjson or nil
    end
    local loaded = package and package.loaded and package.loaded.rapidjson
    if loaded then
        _cachedRjson = loaded
        return loaded
    end
    local ok, mod = pcall(require, "rapidjson")
    if ok and mod then
        _cachedRjson = mod
        return mod
    end
    _cachedRjson = false
    return nil
end

local function GetActiveWorldServerId(mgr)
    mgr = mgr or (DataCenter and DataCenter.WorldPointManager)
    if mgr then
        if type(mgr.GetShowServerId) == "function" then
            local okShow, showSid = pcall(mgr.GetShowServerId, mgr)
            local numShow = okShow and tonumber(showSid) or nil
            if numShow and numShow > 0 then
                return numShow
            end
        end
        local aoiSid = tonumber(mgr.aoiServerId or 0) or 0
        if aoiSid > 0 then return aoiSid end
    end
    local p = LuaEntry and LuaEntry.Player
    if p then
        if type(p.GetCurServerId) == "function" then
            local okCur, curSid = pcall(p.GetCurServerId, p)
            local numCur = okCur and tonumber(curSid) or nil
            if numCur and numCur > 0 then
                return numCur
            end
        end
        if type(p.IsInSelfServer) == "function" and type(p.GetCrossServerId) == "function" then
            local okSelf, inSelf = pcall(p.IsInSelfServer, p)
            if okSelf and inSelf == false then
                local okCross, crossSid = pcall(p.GetCrossServerId, p)
                local numCross = okCross and tonumber(crossSid) or nil
                if numCross and numCross > 0 then
                    return numCross
                end
            end
        end
        if type(p.GetSelfServerId) == "function" then
            local ok, sid = pcall(p.GetSelfServerId, p)
            local numSid = ok and tonumber(sid) or nil
            if numSid and numSid > 0 then
                return numSid
            end
        end
    end
    return 0
end

local function ResolveCacheServerId(serverId, mgr)
    local sid = tonumber(serverId)
    if not sid or sid <= 0 then
        sid = tonumber(GetActiveWorldServerId(mgr)) or 0
    end
    if sid < 0 then sid = 0 end
    return sid
end

local function IsInstancedBattlefieldWorld(serverId, mgr)
    if type(SlgCanyonUtil) == "table" and type(SlgCanyonUtil.IsInCanyonActivity) == "function" then
        local okC, inCanyon = pcall(SlgCanyonUtil.IsInCanyonActivity)
        if okC and inCanyon == true then
            return true
        end
    end
    local p = LuaEntry and LuaEntry.Player
    if p then
        local st = tonumber(p.serverType or 0) or 0
        if st ~= 0 then
            return true
        end
        local chkSid = tonumber(p.checkServerId or 0) or 0
        if chkSid >= 8000 then
            return true
        end
    end
    if mgr and tonumber(mgr.worldType or 0) ~= 0 then
        return true
    end
    local sid = ResolveCacheServerId(serverId, mgr)
    if sid >= 8000 then
        return true
    end
    return false
end
_G.IsInstancedBattlefieldWorld = IsInstancedBattlefieldWorld

_G._PersistentWorldPointCacheByServer = _G._PersistentWorldPointCacheByServer or {}
_G._PersistentDesertCacheByServer = _G._PersistentDesertCacheByServer or {}
_G._MonsterIdSet = _G._MonsterIdSet or {}
_G._DynamicBuildIdSet = _G._DynamicBuildIdSet or {}
_G._WorldCacheDirtyCount = _G._WorldCacheDirtyCount or {}
_G._WorldCacheLastSaveTs = _G._WorldCacheLastSaveTs or {}
_G._MasterLiveSessionId = _G._MasterLiveSessionId or (tostring(os.time()) .. "_" .. tostring(math.random(100000, 999999)))
_G._MasterWorldCacheEpoch = _G._MasterWorldCacheEpoch or (os.time() * 1000 + math.random(100, 999))
_G._MasterActiveWorldSid = _G._MasterActiveWorldSid or 0
_G._MasterHqByOwnerUid = _G._MasterHqByOwnerUid or {}
_G._MasterHqByMainIdx = _G._MasterHqByMainIdx or {}
_G._MasterCacheGridByServer = _G._MasterCacheGridByServer or {}
_G._MasterLiveRemovedSeq = _G._MasterLiveRemovedSeq or 0
_G._MasterLiveRemovedRing = _G._MasterLiveRemovedRing or {}
_G._MasterPendingAoiBoxes = _G._MasterPendingAoiBoxes or {}
_G._MasterV84SanitizedByServer = _G._MasterV84SanitizedByServer or {}
_G._FullMapLoadState = _G._FullMapLoadState or {
    active = false,
    done = 0,
    total = 0,
    serverId = 0,
    lastCompletedAt = 0,
}

local BUCKET_SIZE = 50
local MONSTER_NEAR_3D_RADIUS = 85
local MONSTER_EVICT_3D_RADIUS = 115
_G._MasterSpatialGrid = _G._MasterSpatialGrid or {}
_G._MasterDirtyBuckets = _G._MasterDirtyBuckets or {}
_G._MasterViewPointCount = _G._MasterViewPointCount or 0
_G._MasterGridTableRef = _G._MasterGridTableRef or nil
_G._MasterObjCount = _G._MasterObjCount or 0
_G._MasterAllObjRef = _G._MasterAllObjRef or nil
_G._MasterNear3DMonsters = _G._MasterNear3DMonsters or {}
_G._MasterProxyMonsterLabels = _G._MasterProxyMonsterLabels or {}
_G._MasterProxyMonsters = _G._MasterProxyMonsters or {}
_G._MasterProxyHQs = _G._MasterProxyHQs or {}
_G._MasterNear3DHQs = _G._MasterNear3DHQs or {}
_G._MasterMonsterLevelCache = _G._MasterMonsterLevelCache or {}
_G._MasterReconcilePass = _G._MasterReconcilePass or nil
_G._MasterReconcileToken = _G._MasterReconcileToken or 0
_G._MasterLastResLodCamX = _G._MasterLastResLodCamX or -9999
_G._MasterLastResLodCamY = _G._MasterLastResLodCamY or -9999
_G._MasterLastCfgZoom = _G._MasterLastCfgZoom or -9999
_G._MasterLastScaleZoom = _G._MasterLastScaleZoom or -9999

local _DEFAULT_CACHE_DIR = "./data/cache"
_G._WorldCacheLoadedOk = _G._WorldCacheLoadedOk or {}

local function GetCacheDir()
    local ov = _G._MasterCacheDirOverride
    if type(ov) == "string" and ov ~= "" then
        return (ov:gsub("\\", "/"):gsub("/+$", ""))
    end
    local envDir = os and os.getenv and os.getenv("HEINZ_DATA_DIR")
    if type(envDir) == "string" and envDir ~= "" then
        return (envDir:gsub("\\", "/"):gsub("/+$", "")) .. "/cache"
    end
    return _DEFAULT_CACHE_DIR
end

local function GetServerCacheTables(serverId, mgr)
    local sid = ResolveCacheServerId(serverId, mgr)
    _G._PersistentWorldPointCacheByServer[sid] = _G._PersistentWorldPointCacheByServer[sid] or {}
    _G._PersistentDesertCacheByServer[sid] = _G._PersistentDesertCacheByServer[sid] or {}
    _G._PersistentWorldPointCache = _G._PersistentWorldPointCacheByServer[sid]
    _G._PersistentDesertCache = _G._PersistentDesertCacheByServer[sid]
    return _G._PersistentWorldPointCacheByServer[sid], _G._PersistentDesertCacheByServer[sid], sid
end

local function GetCacheFilePath(serverId, mgr)
    local dir = GetCacheDir()
    local sid = ResolveCacheServerId(serverId, mgr)
    if sid > 0 then
        return dir .. "/world_map_cache_s" .. tostring(sid) .. ".json"
    end
    return dir .. "/world_map_cache.json"
end

local function MarkWorldCacheDirty(serverId, delta)
    local sid = ResolveCacheServerId(serverId)
    _G._WorldCacheDirtyCount[sid] = (_G._WorldCacheDirtyCount[sid] or 0) + (delta or 1)
end

local _DISK_SAVE_MIN_INTERVAL_SEC = 20

function _G.SaveWorldCacheToDisk(serverId, forceSave)
    pcall(function()
        if IsInstancedBattlefieldWorld(serverId) then return end
        local cache, _, sid = GetServerCacheTables(serverId)
        if IsInstancedBattlefieldWorld(sid) then return end
        if not cache or not next(cache) then return end
        local dirty = _G._WorldCacheDirtyCount[sid] or 0
        local lastSave = _G._WorldCacheLastSaveTs[sid] or 0
        local now = os.time()
        if not forceSave then
            if dirty <= 0 then return end
            if (now - lastSave) < _DISK_SAVE_MIN_INTERVAL_SEC then
                return
            end
        elseif dirty <= 0 and lastSave > 0 then
            return
        end
        local rjson = GetRapidJson()
        if not rjson then return end
        local exportObj = {}
        local ptCount = 0
        for k, v in pairs(cache) do
            -- Never persist ephemeral wandering monsters/NPCs (pointType == 4) to disk cache
            local ptVal = (type(v) == "table" and tonumber(v.pointType or v.PointType or 0)) or 0
            if ptVal ~= 4 then
                exportObj[tostring(k)] = v
                ptCount = ptCount + 1
            end
        end
        if ptCount <= 0 then return end
        local encoded = rjson.encode(exportObj)
        if type(encoded) ~= "string" or #encoded < 5 then return end
        local filePath = GetCacheFilePath(sid)
        local hasExisting = false
        local existingSize = 0
        local ef = io.open(filePath, "rb")
        if ef then
            hasExisting = true
            existingSize = ef:seek("end") or 0
            ef:close()
        end
        -- Only guard non-forced saves from clobbering a real file before initial live points arrive;
        -- forced saves and populated live caches ALWAYS overwrite stale/bloated disk files cleanly.
        if (not forceSave) and existingSize >= 4096 and ptCount < 5 then
            return
        end
        local randTag = tostring(now) .. "_" .. tostring(math.random(100000, 999999))
        local tmpPath = filePath .. "." .. randTag .. ".tmp"
        local bakPath = filePath .. "." .. randTag .. ".bak"
        local f = io.open(tmpPath, "wb")
        if not f then return end
        local okW = f:write(encoded)
        local okFlush = false
        if okW then
            okFlush = (f:flush() ~= nil)
        end
        local okClose = f:close()
        if not okW or not okFlush or not okClose then
            pcall(os.remove, tmpPath)
            return
        end
        local movedToBak = false
        if hasExisting then
            local okBakCall, bakRes = pcall(os.rename, filePath, bakPath)
            if not (okBakCall and bakRes) then
                pcall(os.remove, tmpPath)
                return
            end
            movedToBak = true
        end
        local okCall, renRes = pcall(function() return os.rename(tmpPath, filePath) end)
        if okCall and renRes then
            if movedToBak then
                pcall(os.remove, bakPath)
            end
            _G._WorldCacheDirtyCount[sid] = 0
            _G._WorldCacheLastSaveTs[sid] = now
            _G._WorldCacheLoadedOk[sid] = true
        else
            if movedToBak then
                pcall(os.rename, bakPath, filePath)
            end
            pcall(os.remove, tmpPath)
        end
    end)
end

function _G.LoadWorldCacheFromDisk(serverId)
    pcall(function()
        local cache, _, sid = GetServerCacheTables(serverId)
        local rjson = GetRapidJson()
        if not rjson then return end
        local filePath = GetCacheFilePath(sid)
        local f = io.open(filePath, "rb")
        if not f then return end
        local content = f:read("*a")
        f:close()
        if not content or #content < 5 then return end
        local decoded = rjson.decode(content)
        if type(decoded) == "table" and next(decoded) ~= nil then
            local hadLivePoints = (next(cache) ~= nil)
            local prevDirty = _G._WorldCacheDirtyCount[sid] or 0
            for kStr, v in pairs(decoded) do
                local kNum = tonumber(kStr)
                local ptVal = (type(v) == "table" and tonumber(v.pointType or v.PointType or 0)) or 0
                if kNum and ptVal ~= 4 and cache[kNum] == nil then
                    cache[kNum] = v
                end
            end
            if not hadLivePoints then
                _G._WorldCacheDirtyCount[sid] = 0
                _G._WorldCacheLastSaveTs[sid] = os.time()
            else
                _G._WorldCacheDirtyCount[sid] = math.max(prevDirty, 1)
            end
            _G._WorldCacheLoadedOk[sid] = true
        end
    end)
end

-- Live gameplay NEVER auto-loads stale hours-old disk cache on boot into _PersistentWorldPointCacheByServer.
-- In-memory server caches stay strictly live-session server data populated by AOI packets and StartBackgroundWorldPreloader.
do
    local _, _, initSid = GetServerCacheTables()
    if initSid and initSid > 0 then
        _G._MasterActiveWorldSid = initSid
    end
end

local function FastIndexToXY(pointIndex)
    local tw = TileCountX or 1000
    local z = pointIndex - 1
    local py = math.floor(z / tw)
    return z - py * tw, py
end

local function IndexViewPoint(mgr, pointIndex, entry, markDirty)
    if not pointIndex or type(entry) ~= "table" then return end
    local px = entry._px
    local py = entry._py
    if px == nil or py == nil then
        px, py = FastIndexToXY(pointIndex)
        entry._px = px
        entry._py = py
    end
    local bx = math.floor(px / BUCKET_SIZE)
    local by = math.floor(py / BUCKET_SIZE)
    local bKey = by * 4096 + bx
    local grid = _G._MasterSpatialGrid
    local bucket = grid[bKey]
    if not bucket then
        bucket = {}
        grid[bKey] = bucket
    end
    if bucket[pointIndex] == nil then
        _G._MasterViewPointCount = (_G._MasterViewPointCount or 0) + 1
    end
    bucket[pointIndex] = entry
    if markDirty then
        _G._MasterDirtyBuckets[bKey] = true
    end
end

local function UnindexViewPoint(pointIndex, entry)
    if not pointIndex then return end
    local px = type(entry) == "table" and entry._px or nil
    local py = type(entry) == "table" and entry._py or nil
    if px == nil or py == nil then
        px, py = FastIndexToXY(pointIndex)
    end
    local bx = math.floor(px / BUCKET_SIZE)
    local by = math.floor(py / BUCKET_SIZE)
    local bKey = by * 4096 + bx
    local bucket = _G._MasterSpatialGrid and _G._MasterSpatialGrid[bKey]
    if bucket and bucket[pointIndex] ~= nil then
        bucket[pointIndex] = nil
        _G._MasterViewPointCount = math.max(0, (_G._MasterViewPointCount or 1) - 1)
    end
end

local function RebuildSpatialGrid(mgr)
    local grid = {}
    local count = 0
    if mgr and type(mgr.allViewPoints) == "table" then
        for k, entry in pairs(mgr.allViewPoints) do
            if type(entry) == "table" then
                local px = entry._px
                local py = entry._py
                if px == nil or py == nil then
                    px, py = FastIndexToXY(k)
                    entry._px = px
                    entry._py = py
                end
                local bx = math.floor(px / BUCKET_SIZE)
                local by = math.floor(py / BUCKET_SIZE)
                local bKey = by * 4096 + bx
                local bucket = grid[bKey]
                if not bucket then
                    bucket = {}
                    grid[bKey] = bucket
                end
                bucket[k] = entry
                count = count + 1
            end
        end
    end
    _G._MasterSpatialGrid = grid
    _G._MasterDirtyBuckets = {}
    _G._MasterViewPointCount = count
    _G._MasterGridTableRef = mgr and mgr.allViewPoints or nil
    _G._MasterStreamReset = true
end

local function SyncSpatialGridIfReplaced(mgr)
    if not mgr then return end
    local vp = mgr.allViewPoints
    if type(vp) ~= "table" then
        if (_G._MasterViewPointCount or 0) > 0 or _G._MasterGridTableRef ~= nil then
            RebuildSpatialGrid(mgr)
        end
        return
    end
    if _G._MasterGridTableRef ~= vp or ((_G._MasterViewPointCount or 0) > 0 and next(vp) == nil) then
        RebuildSpatialGrid(mgr)
    end
end

local function _syncMasterObjCount(targetMgr)
    if not targetMgr or type(targetMgr.allObj) ~= "table" then
        _G._MasterObjCount = 0
        _G._MasterAllObjRef = nil
        return 0
    end
    if _G._MasterAllObjRef ~= targetMgr.allObj or ((_G._MasterObjCount or 0) > 0 and next(targetMgr.allObj) == nil) then
        _G._MasterAllObjRef = targetMgr.allObj
        _G._MasterObjCount = SafeTableCount(targetMgr.allObj)
    end
    return _G._MasterObjCount or 0
end

local function _extractPointMeta(pi)
    if type(pi) ~= "table" then return 0, 0, "" end
    local pt = tonumber(pi.pointType or pi.PointType or 0) or 0
    local bi = pi.buildInfo
    local bid = (type(bi) == "table" and (tonumber(bi.buildId or bi.itemId or 0) or 0)) or 0
    local uid = ""
    if type(bi) == "table" and bi.ownerUid ~= nil and tostring(bi.ownerUid) ~= "" then
        uid = tostring(bi.ownerUid)
    elseif pi.ownerUid ~= nil and tostring(pi.ownerUid) ~= "" then
        uid = tostring(pi.ownerUid)
    elseif type(pi.playerInfo) == "table" and pi.playerInfo.uid ~= nil and tostring(pi.playerInfo.uid) ~= "" then
        uid = tostring(pi.playerInfo.uid)
    end
    return pt, bid, uid
end

local function _getHqMaps(sid)
    _G._MasterHqByOwnerUid = _G._MasterHqByOwnerUid or {}
    _G._MasterHqByMainIdx = _G._MasterHqByMainIdx or {}
    local byUid = _G._MasterHqByOwnerUid[sid]
    if type(byUid) ~= "table" then
        byUid = {}
        _G._MasterHqByOwnerUid[sid] = byUid
    end
    local byMain = _G._MasterHqByMainIdx[sid]
    if type(byMain) ~= "table" then
        byMain = {}
        _G._MasterHqByMainIdx[sid] = byMain
    end
    return byUid, byMain
end

local function _indexCachePoint(sid, pointIndex)
    local numIdx = tonumber(pointIndex)
    if not numIdx or numIdx <= 0 then return end
    _G._MasterCacheGridByServer = _G._MasterCacheGridByServer or {}
    local srvGrid = _G._MasterCacheGridByServer[sid]
    if type(srvGrid) ~= "table" then
        srvGrid = {}
        _G._MasterCacheGridByServer[sid] = srvGrid
    end
    local px, py = FastIndexToXY(numIdx)
    local bKey = math.floor(py / BUCKET_SIZE) * 4096 + math.floor(px / BUCKET_SIZE)
    local bucket = srvGrid[bKey]
    if not bucket then
        bucket = {}
        srvGrid[bKey] = bucket
    end
    bucket[numIdx] = true
end

local function _unindexCachePoint(sid, pointIndex)
    local numIdx = tonumber(pointIndex)
    if not numIdx or numIdx <= 0 then return end
    local srvGrid = _G._MasterCacheGridByServer and _G._MasterCacheGridByServer[sid]
    if type(srvGrid) ~= "table" then return end
    local px, py = FastIndexToXY(numIdx)
    local bKey = math.floor(py / BUCKET_SIZE) * 4096 + math.floor(px / BUCKET_SIZE)
    local bucket = srvGrid[bKey]
    if bucket then
        bucket[numIdx] = nil
    end
end

local function _recordLiveRemoval(sid, pointIndex, pi, reason)
    local numIdx = tonumber(pointIndex)
    if not numIdx or numIdx <= 0 then return end
    local pt, bid, uid = _extractPointMeta(pi)
    local removedUid = ""
    if reason ~= "moved" then
        if pt == 6 and bid == 400000 and uid ~= "" then
            removedUid = uid
        elseif pt == 7 then
            removedUid = "rss:" .. tostring(sid) .. ":" .. tostring(numIdx)
        end
    end
    local px, py = FastIndexToXY(numIdx)
    local seq = (_G._MasterLivePointSeq or 0) + 1
    _G._MasterLivePointSeq = seq
    _G._MasterLiveRemovedSeq = seq
    local rRing = _G._MasterLiveRemovedRing
    if type(rRing) ~= "table" then
        rRing = {}
        _G._MasterLiveRemovedRing = rRing
    end
    local slot = ((seq - 1) % 800) + 1
    rRing[slot] = {
        seq = seq,
        sid = sid,
        k = numIdx,
        x = px,
        y = py,
        pt = pt,
        bid = bid,
        uid = removedUid,
        reason = reason or "removed",
    }
end

local function _purgeWorldPoint(mgr, pointIndex, sid, reason)
    if not mgr or pointIndex == nil then return false end
    local numIdx = tonumber(pointIndex)
    local key = numIdx or pointIndex
    local avp = mgr.allViewPoints
    local prevEntry = (type(avp) == "table") and (avp[key] or avp[pointIndex]) or nil
    local ptCache, desertCache, resSid = GetServerCacheTables(sid, mgr)
    local prevPi = (type(prevEntry) == "table" and prevEntry.pointInfo) or (ptCache and (ptCache[key] or ptCache[pointIndex])) or nil
    local pt, bid, uid = _extractPointMeta(prevPi)
    local hqByUid, hqByMain = _getHqMaps(resSid)
    if pt == 6 and bid == 400000 and uid ~= "" and hqByUid[uid] == key then
        hqByUid[uid] = nil
    end
    local trackedUid = hqByMain[key]
    if trackedUid ~= nil then
        if hqByUid[trackedUid] == key then
            hqByUid[trackedUid] = nil
        end
        hqByMain[key] = nil
    end

    local prevObj = (type(mgr.allObj) == "table") and (mgr.allObj[key] or mgr.allObj[pointIndex]) or nil
    if prevObj and prevObj._ClearProxyVisual then
        pcall(prevObj._ClearProxyVisual, prevObj)
    end
    if _G._MasterNear3DMonsters then _G._MasterNear3DMonsters[key] = nil end
    if _G._MasterProxyMonsterLabels then _G._MasterProxyMonsterLabels[key] = nil end
    if _G._MasterProxyMonsters then _G._MasterProxyMonsters[key] = nil end
    if type(mgr.toBuildSet) == "table" then
        mgr.toBuildSet[key] = nil
        mgr.toBuildSet[pointIndex] = nil
    end

    local cntBefore = _G._MasterObjCount or 0
    local origRemove = mgr._origRemovePointInfo
    if type(origRemove) == "function" then
        pcall(origRemove, mgr, key, true, false)
    end
    if type(mgr.allObj) == "table" and mgr.allObj[key] ~= nil then
        if type(mgr.DestroyObject) == "function" then
            pcall(mgr.DestroyObject, mgr, key)
        end
        if mgr.allObj[key] ~= nil then
            mgr.allObj[key] = nil
        end
    end
    if prevObj ~= nil and (type(mgr.allObj) ~= "table" or mgr.allObj[key] == nil) and (_G._MasterObjCount or 0) == cntBefore then
        _G._MasterObjCount = math.max(0, cntBefore - 1)
    end

    if type(avp) == "table" then
        avp[key] = nil
        avp[pointIndex] = nil
    end
    UnindexViewPoint(key, prevEntry)
    if ptCache then
        ptCache[key] = nil
        ptCache[pointIndex] = nil
    end
    if desertCache then
        desertCache[key] = nil
        desertCache[pointIndex] = nil
    end
    _unindexCachePoint(resSid, key)

    -- Also clear multi-tile sub-cells belonging to this mainIndex so no orphaned footprint cells remain
    local tileSz = (type(prevPi) == "table" and (tonumber(prevPi.cacheTileSize or (type(prevPi.buildInfo) == "table" and prevPi.buildInfo.tileSize) or 1) or 1)) or 1
    if numIdx and numIdx > 0 and (bid == 400000 or tileSz > 1) then
        local tw = TileCountX or 1000
        local th = TileCountY or 1000
        local px, py = FastIndexToXY(numIdx)
        local rad = (tileSz >= 3) and 2 or 1
        for dx = -rad, rad do
            local nx = px + dx
            if nx >= 0 and nx < tw then
                for dy = -rad, rad do
                    local ny = py + dy
                    if ny >= 0 and ny < th then
                        local subIdx = ny * tw + nx + 1
                        if subIdx ~= numIdx then
                            if ptCache and type(ptCache[subIdx]) == "table" then
                                local subMain = tonumber(ptCache[subIdx].mainIndex or ptCache[subIdx].id or 0)
                                if subMain == numIdx then
                                    ptCache[subIdx] = nil
                                    _unindexCachePoint(resSid, subIdx)
                                end
                            end
                            if type(avp) == "table" and type(avp[subIdx]) == "table" then
                                local se = avp[subIdx]
                                local seMain = tonumber(se.mainIndex or (type(se.pointInfo) == "table" and (se.pointInfo.mainIndex or se.pointInfo.id)) or 0)
                                if seMain == numIdx then
                                    avp[subIdx] = nil
                                    UnindexViewPoint(subIdx, se)
                                end
                            end
                        end
                    end
                end
            end
        end
    end

    if type(mgr.aoiPointIdSet) == "table" then
        mgr.aoiPointIdSet[key] = nil
    end
    _recordLiveRemoval(resSid, key, prevPi, reason)
    MarkWorldCacheDirty(resSid, 1)
    return true
end

local function _reconcileSectorPoints(mgr, cx, cy, svLod, newIdSet, serverId, allowEmpty)
    if not mgr or type(newIdSet) ~= "table" then return 0 end
    cx = tonumber(cx)
    cy = tonumber(cy)
    if not cx or not cy or cx < 0 or cy < 0 or (cx == 0 and cy == 0) then return 0 end
    if (not allowEmpty) and next(newIdSet) == nil then return 0 end

    local sid = ResolveCacheServerId(serverId, mgr)
    if IsInstancedBattlefieldWorld(sid, mgr) then return 0 end
    local ptCache = GetServerCacheTables(sid, mgr)
    local tw = TileCountX or 1000
    local th = TileCountY or 1000
    local effLod = tonumber(svLod) or 0
    -- Safe 3-tile inner margin inside server AOI box (svLod=1: 35x50 -> 32x47, svLod=0: 23x18 -> 20x15)
    local innerHalfX = (effLod >= 1) and 32 or 20
    local innerHalfY = (effLod >= 1) and 47 or 15
    local minX = math.max(0, math.floor(cx - innerHalfX))
    local maxX = math.min(tw - 1, math.floor(cx + innerHalfX))
    local minY = math.max(0, math.floor(cy - innerHalfY))
    local maxY = math.min(th - 1, math.floor(cy + innerHalfY))
    local minBx = math.floor(minX / BUCKET_SIZE)
    local maxBx = math.floor(maxX / BUCKET_SIZE)
    local minBy = math.floor(minY / BUCKET_SIZE)
    local maxBy = math.floor(maxY / BUCKET_SIZE)

    local nowSec = os.time()
    local sessId = _G._MasterLiveSessionId
    local avp = mgr.allViewPoints
    local spatialGrid = _G._MasterSpatialGrid
    local cacheGrid = _G._MasterCacheGridByServer and _G._MasterCacheGridByServer[sid]
    local toPurge = {}
    local seenPurge = {}

    local function checkKey(k)
        local numK = tonumber(k)
        if not numK or numK <= 0 then return end
        local entry = (type(avp) == "table") and avp[numK] or nil
        local pi = (type(entry) == "table" and entry.pointInfo) or (ptCache and ptCache[numK]) or nil
        if type(pi) ~= "table" then return end
        local px, py = FastIndexToXY(numK)
        if px < minX or px > maxX or py < minY or py > maxY then return end
        local mainIdx = (type(entry) == "table" and tonumber(entry.mainIndex)) or tonumber(pi.mainIndex or pi.id) or numK
        if mainIdx <= 0 then mainIdx = numK end
        if newIdSet[numK] or newIdSet[mainIdx] then
            pi._liveSeenAt = nowSec
            pi._liveSessionId = sessId
            if type(entry) == "table" then
                entry._liveSeenAt = nowSec
                entry._liveSessionId = sessId
            end
            return
        end
        if mainIdx ~= numK then
            local mx, my = FastIndexToXY(mainIdx)
            if mx < minX or mx > maxX or my < minY or my > maxY then
                return
            end
        end
        if seenPurge[mainIdx] then return end
        local pt, bid = _extractPointMeta(pi)
        -- Purge missing dynamic entities: NPCs/monsters (4), RSS (7), radar (22), player HQs (6/400000), and all buildings at svLod=0
        local isDynamic = (pt == 4 or pt == 7 or pt == 22 or (pt == 6 and (bid == 400000 or effLod == 0)))
        if isDynamic then
            seenPurge[mainIdx] = true
            toPurge[#toPurge + 1] = mainIdx
        end
    end

    for bx = minBx, maxBx do
        for by = minBy, maxBy do
            local bKey = by * 4096 + bx
            local sb = spatialGrid and spatialGrid[bKey]
            if type(sb) == "table" then
                for k in pairs(sb) do
                    checkKey(k)
                end
            end
            local cb = cacheGrid and cacheGrid[bKey]
            if type(cb) == "table" then
                for k in pairs(cb) do
                    checkKey(k)
                end
            end
        end
    end

    for i = 1, #toPurge do
        _purgeWorldPoint(mgr, toPurge[i], sid, "aoi_reconcile")
    end
    return #toPurge
end

local function _reconcileSectorDeserts(mgr, cx, cy, svLod, newIdSet, serverId, allowEmpty)
    if not mgr or type(newIdSet) ~= "table" then return 0 end
    cx = tonumber(cx)
    cy = tonumber(cy)
    if not cx or not cy or cx < 0 or cy < 0 or (cx == 0 and cy == 0) then return 0 end
    if (not allowEmpty) and next(newIdSet) == nil then return 0 end

    local sid = ResolveCacheServerId(serverId, mgr)
    if IsInstancedBattlefieldWorld(sid, mgr) then return 0 end
    local _, desertCache = GetServerCacheTables(sid, mgr)
    local tw = TileCountX or 1000
    local th = TileCountY or 1000
    local effLod = tonumber(svLod) or 0
    local innerHalfX = (effLod >= 1) and 32 or 20
    local innerHalfY = (effLod >= 1) and 47 or 15
    local minX = math.max(0, math.floor(cx - innerHalfX))
    local maxX = math.min(tw - 1, math.floor(cx + innerHalfX))
    local minY = math.max(0, math.floor(cy - innerHalfY))
    local maxY = math.min(th - 1, math.floor(cy + innerHalfY))
    local minBx = math.floor(minX / BUCKET_SIZE)
    local maxBx = math.floor(maxX / BUCKET_SIZE)
    local minBy = math.floor(minY / BUCKET_SIZE)
    local maxBy = math.floor(maxY / BUCKET_SIZE)
    local spatialGrid = _G._MasterSpatialGrid
    local avp = mgr.allViewPoints
    local toPurge = {}

    for bx = minBx, maxBx do
        for by = minBy, maxBy do
            local sb = spatialGrid and spatialGrid[by * 4096 + bx]
            if type(sb) == "table" then
                for k, entry in pairs(sb) do
                    if type(entry) == "table" and entry.desertInfo ~= nil and entry.pointInfo == nil and not newIdSet[k] then
                        local px, py = FastIndexToXY(k)
                        if px >= minX and px <= maxX and py >= minY and py <= maxY then
                            toPurge[#toPurge + 1] = k
                        end
                    end
                end
            end
        end
    end

    for i = 1, #toPurge do
        local k = toPurge[i]
        local prevEntry = type(avp) == "table" and avp[k] or nil
        if type(mgr.RemoveDesertInfo) == "function" then
            pcall(mgr.RemoveDesertInfo, mgr, k)
        elseif type(mgr._origRemovePointInfo) == "function" then
            pcall(mgr._origRemovePointInfo, mgr, k, true, false)
        end
        if type(avp) == "table" then avp[k] = nil end
        UnindexViewPoint(k, prevEntry)
        if desertCache then desertCache[k] = nil end
        if type(mgr.aoiDesertIdSet) == "table" then mgr.aoiDesertIdSet[k] = nil end
    end
    return #toPurge
end

function _G.PurgeStaleWorldGhosts(serverId)
    local mgr = DataCenter and DataCenter.WorldPointManager
    local sid = ResolveCacheServerId(serverId, mgr)
    if IsInstancedBattlefieldWorld(sid, mgr) then return 0 end
    local ptCache = GetServerCacheTables(sid, mgr)
    local avp = mgr and mgr.allViewPoints or nil
    local hqs = {}
    local seenMain = {}

    local function collectHq(k, pi, entryMain)
        if type(pi) ~= "table" then return end
        local pt, bid, uid = _extractPointMeta(pi)
        if pt ~= 6 or bid ~= 400000 then return end
        local numK = tonumber(k)
        if not numK or numK <= 0 then return end
        local mainIdx = tonumber(entryMain or pi.mainIndex or pi.id or numK) or numK
        if mainIdx <= 0 then mainIdx = numK end
        if seenMain[mainIdx] then return end
        seenMain[mainIdx] = true
        local px, py = FastIndexToXY(mainIdx)
        local bi = pi.buildInfo
        local aoiVer = tonumber(pi.aoiVersion or 0) or 0
        local lhp = (type(bi) == "table" and (tonumber(bi.lastHpTime or 0) or 0)) or 0
        local seenAt = tonumber(pi._liveSeenAt or 0) or 0
        hqs[#hqs + 1] = {
            k = mainIdx,
            x = px,
            y = py,
            uid = uid,
            aoi = aoiVer,
            lhp = lhp,
            seenAt = seenAt,
        }
    end

    if type(avp) == "table" then
        for k, entry in pairs(avp) do
            if type(entry) == "table" and entry.pointInfo then
                collectHq(k, entry.pointInfo, entry.mainIndex)
            end
        end
    end
    if type(ptCache) == "table" then
        for k, pi in pairs(ptCache) do
            collectHq(k, pi, nil)
        end
    end

    table.sort(hqs, function(a, b)
        if a.seenAt ~= b.seenAt then return a.seenAt > b.seenAt end
        if a.aoi ~= b.aoi then return a.aoi > b.aoi end
        if a.lhp ~= b.lhp then return a.lhp > b.lhp end
        return a.k > b.k
    end)

    local keepUid = {}
    local occupied = {}
    local purgedDup = 0
    local purgedOverlap = 0
    local hqByUid = {}
    local hqByMain = {}

    for i = 1, #hqs do
        local h = hqs[i]
        local dropReason = nil
        if h.uid ~= "" and keepUid[h.uid] ~= nil then
            dropReason = "moved"
            purgedDup = purgedDup + 1
        else
            for dx = -1, 1 do
                for dy = -1, 1 do
                    local ck = (h.y + dy) * 2048 + (h.x + dx)
                    if occupied[ck] ~= nil then
                        dropReason = "clash_2x2"
                        break
                    end
                end
                if dropReason then break end
            end
            if dropReason then
                purgedOverlap = purgedOverlap + 1
            end
        end
        if dropReason then
            if mgr then
                _purgeWorldPoint(mgr, h.k, sid, dropReason)
            else
                if ptCache then ptCache[h.k] = nil end
                _unindexCachePoint(sid, h.k)
            end
        else
            if h.uid ~= "" then
                keepUid[h.uid] = h.k
                hqByUid[h.uid] = h.k
            end
            hqByMain[h.k] = h.uid
            occupied[h.y * 2048 + h.x] = h.k
        end
    end

    _G._MasterHqByOwnerUid[sid] = hqByUid
    _G._MasterHqByMainIdx[sid] = hqByMain
    if purgedDup > 0 or purgedOverlap > 0 then
        _G._MasterWorldCacheEpoch = (os.time() * 1000) + math.random(100, 999)
        MarkWorldCacheDirty(sid, purgedDup + purgedOverlap)
    end
    return {
        purgedDup = purgedDup,
        purgedOverlap = purgedOverlap,
        remainingHqs = #hqs - purgedDup - purgedOverlap,
    }
end

function _G.RestoreWorldMapCache(serverId)
    local mgr = DataCenter and DataCenter.WorldPointManager
    if not mgr then return end
    local sid = ResolveCacheServerId(serverId, mgr)
    if IsInstancedBattlefieldWorld(sid, mgr) then
        if type(_G._PersistentWorldPointCacheByServer) == "table" then _G._PersistentWorldPointCacheByServer[sid] = nil end
        if type(_G._PersistentDesertCacheByServer) == "table" then _G._PersistentDesertCacheByServer[sid] = nil end
        if type(_G._MasterHqByOwnerUid) == "table" then _G._MasterHqByOwnerUid[sid] = nil end
        if type(_G._MasterHqByMainIdx) == "table" then _G._MasterHqByMainIdx[sid] = nil end
        if type(_G._MasterCacheGridByServer) == "table" then _G._MasterCacheGridByServer[sid] = nil end
        mgr.allViewPoints = mgr.allViewPoints or {}
        SyncSpatialGridIfReplaced(mgr)
        mgr._masterRestoredAllViewRef = mgr.allViewPoints
        return
    end
    local ptCache, desertCache = GetServerCacheTables(sid, mgr)
    -- Never auto-load stale hours-old disk cache into WorldPointManager; restore ONLY live-session in-memory points.
    if next(ptCache) == nil and next(desertCache) == nil then
        mgr.allViewPoints = mgr.allViewPoints or {}
        SyncSpatialGridIfReplaced(mgr)
        mgr._masterRestoredAllViewRef = mgr.allViewPoints
        return
    end
    mgr.allViewPoints = mgr.allViewPoints or {}
    SyncSpatialGridIfReplaced(mgr)

    local function _restorePointEntry(k, pi)
        local entry = mgr.allViewPoints[k]
        local pType = (type(pi) == "table" and (pi.pointType or pi.PointType)) or 0
        local px, py = FastIndexToXY(k)
        if not entry then
            entry = {
                pointIndex = k,
                mainIndex = (type(pi) == "table" and (pi.mainIndex or pi.id)) or k,
                pointType = pType,
                pointInfo = pi,
                _px = px,
                _py = py,
            }
            mgr.allViewPoints[k] = entry
        else
            entry.pointInfo = pi
            entry._px = px
            entry._py = py
            if entry.pointType == nil or entry.pointType == 0 then entry.pointType = pType end
            if entry.mainIndex == nil then entry.mainIndex = k end
        end
        IndexViewPoint(mgr, k, entry, true)
    end

    local function _restoreDesertEntry(k, di)
        local entry = mgr.allViewPoints[k]
        local px, py = FastIndexToXY(k)
        if not entry then
            entry = {
                pointIndex = k,
                mainIndex = k,
                desertInfo = di,
                _px = px,
                _py = py,
            }
            mgr.allViewPoints[k] = entry
        else
            entry.desertInfo = di
            entry._px = px
            entry._py = py
        end
        IndexViewPoint(mgr, k, entry, true)
    end

    local tmInst = TimerManager and TimerManager.GetInstance and TimerManager:GetInstance() or nil
    local hasLargeCache = false
    if tmInst and tmInst.DelayInvoke and type(ptCache) == "table" then
        local probeCnt = 0
        for _ in pairs(ptCache) do
            probeCnt = probeCnt + 1
            if probeCnt > 2500 then
                hasLargeCache = true
                break
            end
        end
    end

    if not hasLargeCache then
        for k, pi in pairs(ptCache or {}) do
            _restorePointEntry(k, pi)
        end
        for k, di in pairs(desertCache or {}) do
            _restoreDesertEntry(k, di)
        end
        mgr._masterRestoredAllViewRef = mgr.allViewPoints
        return
    end

    -- Viewport-first (<1ms) synchronous restore + time-sliced background outer restore to eliminate HQ -> World transition lag
    local camX, camY = 500, 500
    local ws = SceneManager and SceneManager.World
    if _G._lastValidCamX and _G._lastValidCamY then
        camX, camY = _G._lastValidCamX, _G._lastValidCamY
    else
        local p = LuaEntry and LuaEntry.Player
        local bm = DataCenter and DataCenter.BuildManager
        local myHqIdx = (p and p.cityPointIndex) or (bm and bm.CityPointIndex) or 0
        if myHqIdx and myHqIdx > 0 then
            camX, camY = FastIndexToXY(myHqIdx)
        end
    end
    for k, pi in pairs(ptCache or {}) do
        local px, py = FastIndexToXY(k)
        if math.abs(px - camX) <= 165 and math.abs(py - camY) <= 165 then
            _restorePointEntry(k, pi)
        end
    end
    mgr._masterRestoredAllViewRef = mgr.allViewPoints

    local restoreTok = (_G._MasterAsyncRestoreToken or 0) + 1
    _G._MasterAsyncRestoreToken = restoreTok
    local targetVpRef = mgr.allViewPoints
    local nextPtK, nextPtV = next(ptCache or {}, nil)
    local nextDesK, nextDesV = next(desertCache or {}, nil)

    local function _restoreSlice()
        if _G._MasterAsyncRestoreToken ~= restoreTok then return end
        local curMgr = DataCenter and DataCenter.WorldPointManager
        if not curMgr or curMgr.allViewPoints ~= targetVpRef then return end
        local startClk = os.clock()
        local n = 0
        while nextPtK ~= nil do
            local ck, cv = nextPtK, nextPtV
            local okN, nk, nv = pcall(next, ptCache, ck)
            if okN then nextPtK, nextPtV = nk, nv else nextPtK, nextPtV = nil, nil end
            if targetVpRef[ck] == nil or targetVpRef[ck].pointInfo == nil then
                _restorePointEntry(ck, cv)
            end
            n = n + 1
            if nextPtK ~= nil and (n % 64 == 0) and (os.clock() - startClk) >= 0.0018 then
                tmInst:DelayInvoke(_restoreSlice, 0.025)
                return
            end
        end
        while nextDesK ~= nil do
            local ck, cv = nextDesK, nextDesV
            local okN, nk, nv = pcall(next, desertCache, ck)
            if okN then nextDesK, nextDesV = nk, nv else nextDesK, nextDesV = nil, nil end
            if targetVpRef[ck] == nil or targetVpRef[ck].desertInfo == nil then
                _restoreDesertEntry(ck, cv)
            end
            n = n + 1
            if nextDesK ~= nil and (n % 64 == 0) and (os.clock() - startClk) >= 0.0018 then
                tmInst:DelayInvoke(_restoreSlice, 0.025)
                return
            end
        end
        _G._ForceStreamRescan = true
        pcall(_G.RefreshMasterOverlayUI)
    end
    tmInst:DelayInvoke(_restoreSlice, 0.03)
end

_G._MasterToggles = _G._MasterToggles or {
    masterEnabled = true,  -- [F1] Master World Map Overhaul ON/OFF
    showZombies   = true,  -- [F2] Show/Hide Wandering Zombies (mi.type <= 2)
    showResources = true,  -- [F3] Show/Hide Resource Nodes (pType == 7)
    showBoomers   = true,  -- [F4] Show/Hide Boomers & Bosses (mi.type >= 3)
    showHQs       = true,  -- [F5] Show/Hide Player HQs & Buildings (pType == 6)
    showOverlay   = true,  -- [Home] Show/Hide Top-Center HUD Overlay
    warSmooth     = "auto", -- [F7] Zero-Lag Cross-State Battle Optimizer ("auto" / "max" / "off")
}
if _G._MasterToggles.warSmooth == nil or _G._MasterToggles.warSmooth == true then
    _G._MasterToggles.warSmooth = "auto"
elseif _G._MasterToggles.warSmooth == false then
    _G._MasterToggles.warSmooth = "off"
end

local function GetMonsterCategory(entry)
    if type(entry) ~= "table" then return "ZOMBIE" end
    local cat = entry._monsterCat
    if cat then return cat end
    local pi = entry.pointInfo
    local mi = (pi and (pi.monsterInfo or pi._parsedExtra)) or entry._parsedExtra
    if not mi and pi and pi.extraInfo and PBController and PBController.ParsePbFromBytes then
        local ok, parsed = pcall(PBController.ParsePbFromBytes, pi.extraInfo, "protobuf.WorldPointMonster")
        if ok and parsed then
            mi = parsed
            pi._parsedExtra = parsed
            entry._parsedExtra = parsed
        end
    end
    if mi and mi.type then
        if mi.type == 3 then
            cat = "BOOMER"
        elseif mi.type > 3 then
            cat = "BOSS"
        else
            cat = "ZOMBIE"
        end
        entry._monsterCat = cat
        return cat
    end
    return "ZOMBIE"
end

local function _overlayBadge(val)
    return val and "<color=#4ADE80>ON</color>" or "<color=#F87171>OFF</color>"
end

local function _hzConfigureOverlayScaler(cGo)
    if not (cGo and not IsNull(cGo) and CS and CS.UnityEngine and CS.UnityEngine.UI and CS.UnityEngine.UI.CanvasScaler) then return end
    pcall(function()
        local scaler = cGo:GetComponent(typeof(CS.UnityEngine.UI.CanvasScaler))
        if not scaler or IsNull(scaler) then
            scaler = cGo:AddComponent(typeof(CS.UnityEngine.UI.CanvasScaler))
        end
        if CS.UnityEngine.UI.CanvasScaler.ScaleMode and CS.UnityEngine.UI.CanvasScaler.ScaleMode.ConstantPixelSize ~= nil then
            scaler.uiScaleMode = CS.UnityEngine.UI.CanvasScaler.ScaleMode.ConstantPixelSize
        end
        local customScale = _G._GTAMenuState and tonumber(_G._GTAMenuState.uiScale)
        if customScale and customScale >= 0.70 and customScale <= 1.25 then
            scaler.scaleFactor = customScale
        else
            local sh = (CS.UnityEngine.Screen and CS.UnityEngine.Screen.height) or 1080
            scaler.scaleFactor = math.max(0.78, math.min(0.95, sh / 1440.0))
        end
    end)
end

local function _hzEnsureOverlayCanvasParent()
    -- Always prefer our dedicated ScreenSpaceOverlay Canvas (with its own GraphicRaycaster at sortingOrder=32700)
    -- because the game's UIContainer/TopCanvas has NO GraphicRaycaster (blocking all clicks) and uses ScreenSpaceCamera.
    -- Fall back to um.m_topCanvas only in mock/unit-test environments where CS.UnityEngine.Canvas is absent.
    local um = UIManager and UIManager:GetInstance()
    if not (CS and CS.UnityEngine and CS.UnityEngine.GameObject and CS.UnityEngine.Canvas) then
        if um and um.m_topCanvas and not IsNull(um.m_topCanvas) then
            return um.m_topCanvas, (um.m_topCanvas.gameObject and um.m_topCanvas.gameObject.layer or 5), um
        end
        return nil, 5, um
    end
    local existingGo = _G._HeinZOverlayCanvasGo
    if existingGo and not IsNull(existingGo) then
        _hzConfigureOverlayScaler(existingGo)
        local rt = existingGo:GetComponent(typeof(CS.UnityEngine.RectTransform))
        if rt and not IsNull(rt) then
            return rt, existingGo.layer or 5, um
        end
    end
    local found = CS.UnityEngine.GameObject.Find and CS.UnityEngine.GameObject.Find("HeinZOverlayCanvas")
    if found and not IsNull(found) then
        _G._HeinZOverlayCanvasGo = found
        _hzConfigureOverlayScaler(found)
        local rt = found:GetComponent(typeof(CS.UnityEngine.RectTransform))
        if rt and not IsNull(rt) then return rt, found.layer or 5, um end
    end
    local cGo = CS.UnityEngine.GameObject("HeinZOverlayCanvas")
    cGo.layer = 5
    local rt = cGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
    local canvas = cGo:AddComponent(typeof(CS.UnityEngine.Canvas))
    if CS.UnityEngine.RenderMode and CS.UnityEngine.RenderMode.ScreenSpaceOverlay ~= nil then
        canvas.renderMode = CS.UnityEngine.RenderMode.ScreenSpaceOverlay
    end
    canvas.sortingOrder = 32700
    _hzConfigureOverlayScaler(cGo)
    if CS.UnityEngine.UI and CS.UnityEngine.UI.GraphicRaycaster then
        pcall(function() cGo:AddComponent(typeof(CS.UnityEngine.UI.GraphicRaycaster)) end)
    end
    if CS.UnityEngine.Object and CS.UnityEngine.Object.DontDestroyOnLoad then
        pcall(CS.UnityEngine.Object.DontDestroyOnLoad, cGo)
    end
    _G._HeinZOverlayCanvasGo = cGo
    return rt, 5, um
end

function _G.RefreshMasterOverlayUI()
    local parentRect, uiLayer, um = _hzEnsureOverlayCanvasParent()
    if not parentRect or IsNull(parentRect) then return end

    local barGo = _G._MasterOverlayBarGo
    local tmp = _G._MasterOverlayTmp
    local justCreatedBar = false
    if not barGo or IsNull(barGo) or not tmp or IsNull(tmp) then
        local existing = parentRect:Find("LastZMasterOverlayBar")
        if existing and not IsNull(existing) then
            CS.UnityEngine.Object.Destroy(existing.gameObject)
        end

        barGo = CS.UnityEngine.GameObject("LastZMasterOverlayBar")
        barGo.layer = uiLayer
        local barRect = barGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
        barGo.transform:SetParent(parentRect, false)
        barRect.anchorMin = CS.UnityEngine.Vector2(0.5, 1.0)
        barRect.anchorMax = CS.UnityEngine.Vector2(0.5, 1.0)
        barRect.pivot = CS.UnityEngine.Vector2(0.5, 1.0)
        barRect.anchoredPosition = CS.UnityEngine.Vector2(0, -6)
        barRect.sizeDelta = CS.UnityEngine.Vector2(880, 26)

        local bgImg = barGo:AddComponent(typeof(CS.UnityEngine.UI.Image))
        bgImg.color = CS.UnityEngine.Color(0.05, 0.07, 0.11, 0.86)
        bgImg.raycastTarget = true
        if CS.UnityEngine.UI and CS.UnityEngine.UI.Button then
            local okBtn, barBtn = pcall(function() return barGo:AddComponent(typeof(CS.UnityEngine.UI.Button)) end)
            if okBtn and barBtn and barBtn.onClick then
                barBtn.targetGraphic = bgImg
                barBtn.onClick:AddListener(function()
                    if _G.ToggleGTAMenu then pcall(_G.ToggleGTAMenu) end
                end)
            end
        end

        local txtGo = CS.UnityEngine.GameObject("OverlayText")
        txtGo.layer = uiLayer
        local txtRect = txtGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
        txtGo.transform:SetParent(barGo.transform, false)
        txtRect.anchorMin = CS.UnityEngine.Vector2.zero
        txtRect.anchorMax = CS.UnityEngine.Vector2.one
        txtRect.offsetMin = CS.UnityEngine.Vector2(8, 0)
        txtRect.offsetMax = CS.UnityEngine.Vector2(-8, 0)

        tmp = txtGo:AddComponent(typeof(CS.TMPro.TextMeshProUGUI))
        local tmps = um and um.container and um.container:GetComponentsInChildren(typeof(CS.TMPro.TextMeshProUGUI), true)
        if tmps and tmps.Length > 0 and tmps[0].font then
            tmp.font = tmps[0].font
        end
        tmp.fontSize = 12.5
        tmp.alignment = CS.TMPro.TextAlignmentOptions.Center
        tmp.raycastTarget = false
        tmp.enableWordWrapping = false

        _G._MasterOverlayBarGo = barGo
        _G._MasterOverlayTmp = tmp
        _G._MasterLastOverlayText = nil
        justCreatedBar = true
    end

    local t = _G._MasterToggles
    local showBar = (t.showOverlay ~= false)
    local wasVisible = barGo.activeSelf
    if wasVisible ~= showBar then
        barGo:SetActive(showBar)
    end
    if not showBar then return end

    local curSceneId = SceneManager and SceneManager.CurrSceneID
    local curParent = (barGo.transform and barGo.transform.parent) or parentRect
    local curChildCount = (curParent and curParent.childCount) or (parentRect and parentRect.childCount) or nil
    local isNotLastSibling = false
    if curChildCount ~= nil and barGo.transform and type(barGo.transform.GetSiblingIndex) == "function" then
        local okSib, sibIdx = pcall(barGo.transform.GetSiblingIndex, barGo.transform)
        if okSib and type(sibIdx) == "number" and sibIdx < (curChildCount - 1) then
            isNotLastSibling = true
        end
    end
    if justCreatedBar
        or (not wasVisible)
        or _G._MasterOverlayLastSceneId ~= curSceneId
        or (curChildCount ~= nil and _G._MasterOverlayLastChildCount ~= curChildCount)
        or isNotLastSibling
    then
        barGo.transform:SetAsLastSibling()
        _G._MasterOverlayLastSceneId = curSceneId
        _G._MasterOverlayLastChildCount = curChildCount
    end
    local fls = _G._FullMapLoadState or {}
    local mgr = DataCenter and DataCenter.WorldPointManager
    if mgr then
        SyncSpatialGridIfReplaced(mgr)
        _syncMasterObjCount(mgr)
    end
    local ptCount = _G._MasterViewPointCount or 0
    local objCount = tonumber(_G._MasterObjCount or 0) or 0
    local loadBadge
    if fls.active and (not fls.silentRefresh) and (fls.total or 0) > 0 then
        local pct = math.min(100, math.floor(((fls.done or 0) * 100) / fls.total))
        loadBadge = string.format("<color=#FBBF24>%d%% (%d/%d)</color>", pct, fls.done or 0, fls.total)
    elseif ptCount > 0 then
        if mgr and mgr.isInit == true then
            loadBadge = string.format("<color=#4ADE80>%.1fk pts / %d obj</color>", ptCount / 1000.0, objCount)
        else
            loadBadge = string.format("<color=#4ADE80>%.1fk pts (Cached)</color>", ptCount / 1000.0)
        end
    else
        loadBadge = "<color=#94A3B8>Idle</color>"
    end
    local barRect = barGo:GetComponent(typeof(CS.UnityEngine.RectTransform))
    if barRect and not IsNull(barRect) then
        local scrW = (CS and CS.UnityEngine and CS.UnityEngine.Screen and CS.UnityEngine.Screen.width) or 1920
        local sf = (_G._GTAMenuState and tonumber(_G._GTAMenuState.uiScale)) or 0.92
        if sf <= 0.1 then sf = 0.92 end
        local effW = scrW / sf
        local targetW = math.max(480, math.min(1040, math.floor(effW - 260)))
        if math.abs(barRect.sizeDelta.x - targetW) >= 8 or barRect.sizeDelta.y ~= 28 then
            barRect.sizeDelta = CS.UnityEngine.Vector2(targetW, 28)
        end
    end
    local warMode = tostring(t.warSmooth == true and "auto" or (t.warSmooth == false and "off" or (t.warSmooth or "auto")))
    local warBadge
    if warMode == "off" then
        warBadge = "<color=#F87171>OFF</color>"
    elseif warMode == "max" then
        warBadge = "<color=#FBBF24>MAX LOCK</color>"
    else
        local ct = tonumber(_G._MasterCombatTier) or 0
        if ct >= 2 then
            warBadge = "<color=#FBBF24>MAX</color>"
        elseif ct == 1 then
            warBadge = "<color=#38BDF8>WAR</color>"
        else
            warBadge = "<color=#4ADE80>AUTO</color>"
        end
    end
    local newText = string.format(
        "<b><color=#38BDF8>LAST Z PC</color></b> | <b>[F1]</b> %s <b>[F2]Z:</b>%s <b>[F3]R:</b>%s <b>[F4]B:</b>%s <b>[F5]HQ:</b>%s | <b>[F6]</b> %s | <b>[F7]Smooth:</b> %s | <color=#FBBF24>[F8]Menu</color>",
        _overlayBadge(t.masterEnabled),
        _overlayBadge(t.showZombies),
        _overlayBadge(t.showResources),
        _overlayBadge(t.showBoomers),
        _overlayBadge(t.showHQs),
        loadBadge,
        warBadge
    )
    if _G._MasterLastOverlayText ~= newText then
        tmp.text = newText
        _G._MasterLastOverlayText = newText
    end
end

-- =============================================================================
-- GTA 5-STYLE UNITY CANVAS POP-UP MENU + ACCURATE SNAP CAMERA + STATE HQ SEARCH
-- =============================================================================
_G._GTAMenuState = _G._GTAMenuState or {
    open = false,
    tab = "scout",        -- "scout" | "rss" | "qol" | "ui"
    alpha = 0.90,         -- CanvasGroup transparency (0.25 .. 1.00)
    uiScale = 0.92,       -- Overlay CanvasScaler scaleFactor (0.75 .. 1.15)
    stateInput = "",
    activeServerId = 0,
    searchQuery = "",
    minHqLv = 0,
    shieldFilter = "all", -- "all" | "open" | "shielded"
    sortMode = "hq",      -- "hq" | "name"
    hqList = {},
    filtered = {},
    page = 1,
    pageSize = 6,
    rssType = "Food",     -- "Food" | "Wood" | "Electricity" | "Zent" | "Diamonds"
    rssLevel = 8,         -- 1 .. 10
    rssForm = 0,          -- 0 = AUTO, 1..4 = F1..F4
    rssPreview = "Pick resource, level & formation, then Find or Gather.",
    statusText = "Ready. Drag blue header to move | [INS / F8]",
    loadingState = false,
    loadingSid = 0,
    isTyping = false,
}
-- Ensure newly added state keys exist on hot-reload
if _G._GTAMenuState.tab == "search" or _G._GTAMenuState.tab == "map" then _G._GTAMenuState.tab = "scout" end
if _G._GTAMenuState.tab == "quick" then _G._GTAMenuState.tab = "qol" end
if _G._GTAMenuState.pageSize ~= 6 then _G._GTAMenuState.pageSize = 6 end
if _G._GTAMenuState.minHqLv == nil then _G._GTAMenuState.minHqLv = 0 end
if _G._GTAMenuState.shieldFilter == nil then _G._GTAMenuState.shieldFilter = "all" end
if _G._GTAMenuState.sortMode == nil then _G._GTAMenuState.sortMode = "hq" end
if _G._GTAMenuState.rssType == nil then _G._GTAMenuState.rssType = "Food" end
if _G._GTAMenuState.rssLevel == nil then _G._GTAMenuState.rssLevel = 8 end
if _G._GTAMenuState.rssForm == nil then _G._GTAMenuState.rssForm = 0 end
if _G._GTAMenuState.rssPreview == nil then _G._GTAMenuState.rssPreview = "Pick resource, level & formation, then Find or Gather." end
if _G._GTAMenuState.uiScale == nil then _G._GTAMenuState.uiScale = 0.92 end

local function _gtaIsValidWorldPos(v)
    if v == nil then return false end
    local okV, vx, vy, vz = pcall(function() return v.x, v.y, v.z end)
    if not okV then return false end
    return ((tonumber(vx) or 0) ~= 0 or (tonumber(vz) or 0) ~= 0)
end

-- Official tile-to-3D-world converter + safe camera snap (never passes raw (tx,ty,0) into X-Z plane)
function _G.HeinZSnapCameraToTile(tx, ty, targetSid)
    tx = math.floor(tonumber(tx) or 0)
    ty = math.floor(tonumber(ty) or 0)
    local srv = math.floor(tonumber(targetSid) or 0)
    local sidArg = (srv > 0) and srv or nil

    if SceneManager and SceneManager.IsInWorld and not SceneManager:IsInWorld() then
        local inPve = (LWBattleManager and LWBattleManager.isInBattle) or false
        if not inPve and type(SceneManager.ChangeToWorld) == "function" then
            pcall(SceneManager.ChangeToWorld)
        end
    end

    local worldType = ForceChangeScene and ForceChangeScene.World or nil
    local worldPos = nil
    if SceneUtils then
        if not worldPos and type(SceneUtils.TileXYToWorld) == "function" then
            local okW, wp = pcall(SceneUtils.TileXYToWorld, tx, ty, worldType)
            if okW and _gtaIsValidWorldPos(wp) then worldPos = wp end
        end
        if not worldPos and type(SceneUtils.TileXYToIndex) == "function" and type(SceneUtils.TileIndexToWorld) == "function" then
            local okI, idx = pcall(SceneUtils.TileXYToIndex, tx, ty, worldType)
            if okI and tonumber(idx) and tonumber(idx) > 0 then
                local okW, wp = pcall(SceneUtils.TileIndexToWorld, idx, worldType)
                if okW and _gtaIsValidWorldPos(wp) then worldPos = wp end
            end
        end
    end
    if not worldPos and TileCoordWorld then
        if type(TileCoordWorld.TileXYToWorld) == "function" then
            local okW, wp = pcall(TileCoordWorld.TileXYToWorld, tx, ty)
            if okW and _gtaIsValidWorldPos(wp) then worldPos = wp end
        end
        if not worldPos and type(TileCoordWorld.TileXYToIndex) == "function" and type(TileCoordWorld.TileIndexToWorld) == "function" then
            local okI, idx = pcall(TileCoordWorld.TileXYToIndex, tx, ty)
            if okI and tonumber(idx) and tonumber(idx) > 0 then
                local okW, wp = pcall(TileCoordWorld.TileIndexToWorld, idx)
                if okW and _gtaIsValidWorldPos(wp) then worldPos = wp end
            end
        end
    end
    if not worldPos then
        local w0 = SceneManager and SceneManager.World
        if w0 and type(w0.TileXYToWorld) == "function" then
            local okW, wp = pcall(function() return w0:TileXYToWorld(tx, ty) end)
            if okW and _gtaIsValidWorldPos(wp) then worldPos = wp end
        end
    end

    local jumped = false
    if worldPos and GoToUtil and type(GoToUtil.GotoWorldPos) == "function" then
        local okG = pcall(GoToUtil.GotoWorldPos, worldPos, true, nil, nil, sidArg)
        if okG then jumped = true end
    end
    if not jumped and worldPos then
        local w = SceneManager and SceneManager.World
        if w then
            if type(w.AutoLookat) == "function" then
                local okA = pcall(function() w:AutoLookat(worldPos) end)
                if okA then jumped = true end
            end
            if not jumped and type(w.Lookat) == "function" then
                local okL = pcall(function() w:Lookat(worldPos) end)
                if okL then jumped = true end
            end
        end
    end
    local wpm = DataCenter and DataCenter.WorldPointManager
    if wpm and type(wpm.DoSendViewRequest) == "function" then
        local showSid = (type(wpm.GetShowServerId) == "function" and tonumber(wpm:GetShowServerId() or 0)) or tonumber(wpm.aoiServerId or 0) or 0
        if sidArg == nil or showSid <= 0 or showSid == sidArg then
            pcall(function() wpm:DoSendViewRequest(tx, ty, 1, sidArg or (showSid > 0 and showSid or nil)) end)
        end
    end
    return jumped
end

local function _hzFmtCompact(n)
    n = tonumber(n) or 0
    if n >= 1000000000 then return string.format("%.2fB", n / 1000000000)
    elseif n >= 1000000 then return string.format("%.1fM", n / 1000000)
    elseif n >= 1000 then return string.format("%.0fK", n / 1000)
    else return tostring(math.floor(n)) end
end

local function _hzGetMyBestFormationStats()
    local bestPow, bestCamp, bestIdx = 0, 0, 1
    pcall(function()
        local af = DataCenter and DataCenter.ArmyFormationDataManager
        local list = af and (af.ArmyFormationList or (af.GetArmyFormationList and af:GetArmyFormationList())) or nil
        if type(list) == "table" then
            for _, f in pairs(list) do
                if type(f) == "table" then
                    local pw = tonumber(f.power or f.battlePower or f.totalPower or 0) or 0
                    if pw <= 0 and f.GetPower then pw = tonumber(f:GetPower() or 0) or 0 end
                    if pw <= 0 and f.GetTotalPower then pw = tonumber(f:GetTotalPower() or 0) or 0 end
                    if pw > bestPow then
                        bestPow = pw
                        bestIdx = tonumber(f.index or f.formationIndex or 1) or 1
                        local hc = f.heroes or f.heroList
                        if type(hc) == "table" then
                            local cc = {}
                            for _, h in pairs(hc) do
                                local c = tonumber(type(h) == "table" and (h.camp or h.faction) or 0) or 0
                                if c >= 1 and c <= 3 then cc[c] = (cc[c] or 0) + 1 end
                            end
                            local topC, topN = 0, 0
                            for c, cnt in pairs(cc) do if cnt > topN then topN = cnt; topC = c end end
                            bestCamp = topC
                        end
                    end
                end
            end
        end
        if bestPow <= 0 then
            local am = DataCenter and DataCenter.ArenaManager
            if am and type(am.selfInfo) == "table" then
                bestPow = tonumber(am.selfInfo.power or 0) or 0
            end
        end
        -- Check own UID in ArenaManager.rankList / AllianceMemberDataManager.allianceMembers
        local p = LuaEntry and LuaEntry.Player
        local myUid = (p and p.GetUid) and tostring(p:GetUid() or "") or ""
        if bestPow <= 0 and myUid ~= "" and myUid ~= "0" then
            local am = DataCenter and DataCenter.ArenaManager
            if am and type(am.rankList) == "table" then
                for _, item in pairs(am.rankList) do
                    if type(item) == "table" and tostring(item.uid or "") == myUid then
                        local ap = tonumber(item.power or item.arenaPower or 0) or 0
                        if ap > bestPow then bestPow = ap end
                    end
                end
            end
            local amd = DataCenter and DataCenter.AllianceMemberDataManager
            if bestPow <= 0 and amd and type(amd.allianceMembers) == "table" then
                for _, m in pairs(amd.allianceMembers) do
                    if type(m) == "table" and tostring(m.uid or "") == myUid then
                        local ap = tonumber(m.arenaPower or 0) or 0
                        if ap > bestPow then bestPow = ap end
                    end
                end
            end
        end
        -- Reliable apples-to-apples fallback: own Total Power * 0.45 formation proxy
        if bestPow <= 0 and p and p.GetPower then
            local okP, totP = pcall(function() return p:GetPower() end)
            totP = okP and (tonumber(totP) or 0) or 0
            if totP > 0 then
                bestPow = math.floor(totP * 0.45)
            end
        end
    end)
    return bestPow, bestCamp, bestIdx
end

-- Estimate Win % and Troops Lost % comparing our strongest formation against target Arena/Scout power + faction counter
function _G.HeinZEstimateBattle(enemyPow, enemyCamp, myPowOpt, myCampOpt)
    local ep = tonumber(enemyPow) or 0
    if ep <= 0 then return nil, nil end
    local mp, mc = tonumber(myPowOpt) or 0, tonumber(myCampOpt) or 0
    if mp <= 0 then mp, mc = _hzGetMyBestFormationStats() end
    if mp <= 0 then return nil, nil end
    local mult = 1.0
    local ec = tonumber(enemyCamp) or 0
    -- Faction counter ring: 1 (Blood Rose) > 2 (Wings of Dawn) > 3 (Guard of Order) > 1
    if mc >= 1 and mc <= 3 and ec >= 1 and ec <= 3 and mc ~= ec then
        if (mc == 1 and ec == 2) or (mc == 2 and ec == 3) or (mc == 3 and ec == 1) then
            mult = 1.10
        else
            mult = 0.90
        end
    end
    local ratio = (mp * mult) / math.max(1, ep)
    -- Smooth logistic win probability centered at ratio=1.0
    local winPct = math.floor((100.0 / (1.0 + math.exp(-5.0 * (ratio - 1.0)))) + 0.5)
    winPct = math.max(1, math.min(99, winPct))
    -- Estimated troop loss % (scales smoothly downward when you overpower the target)
    local inv = 1.0 / math.max(0.15, ratio)
    local lossPct = math.floor(((inv ^ 1.35) * 32.0) + 0.5)
    lossPct = math.max(1, math.min(95, lossPct))
    return winPct, lossPct
end

-- Passive SFSNetwork.HandleMessage hook (idempotent pass-through) to capture al.rank rosters for ANY state (e.g. S694, S702)
_G._HeinZAlRankIntel = _G._HeinZAlRankIntel or {}
_G._HeinZAlRankFetchedAt = _G._HeinZAlRankFetchedAt or {}

local function _hzEnsureSfsAlRankHook()
    if _G._HeinZSfsAlRankHooked then return end
    if SFSNetwork and type(SFSNetwork.HandleMessage) == "function" then
        local origHandle = SFSNetwork.HandleMessage
        _G._HeinZOrigSfsHandleMessage = origHandle
        _G._HeinZSfsAlRankHooked = true
        SFSNetwork.HandleMessage = function(cmd, payload, ...)
            if tostring(cmd) == "al.rank" and type(payload) == "table" then
                pcall(function()
                    local list = payload.list
                    if type(list) == "table" then
                        local aidStr = tostring(payload.allianceId or "")
                        local srvHint = tonumber(payload.serverId or (_G._GTAMenuState and _G._GTAMenuState.activeServerId) or 0) or 0
                        local intelTbl = _G._HeinZAlRankIntel
                        for _, m in pairs(list) do
                            if type(m) == "table" and m.uid then
                                local u = tostring(m.uid)
                                if u ~= "" and u ~= "0" then
                                    local prev = intelTbl[u] or {}
                                    local pw = tonumber(m.power or 0) or 0
                                    local ap = tonumber(m.arenaPower or 0) or 0
                                    local kl = tonumber(m.armyKill or m.kill or 0) or 0
                                    local msrv = tonumber(m.curServerId or m.serverId or srvHint or 0) or 0
                                    intelTbl[u] = {
                                        uid = u,
                                        name = (m.name and tostring(m.name) ~= "") and tostring(m.name) or (prev.name or ""),
                                        abbr = (m.abbr and tostring(m.abbr) ~= "") and tostring(m.abbr) or (prev.abbr or ""),
                                        allianceId = aidStr ~= "" and aidStr or (prev.allianceId or ""),
                                        serverId = msrv > 0 and msrv or (prev.serverId or 0),
                                        power = pw > (prev.power or 0) and pw or (prev.power or 0),
                                        arenaPower = ap > (prev.arenaPower or 0) and ap or (prev.arenaPower or 0),
                                        armyKill = kl > (prev.armyKill or 0) and kl or (prev.armyKill or 0),
                                    }
                                end
                            end
                        end
                    end
                end)
            end
            return origHandle(cmd, payload, ...)
        end
    end
end

-- Build live zero-scout Arena Power + Cross Arena + Alliance Member + al.rank + Scout Mail Intel map keyed by UID
function _G.HeinZBuildArenaIntelMap(flushToDisk)
    _hzEnsureSfsAlRankHook()
    local intel = {}
    local function ensure(uid)
        local u = tostring(uid or "")
        if u == "" or u == "0" then return nil end
        if not intel[u] then intel[u] = { uid = u, arenaPower = 0, crossArenaPower = 0, totalPower = 0, camp = 0, name = "", abbr = "", serverId = 0, scoutRss = nil, scoutPower = 0 } end
        return intel[u]
    end
    local function readCampFromArmy(army)
        if type(army) ~= "table" or type(army.heroes) ~= "table" then return 0 end
        local cc = {}
        for _, h in pairs(army.heroes) do
            local c = tonumber(type(h) == "table" and (h.camp or h.faction) or 0) or 0
            if c >= 1 and c <= 3 then cc[c] = (cc[c] or 0) + 1 end
        end
        local topC, topN = 0, 0
        for c, n in pairs(cc) do if n > topN then topN = n; topC = c end end
        return topC
    end
    local dc = DataCenter
    if dc then
        local function ingestArena(mgr, isCross)
            if type(mgr) ~= "table" then return end
            for _, listKey in ipairs({ "rankList", "challengeList", "opponents", "targetList", "matchList" }) do
                local tbl = mgr[listKey]
                if type(tbl) == "table" then
                    for _, row in pairs(tbl) do
                        if type(row) == "table" and row.uid then
                            local rec = ensure(row.uid)
                            if rec then
                                local pw = tonumber(row.power or 0) or 0
                                if isCross then
                                    if pw > rec.crossArenaPower then rec.crossArenaPower = pw end
                                else
                                    if pw > rec.arenaPower then rec.arenaPower = pw end
                                end
                                if row.name and tostring(row.name) ~= "" then rec.name = tostring(row.name) end
                                if row.abbr and tostring(row.abbr) ~= "" then rec.abbr = tostring(row.abbr) end
                                if row.serverId and (tonumber(row.serverId) or 0) > 0 then rec.serverId = tonumber(row.serverId) end
                                local c = readCampFromArmy(row.army)
                                if c > 0 and rec.camp == 0 then rec.camp = c end
                            end
                        end
                    end
                end
            end
        end
        pcall(ingestArena, dc.ArenaManager, false)
        pcall(ingestArena, dc.CrossArenaManager, true)
        -- Ingest own-alliance members from AllianceMemberDataManager.allianceMembers + AllianceDataManager
        pcall(function()
            for _, am in ipairs({ dc.AllianceMemberDataManager, dc.AllianceDataManager, dc.AllianceManager }) do
                if type(am) == "table" then
                    for k, tbl in pairs(am) do
                        if type(tbl) == "table" and tostring(k):lower():find("member") then
                            for _, m in pairs(tbl) do
                                if type(m) == "table" and m.uid then
                                    local rec = ensure(m.uid)
                                    if rec then
                                        local ap = tonumber(m.arenaPower or 0) or 0
                                        local tp = tonumber(m.power or 0) or 0
                                        if ap > rec.arenaPower then rec.arenaPower = ap end
                                        if tp > rec.totalPower then rec.totalPower = tp end
                                        if m.name and tostring(m.name) ~= "" and rec.name == "" then rec.name = tostring(m.name) end
                                    end
                                end
                            end
                        end
                    end
                end
            end
        end)
        -- Ingest passively captured foreign/local alliance rosters from SFSNetwork al.rank responses
        pcall(function()
            for uid, m in pairs(_G._HeinZAlRankIntel or {}) do
                if type(m) == "table" then
                    local rec = ensure(m.uid or uid)
                    if rec then
                        local ap = tonumber(m.arenaPower or 0) or 0
                        local tp = tonumber(m.power or 0) or 0
                        if ap > rec.arenaPower then rec.arenaPower = ap end
                        if tp > rec.totalPower then rec.totalPower = tp end
                        if m.name and tostring(m.name) ~= "" and rec.name == "" then rec.name = tostring(m.name) end
                        if m.abbr and tostring(m.abbr) ~= "" and rec.abbr == "" then rec.abbr = tostring(m.abbr) end
                        if (tonumber(m.serverId) or 0) > 0 and rec.serverId == 0 then rec.serverId = tonumber(m.serverId) end
                    end
                end
            end
        end)
        -- Enrich from any already-received Scout reports in MailDataManager (zero extra scouting)
        pcall(function()
            local mm = dc.MailDataManager
            if type(mm) ~= "table" then return end
            for k, tbl in pairs(mm) do
                if type(tbl) == "table" and tostring(k):lower():find("mail") then
                    for _, mail in pairs(tbl) do
                        if type(mail) == "table" and (mail.scoutData or mail.detectData or mail.targetUid) then
                            local sd = mail.scoutData or mail.detectData or mail
                            local tUid = tostring(sd.targetUid or sd.uid or mail.targetUid or "")
                            local rec = ensure(tUid)
                            if rec and type(sd) == "table" then
                                local f = tonumber(sd.food or sd.resFood or 0) or 0
                                local w = tonumber(sd.wood or sd.resWood or 0) or 0
                                local e = tonumber(sd.electricity or sd.iron or sd.resElec or 0) or 0
                                local z = tonumber(sd.money or sd.zent or sd.resMoney or 0) or 0
                                if (f + w + e + z) > 0 then
                                    rec.scoutRss = { food = f, wood = w, elec = e, zent = z, total = f + w + e + z }
                                end
                                local sp = tonumber(sd.defPower or sd.totalPower or sd.power or 0) or 0
                                if sp > 0 then rec.scoutPower = sp end
                            end
                        end
                    end
                end
            end
        end)
    end
    _G._HeinZArenaIntelMap = intel
    -- Persist lightweight cache into _DEFAULT_CACHE_DIR (data/cache/live_arena_intel.json) for Hub Interactive Map & VS Exporter
    if flushToDisk and io and io.open then
        pcall(function()
            local myPow, myCamp, myIdx = _hzGetMyBestFormationStats()
            local cacheDir = (type(GetCacheDir) == "function" and GetCacheDir()) or _DEFAULT_CACHE_DIR or "./data/cache"
            if not cacheDir or cacheDir == "" then return end
            local fp = cacheDir .. "/live_arena_intel.json"
            local parts = { string.format('{"updated_at":%d,"my_f1_power":%d,"my_f1_camp":%d,"my_f1_index":%d,"players":{', os.time(), math.floor(myPow), math.floor(myCamp), math.floor(myIdx)) }
            local first = true
            for uid, rec in pairs(intel) do
                if rec.arenaPower > 0 or rec.crossArenaPower > 0 or rec.totalPower > 0 or rec.scoutRss then
                    if not first then table.insert(parts, ",") end
                    first = false
                    local nm = tostring(rec.name or ""):gsub('\\', '\\\\'):gsub('"', '\\"')
                    local ab = tostring(rec.abbr or ""):gsub('\\', '\\\\'):gsub('"', '\\"')
                    local rssJson = "null"
                    if rec.scoutRss then
                        rssJson = string.format('{"food":%d,"wood":%d,"elec":%d,"zent":%d,"total":%d}',
                            math.floor(rec.scoutRss.food or 0), math.floor(rec.scoutRss.wood or 0),
                            math.floor(rec.scoutRss.elec or 0), math.floor(rec.scoutRss.zent or 0),
                            math.floor(rec.scoutRss.total or 0))
                    end
                    table.insert(parts, string.format('"%s":{"uid":"%s","name":"%s","abbr":"%s","server_id":%d,"arena_power":%d,"cross_arena_power":%d,"total_power":%d,"camp":%d,"scout_power":%d,"scout_rss":%s}',
                        uid, uid, nm, ab, math.floor(rec.serverId or 0), math.floor(rec.arenaPower or 0),
                        math.floor(rec.crossArenaPower or 0), math.floor(rec.totalPower or 0),
                        math.floor(rec.camp or 0), math.floor(rec.scoutPower or 0), rssJson))
                end
            end
            table.insert(parts, "}}")
            local fh = io.open(fp, "w")
            if fh then fh:write(table.concat(parts)); fh:close() end
        end)
    end
    return intel
end

-- Drip-fetch top alliances' member rosters via MsgDefines.AlRank (0.35s spacing) for ANY viewed state (e.g. S694)
function _G.HeinZFetchStateAllianceIntel(maxAlliances)
    _hzEnsureSfsAlRankHook()
    if not (SFSNetwork and SFSNetwork.SendMessage and MsgDefines and MsgDefines.AlRank) then return 0 end
    local st = _G._GTAMenuState
    local limit = math.max(1, math.min(16, math.floor(tonumber(maxAlliances) or 12)))
    local nowTs = os.time()
    local counts = {}
    for _, h in ipairs(st.hqList or {}) do
        local aid = tostring(h.allianceId or "")
        if aid ~= "" then
            local rec = counts[aid]
            if not rec then
                rec = { aid = aid, tag = h.tag or "", score = 0 }
                counts[aid] = rec
            end
            rec.score = rec.score + 1 + ((tonumber(h.lv) or 0) >= 25 and 2 or 0)
        end
    end
    local ranked = {}
    for _, rec in pairs(counts) do
        local lastAt = tonumber((_G._HeinZAlRankFetchedAt or {})[rec.aid] or 0) or 0
        if (nowTs - lastAt) >= 600 then
            table.insert(ranked, rec)
        end
    end
    table.sort(ranked, function(a, b) return a.score > b.score end)
    local queue = {}
    for i = 1, math.min(#ranked, limit) do
        table.insert(queue, ranked[i].aid)
    end
    if #queue == 0 then return 0 end

    local tok = (_G._HeinZAlRankFetchToken or 0) + 1
    _G._HeinZAlRankFetchToken = tok
    local tmInst = TimerManager and TimerManager.GetInstance and TimerManager:GetInstance()
    local idx = 1
    local function _step()
        if _G._HeinZAlRankFetchToken ~= tok then return end
        local aid = queue[idx]
        if aid then
            _G._HeinZAlRankFetchedAt[aid] = os.time()
            pcall(function() SFSNetwork.SendMessage(MsgDefines.AlRank, aid) end)
            idx = idx + 1
            if tmInst then
                tmInst:DelayInvoke(_step, 0.35)
            else
                _step()
            end
        else
            -- Final re-index + flush after last roster arrives
            local function _finish()
                if _G._HeinZAlRankFetchToken ~= tok then return end
                local cnt = _G.HeinZIndexLoadedHQs(st.activeServerId, true)
                if cnt == 0 then
                    cnt = _G.HeinZIndexLoadedHQs(nil, true)
                end
                local powMatched = 0
                for _, h in ipairs(st.hqList or {}) do
                    if (h.arenaPower or 0) > 0 or (h.crossArenaPower or 0) > 0 or (h.totalPower or 0) > 0 then
                        powMatched = powMatched + 1
                    end
                end
                local dispSid = (st.hqList and st.hqList[1] and tonumber(st.hqList[1].serverId)) or st.activeServerId or 0
                if dispSid > 0 then st.activeServerId = dispSid end
                st.statusText = string.format("State #%d: %d HQs | %d with Power/AP.", dispSid, cnt, powMatched)
                pcall(_G.RefreshGTAMenuUI)
            end
            if tmInst then tmInst:DelayInvoke(_finish, 0.9) else _finish() end
        end
    end
    _step()
    return #queue
end

-- Index all loaded Player HQs (pointType == 6) on the current or requested state for instant search
function _G.HeinZIndexLoadedHQs(filterServerId, skipAllianceFetch)
    local st = _G._GTAMenuState
    local wpm = DataCenter and DataCenter.WorldPointManager
    local wantSid = math.floor(tonumber(filterServerId) or 0)
    local intel = _G.HeinZBuildArenaIntelMap(true) or {}
    local myPow, myCamp = _hzGetMyBestFormationStats()
    local out = {}
    local seenMain = {}
    if wpm and type(wpm.allViewPoints) == "table" then
        local nowTs = os.time()
        for ptIdx, entry in pairs(wpm.allViewPoints) do
            if type(entry) == "table" then
                local pi = entry.pointInfo or entry
                local pType = tonumber(entry.pointType or (pi and (pi.pointType or pi.PointType)) or -1) or -1
                if pType == 6 then
                    local mainIdx = tonumber((pi and pi.mainIndex) or entry.mainIndex or ptIdx) or 0
                    local dedupKey = mainIdx > 0 and tostring(mainIdx) or tostring(ptIdx)
                    if not seenMain[dedupKey] then
                        local pSid = tonumber((pi and (pi.serverId or pi.srcServerId)) or entry.serverId or 0) or 0
                        if wantSid <= 0 or pSid <= 0 or pSid == wantSid then
                            local bInfo = pi and (pi.buildInfo or pi.playerBuilding or pi.cityInfo or pi.ownerInfo or pi._parsedCity) or nil
                            if (not bInfo) and pi and pi.extraInfo and pi.extraInfo ~= "" and PBController and PBController.ParsePbFromBytes then
                                local okPb, pb = pcall(PBController.ParsePbFromBytes, pi.extraInfo, "protobuf.WorldPointCity")
                                if okPb and type(pb) == "table" then
                                    bInfo = pb
                                    pi._parsedCity = pb
                                end
                            end
                            local name = tostring((bInfo and (bInfo.name or bInfo.playerName or bInfo.nickName)) or (pi and (pi.ownerName or pi.name)) or "")
                            local tag = tostring((bInfo and (bInfo.alAbbr or bInfo.abbr or bInfo.allianceAbbr)) or (pi and (pi.alAbbr or pi.abbr or pi.allianceAbbr)) or "")
                            local uid = tostring((bInfo and (bInfo.ownerUid or bInfo.uid)) or (pi and (pi.ownerUid or pi.uid)) or "")
                            local alId = tostring((bInfo and bInfo.allianceId) or (pi and pi.allianceId) or "")
                            local lv = tonumber((bInfo and (bInfo.level or bInfo.hqLevel or bInfo.cityLevel)) or (pi and pi.level) or 0) or 0
                            local shieldEnd = tonumber((bInfo and (bInfo.protectEndTime or bInfo.shieldTime or bInfo.protectTime)) or (pi and (pi.protectEndTime or pi.shieldTime)) or 0) or 0
                            local shielded = (shieldEnd > nowTs)
                            local px, py = nil, nil
                            if mainIdx > 0 then
                                px, py = FastIndexToXY(mainIdx)
                            end
                            if px == nil or py == nil then
                                px, py = entry._px, entry._py
                                if px == nil or py == nil then
                                    px, py = FastIndexToXY(tonumber(ptIdx) or tonumber(pi and pi.pointId) or 0)
                                end
                            end
                            if name ~= "" or lv > 0 then
                                seenMain[dedupKey] = true
                                local rec = (uid ~= "" and intel[uid]) or nil
                                local ap = (rec and rec.arenaPower) or 0
                                local cap = (rec and rec.crossArenaPower) or 0
                                local tp = (rec and rec.totalPower) or 0
                                local effPow = (rec and rec.scoutPower and rec.scoutPower > 0) and rec.scoutPower
                                    or (ap > 0 and ap)
                                    or (cap > 0 and math.floor(cap / 3))
                                    or (tp > 0 and math.floor(tp * 0.45))
                                    or 0
                                local winPct, lossPct = nil, nil
                                if effPow > 0 and myPow > 0 then
                                    winPct, lossPct = _G.HeinZEstimateBattle(effPow, rec and rec.camp or 0, myPow, myCamp)
                                end
                                table.insert(out, {
                                    uid = uid,
                                    allianceId = alId,
                                    name = name ~= "" and name or ("Base #" .. tostring(mainIdx)),
                                    tag = tag,
                                    lv = lv,
                                    x = math.floor(tonumber(px) or 0),
                                    y = math.floor(tonumber(py) or 0),
                                    serverId = pSid > 0 and pSid or wantSid,
                                    shielded = shielded,
                                    arenaPower = ap,
                                    crossArenaPower = cap,
                                    totalPower = tp,
                                    camp = rec and rec.camp or 0,
                                    winPct = winPct,
                                    lossPct = lossPct,
                                    scoutRss = rec and rec.scoutRss or nil,
                                    searchKey = string.lower((tag ~= "" and ("[" .. tag .. "] ") or "") .. name .. " hq" .. tostring(lv) .. " " .. tostring(px) .. "," .. tostring(py)),
                                })
                            end
                        end
                    end
                end
            end
        end
    end
    table.sort(out, function(a, b)
        if a.lv ~= b.lv then return a.lv > b.lv end
        return a.name < b.name
    end)
    st.hqList = out
    _G.HeinZFilterHQSearch(st.searchQuery)
    if (not skipAllianceFetch) and #out > 0 then
        pcall(_G.HeinZFetchStateAllianceIntel, 12)
    end
    return #out
end

function _G.HeinZFilterHQSearch(query)
    local st = _G._GTAMenuState
    if query ~= nil then
        st.searchQuery = tostring(query or "")
    end
    local q = string.lower(st.searchQuery or ""):gsub("^%s+", ""):gsub("%s+$", "")
    local minLv = math.max(0, math.floor(tonumber(st.minHqLv) or 0))
    local shF = st.shieldFilter or "all"
    local filtered = {}
    for i = 1, #(st.hqList or {}) do
        local h = st.hqList[i]
        local okQ = (q == "" or string.find(h.searchKey, q, 1, true) ~= nil)
        local okLv = (minLv <= 0 or (tonumber(h.lv) or 0) >= minLv)
        local okSh = (shF == "all") or (shF == "open" and not h.shielded) or (shF == "shielded" and h.shielded)
        if okQ and okLv and okSh then
            table.insert(filtered, h)
        end
    end
    if st.sortMode == "name" then
        table.sort(filtered, function(a, b)
            local na, nb = string.lower(a.name or ""), string.lower(b.name or "")
            if na ~= nb then return na < nb end
            return (a.lv or 0) > (b.lv or 0)
        end)
    elseif st.sortMode == "arena" then
        table.sort(filtered, function(a, b)
            local apA = (a.arenaPower and a.arenaPower > 0) and a.arenaPower or ((a.crossArenaPower and a.crossArenaPower > 0) and a.crossArenaPower or (a.totalPower or 0))
            local apB = (b.arenaPower and b.arenaPower > 0) and b.arenaPower or ((b.crossArenaPower and b.crossArenaPower > 0) and b.crossArenaPower or (b.totalPower or 0))
            if apA ~= apB then return apA > apB end
            return (a.lv or 0) > (b.lv or 0)
        end)
    else
        table.sort(filtered, function(a, b)
            if (a.lv or 0) ~= (b.lv or 0) then return (a.lv or 0) > (b.lv or 0) end
            return string.lower(a.name or "") < string.lower(b.name or "")
        end)
    end
    st.filtered = filtered
    st.page = 1
    return #filtered
end

-- =============================================================================
-- IN-GAME RSS GATHERING & QOL HELPERS (Verified Last Z APIs, Zero Paid Spend)
-- =============================================================================
local _HZ_RSS_TYPE_MAP = { [1] = "Food", [2] = "Wood", [12] = "Electricity", [14] = "Zent", [15] = "Diamonds" }
local _HZ_RSS_NAME_TO_ID = { Food = 1, Wood = 2, Electricity = 12, Zent = 14, Diamonds = 15 }

local function _hzGetRssTileMeta(resId)
    local rid = tostring(resId or "")
    if rid == "" or rid == "0" then return nil end
    local cache = _G.__hzGatherMetaCache
    if type(cache) ~= "table" then cache = {}; _G.__hzGatherMetaCache = cache end
    if cache[rid] ~= nil then return cache[rid] end
    local lc = LocalController and LocalController.instance and LocalController.instance() or nil
    if not (lc and lc.getLine and TableName and TableName.GatherResource) then return nil end
    local okR, row = pcall(function() return lc:getLine(TableName.GatherResource, rid) end)
    if not (okR and row) then return nil end
    local okT, rt = pcall(function() return row:getValue("resource_type") end)
    local okL, lv = pcall(function() return row:getValue("level") end)
    local meta = { resource_type = tonumber(rt) or 0, level = tonumber(lv) or 0 }
    cache[rid] = meta
    return meta
end

local function _hzGetMyHomeXY()
    local p = LuaEntry and LuaEntry.Player
    local mainIdx = 0
    if p then
        local okM, mv = pcall(function()
            return (p.GetMainWorldPos and p:GetMainWorldPos())
                or (p.GetMainPos and p:GetMainPos())
                or p.mainPos or 0
        end)
        if okM then mainIdx = tonumber(mv or 0) or 0 end
    end
    if mainIdx > 0 then
        local hx, hy = FastIndexToXY(mainIdx)
        if hx and hy then return hx, hy, mainIdx end
    end
    return 600, 600, 0
end

function _G.HeinZFindNearestRss(resName, wantLv, doSnap)
    local st = _G._GTAMenuState
    local effResName = tostring(resName or st.rssType or "Food")
    local targetType = _HZ_RSS_NAME_TO_ID[effResName] or 1
    local targetLv = math.max(1, math.min(10, math.floor(tonumber(wantLv or st.rssLevel or 6) or 6)))
    local wpm = DataCenter and DataCenter.WorldPointManager
    if not (wpm and type(wpm.allViewPoints) == "table") then
        st.rssPreview = "World map not loaded yet. Press Scan Map Tiles first."
        st.statusText = st.rssPreview
        st.rssSelectedTile = nil
        return nil, 0
    end
    local hx, hy = _hzGetMyHomeXY()
    local p = LuaEntry and LuaEntry.Player
    local homeSid = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or (p and tonumber(p.serverId or 0)) or 0
    local resPtType = (PointType and PointType.WorldResource) or 7
    local matches = {}
    local maxSeenLv = 0
    for ptIdx, entry in pairs(wpm.allViewPoints) do
        if type(entry) == "table" then
            local pi = entry.pointInfo or entry
            local pType = tonumber(entry.pointType or (pi and (pi.pointType or pi.PointType)) or -1) or -1
            local pnum = tonumber(ptIdx) or tonumber(pi and (pi.pointIndex or pi.mainIndex or pi.pointId)) or 0
            if pType == resPtType and pnum > 0 then
                local info = pi
                if wpm.GetPointInfo then
                    local okI, gi = pcall(function() return wpm:GetPointInfo(pnum) end)
                    if okI and gi then info = gi end
                end
                local ri = info and info.resourceInfo or nil
                if ri and (tonumber(ri.gatherUuid or 0) or 0) == 0 and tostring(ri.ownerUid or "") == "" then
                    local meta = _hzGetRssTileMeta(ri.resourceId or 0)
                    if meta and meta.resource_type == targetType then
                        if meta.level > maxSeenLv then maxSeenLv = meta.level end
                        if meta.level == targetLv then
                            local tx, ty = FastIndexToXY(pnum)
                            if tx and ty then
                                local dist = math.sqrt((tx - hx) * (tx - hx) + (ty - hy) * (ty - hy))
                                table.insert(matches, {
                                    pointId = pnum,
                                    x = tx,
                                    y = ty,
                                    dist = dist,
                                    lv = targetLv,
                                    resName = _HZ_RSS_TYPE_MAP[targetType] or effResName,
                                    serverId = homeSid,
                                })
                            end
                        end
                    end
                end
            end
        end
    end
    local matchCount = #matches
    if matchCount == 0 then
        local hint = maxSeenLv > 0 and string.format(" (max loaded: Lv%d)", maxSeenLv) or " (press Scan Map Tiles)"
        st.rssPreview = string.format("0 free Lv%d %s tiles%s", targetLv, _HZ_RSS_TYPE_MAP[targetType] or effResName, hint)
        st.statusText = st.rssPreview
        st.rssSelectedTile = nil
        st.rssCycleIdx = 0
        return nil, 0
    end
    table.sort(matches, function(a, b)
        if a.dist ~= b.dist then return a.dist < b.dist end
        return a.pointId < b.pointId
    end)

    -- Rotate sequentially through the nearest free tiles on each Find & Snap click (capped at top 25 nearest so it stays close)
    local cycleKey = tostring(targetType) .. ":" .. tostring(targetLv)
    local cycleCap = math.min(matchCount, 25)
    local idx = 1
    if doSnap then
        if st.rssCycleKey == cycleKey then
            idx = ((tonumber(st.rssCycleIdx) or 0) % cycleCap) + 1
        else
            idx = 1
        end
        st.rssCycleKey = cycleKey
        st.rssCycleIdx = idx
    else
        if st.rssCycleKey ~= cycleKey then
            st.rssCycleKey = cycleKey
            st.rssCycleIdx = 0
        end
        idx = (st.rssCycleIdx and st.rssCycleIdx >= 1 and st.rssCycleIdx <= cycleCap) and st.rssCycleIdx or 1
    end

    local chosen = matches[idx] or matches[1]
    st.rssSelectedTile = chosen
    st.rssPreview = string.format("Found %d Lv%d %s | #%d/%d: (%d,%d) %.1f tiles", matchCount, targetLv, chosen.resName, idx, cycleCap, chosen.x, chosen.y, chosen.dist)
    if doSnap then
        _G.HeinZSnapCameraToTile(chosen.x, chosen.y, chosen.serverId)
        st.statusText = string.format("Snapped #%d/%d Lv%d %s at (%d, %d) (%.1f tiles).", idx, cycleCap, targetLv, chosen.resName, chosen.x, chosen.y, chosen.dist)
    end
    return chosen, matchCount
end

local function _hzPickFormationForGather(wantIdx)
    local af = DataCenter and DataCenter.ArmyFormationDataManager
    if not af then return nil, "ArmyFormationDataManager unavailable" end
    local list = af.ArmyFormationList or (af.GetArmyFormationList and af:GetArmyFormationList()) or nil
    if type(list) ~= "table" then return nil, "No formations loaded" end
    local busySet = {}
    local wm = DataCenter and DataCenter.WorldMarchDataManager
    if wm and type(wm.allMarches) == "table" then
        local p = LuaEntry and LuaEntry.Player
        local myUid = p and tostring((p.GetUid and p:GetUid()) or p.uid or "") or ""
        for _, m in pairs(wm.allMarches) do
            if type(m) == "table" and (myUid == "" or tostring(m.uid or m.ownerUid or "") == myUid) then
                local fu = tostring(m.formationUuid or m.armyUuid or "")
                if fu ~= "" then busySet[fu] = true end
            end
        end
    end
    local candidates = {}
    for _, f in pairs(list) do
        if type(f) == "table" and f.uuid then
            local idx = tonumber(f.index or f.formationIndex or 0) or 0
            local fu = tostring(f.uuid)
            local state = tonumber(f.state or 0) or 0
            local isBusy = busySet[fu] or (state ~= 0)
            local hasTroops = true
            pcall(function()
                if f.GetSoldierCount then hasTroops = (tonumber(f:GetSoldierCount()) or 0) > 0 end
            end)
            if idx >= 1 and idx <= 4 then
                candidates[idx] = { form = f, idx = idx, busy = isBusy, hasTroops = hasTroops }
            end
        end
    end
    local wi = math.floor(tonumber(wantIdx) or 0)
    if wi >= 1 and wi <= 4 then
        local c = candidates[wi]
        if not c then return nil, string.format("Formation F%d not unlocked.", wi) end
        if c.busy then return nil, string.format("Formation F%d is currently busy.", wi) end
        if not c.hasTroops then return nil, string.format("Formation F%d has no troops.", wi) end
        return c.form, nil, wi
    end
    for idx = 1, 4 do
        local c = candidates[idx]
        if c and (not c.busy) and c.hasTroops then
            return c.form, nil, idx
        end
    end
    return nil, "No free formation with troops available."
end

function _G.HeinZSendGatherMarch(resName, wantLv, formIdx)
    local st = _G._GTAMenuState
    local best = _G.HeinZFindNearestRss(resName or st.rssType, wantLv or st.rssLevel, false)
    if not best then return false end
    local form, fErr, usedIdx = _hzPickFormationForGather(formIdx ~= nil and formIdx or st.rssForm)
    if not form then
        st.statusText = tostring(fErr or "No free formation.")
        return false
    end
    local mu = MarchUtil or (pcall(require, "Slg.World.WorldMarch.MarchUtil") and require("Slg.World.WorldMarch.MarchUtil")) or nil
    if not (mu and mu.SendCreateMarchMessage) then
        st.statusText = "MarchUtil.SendCreateMarchMessage unavailable."
        return false
    end
    local mType = tonumber((MarchTargetType and MarchTargetType.COLLECT) or 2) or 2
    local p = LuaEntry and LuaEntry.Player
    local srvId = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or (p and tonumber(p.serverId or 0)) or 0
    local okS, errS = pcall(function()
        mu.SendCreateMarchMessage(tonumber(form.uuid) or form.uuid, mType, best.pointId, 0, 0, true, true, srvId)
    end)
    if okS then
        -- Advance rotation index so next Find & Snap / Gather moves on to the next nearest free tile
        st.rssCycleIdx = (tonumber(st.rssCycleIdx) or 1) + 1
        st.statusText = string.format("Sent F%d -> Lv%d %s at (%d, %d).", usedIdx or 0, best.lv, best.resName, best.x, best.y)
        return true
    else
        st.statusText = "Gather dispatch failed: " .. tostring(errS)
        return false
    end
end

function _G.HeinZRunQoLCommand(cmdId)
    local st = _G._GTAMenuState
    local p = LuaEntry and LuaEntry.Player
    if cmdId == "ally_help" then
        if SFSNetwork and MsgDefines and MsgDefines.AlHelpAll then
            local srvMs = (UITimeManager and UITimeManager.GetInstance and UITimeManager:GetInstance().GetServerTime and math.floor(tonumber(UITimeManager:GetInstance():GetServerTime()) or 0)) or (os.time() * 1000)
            pcall(function() SFSNetwork.SendMessage(MsgDefines.AlHelpAll, srvMs, true) end)
            st.statusText = "Sent Alliance Help All."
        else
            st.statusText = "AlHelpAll API unavailable."
        end
    elseif cmdId == "ally_gifts" then
        if SFSNetwork and MsgDefines and MsgDefines.AllianceReceiveAllGift then
            pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceReceiveAllGift, 1) end)
            pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceReceiveAllGift, 2) end)
            st.statusText = "Claimed all Alliance Gifts (tabs 1 & 2)."
        else
            st.statusText = "AllianceReceiveAllGift unavailable."
        end
    elseif cmdId == "ally_donate" then
        local asc = DataCenter and DataCenter.AllianceScienceDataManager
        if asc and SFSNetwork and MsgDefines and MsgDefines.AlScienceDonate then
            local rest = tonumber((pcall(function() return asc:GetResDonateRestCount() end) and asc:GetResDonateRestCount()) or 0) or 0
            if rest <= 0 then
                st.statusText = "0 free resource tech donations left right now."
            else
                local nowSec = os.time()
                local targetId = tonumber((pcall(function() return asc:GetRecommendId() end) and asc:GetRecommendId()) or 0) or 0
                local valid = targetId > 0 and pcall(function() return asc:CanDonateScience(targetId, nowSec) end) and asc:CanDonateScience(targetId, nowSec)
                if not valid and type(asc.alScienceList) == "table" then
                    targetId = 0
                    for k, s in pairs(asc.alScienceList) do
                        local sid = (type(s) == "table" and ((tonumber(s.scienceId or 0) or 0) > 0 and tonumber(s.scienceId) or tonumber(s.id or k or 0))) or 0
                        if sid > 0 and pcall(function() return asc:CanDonateScience(sid, nowSec) end) and asc:CanDonateScience(sid, nowSec) then
                            targetId = sid
                            break
                        end
                    end
                end
                if targetId > 0 then
                    local sent = 0
                    for _ = 1, math.min(rest, 20) do
                        local okD = pcall(function() SFSNetwork.SendMessage(MsgDefines.AlScienceDonate, targetId, 0, nil, nil, nil) end)
                        if okD then sent = sent + 1 end
                    end
                    st.statusText = string.format("Sent %d free Alliance Tech donations (ID %d).", sent, targetId)
                else
                    st.statusText = "No donatable alliance tech found."
                end
            end
        else
            st.statusText = "Alliance Tech Donate unavailable."
        end
    elseif cmdId == "vip_free" then
        local claimed = 0
        if SFSNetwork and MsgDefines and MsgDefines.BuyFreeWeeklyPackage then
            if pcall(function() SFSNetwork.SendMessage(MsgDefines.BuyFreeWeeklyPackage) end) then claimed = claimed + 1 end
        end
        if SFSNetwork and MsgDefines and MsgDefines.VipDailyGift then
            if pcall(function() SFSNetwork.SendMessage(MsgDefines.VipDailyGift) end) then claimed = claimed + 1 end
        end
        st.statusText = string.format("Triggered %d free Weekly / VIP claim call(s).", claimed)
    elseif cmdId == "snap_home" then
        local hx, hy = _hzGetMyHomeXY()
        local homeSid = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or 0
        if CrossServerUtil and CrossServerUtil.OnBackSelfServer then
            local wpm = DataCenter and DataCenter.WorldPointManager
            local curShow = (wpm and wpm.GetShowServerId and tonumber(wpm:GetShowServerId() or 0)) or homeSid
            if curShow ~= homeSid then pcall(CrossServerUtil.OnBackSelfServer) end
        end
        _G.HeinZSnapCameraToTile(hx, hy, homeSid)
        local shSec = 0
        pcall(function()
            local pe = p and (p.protectEndTime or (p.GetProtectEndTime and p:GetProtectEndTime())) or 0
            shSec = math.max(0, (tonumber(pe) or 0) - os.time())
        end)
        local shStr = shSec > 0 and string.format("Shield %dh %dm", math.floor(shSec / 3600), math.floor((shSec % 3600) / 60)) or "UNSHIELDED"
        st.statusText = string.format("Home HQ (%d,%d) S%d | %s", hx, hy, homeSid, shStr)
    elseif cmdId == "toggle_scene" then
        local inW = SceneManager and SceneManager.IsInWorld and SceneManager:IsInWorld()
        if inW and SceneManager.ChangeToCity then
            pcall(SceneManager.ChangeToCity)
            st.statusText = "Switched to City View."
        elseif SceneManager and SceneManager.ChangeToWorld then
            pcall(SceneManager.ChangeToWorld)
            st.statusText = "Switched to World Map."
        end
    elseif cmdId == "save_cache" then
        local wpm = DataCenter and DataCenter.WorldPointManager
        local sid = (wpm and wpm.GetShowServerId and tonumber(wpm:GetShowServerId() or 0)) or st.activeServerId or 0
        if sid > 0 and _G.SaveWorldCacheToDisk then
            pcall(_G.SaveWorldCacheToDisk, sid, true)
            st.statusText = string.format("Saved State #%d cache to disk.", sid)
        else
            st.statusText = "No active state cache to save."
        end
    elseif cmdId == "close_popups" then
        local uim = UIManager and UIManager:GetInstance()
        if uim and uim.CloseAllPopupWindow then pcall(function() uim:CloseAllPopupWindow() end) end
        st.statusText = "Closed active in-game popups."
    end
end

function _G.SetGTAMenuScale(newScale)
    local st = _G._GTAMenuState
    local s = math.max(0.75, math.min(1.15, tonumber(newScale) or 0.92))
    st.uiScale = math.floor(s * 100 + 0.5) / 100
    if _G._HeinZOverlayCanvasGo and not IsNull(_G._HeinZOverlayCanvasGo) then
        _hzConfigureOverlayScaler(_G._HeinZOverlayCanvasGo)
    end
    st.statusText = string.format("Overlay scale set to %d%%", math.floor(st.uiScale * 100))
    pcall(_G.RefreshGTAMenuUI)
    return st.uiScale
end

-- Switch to chosen state -> trigger headless full-state HQ load -> populate HQ list for instant Search & Jump
function _G.HeinZGoToStateAndLoadHQs(stateNum)
    local st = _G._GTAMenuState
    local targetSid = math.floor(tonumber(stateNum) or 0)
    local p = LuaEntry and LuaEntry.Player
    local homeSid = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or (p and tonumber(p.serverId or 0)) or 0
    if targetSid <= 0 then
        targetSid = homeSid
    end
    st.activeServerId = targetSid
    st.stateInput = targetSid > 0 and tostring(targetSid) or ""
    st.loadingState = true
    st.loadingSid = targetSid
    st.statusText = string.format("Switching to State #%d & loading HQs...", targetSid)

    if SceneManager and SceneManager.IsInWorld and not SceneManager:IsInWorld() then
        local inPve = (LWBattleManager and LWBattleManager.isInBattle) or false
        if not inPve and type(SceneManager.ChangeToWorld) == "function" then
            pcall(SceneManager.ChangeToWorld)
        end
    end

    if targetSid > 0 and homeSid > 0 and targetSid ~= homeSid then
        if CrossServerUtil and type(CrossServerUtil.OnCrossServer) == "function" then
            pcall(CrossServerUtil.OnCrossServer, targetSid, 0)
        end
    elseif targetSid > 0 and homeSid > 0 and targetSid == homeSid then
        local wpm = DataCenter and DataCenter.WorldPointManager
        local curShow = (wpm and wpm.GetShowServerId and tonumber(wpm:GetShowServerId() or 0)) or homeSid
        if curShow ~= homeSid and CrossServerUtil and type(CrossServerUtil.OnBackSelfServer) == "function" then
            pcall(CrossServerUtil.OnBackSelfServer)
        end
    end

    local tmInst = TimerManager and TimerManager:GetInstance()
    local function _kickSweepAndIndex()
        if _G.TriggerFullMapLoad then
            pcall(_G.TriggerFullMapLoad, true)
        end
        local function _pollIndex(attempt)
            local cnt = _G.HeinZIndexLoadedHQs(targetSid)
            local fls = _G._FullMapLoadState or {}
            if fls.active and (attempt or 0) < 35 then
                st.statusText = string.format("State #%d: %d HQs indexed (%d/%d)...", targetSid, cnt, fls.done or 0, fls.total or 0)
                pcall(_G.RefreshGTAMenuUI)
                if tmInst then tmInst:DelayInvoke(function() _pollIndex((attempt or 0) + 1) end, 0.8) end
            else
                st.loadingState = false
                st.statusText = string.format("State #%d ready: %d HQs loaded.", targetSid, cnt)
                pcall(_G.RefreshGTAMenuUI)
            end
        end
        if tmInst then
            tmInst:DelayInvoke(function() _pollIndex(1) end, 0.9)
        else
            local cnt = _G.HeinZIndexLoadedHQs(targetSid)
            st.loadingState = false
            st.statusText = string.format("State #%d ready: %d HQs loaded.", targetSid, cnt)
            pcall(_G.RefreshGTAMenuUI)
        end
    end

    if tmInst then
        tmInst:DelayInvoke(_kickSweepAndIndex, 0.7)
    else
        _kickSweepAndIndex()
    end
    pcall(_G.RefreshGTAMenuUI)
    return true
end

function _G.SetGTAMenuAlpha(newAlpha)
    local st = _G._GTAMenuState
    local a = math.max(0.25, math.min(1.0, tonumber(newAlpha) or 0.88))
    st.alpha = math.floor(a * 100 + 0.5) / 100
    local cg = _G._GTAMenuCanvasGroup
    if cg and not IsNull(cg) then
        pcall(function() cg.alpha = st.alpha end)
    end
    pcall(_G.RefreshGTAMenuUI)
    return st.alpha
end

_G._GTAMenuInputGuard = _G._GTAMenuInputGuard or {
    blocked = false,
    saved = {},
    dragging = false,
    prevLmb = false,
    startMouseX = 0,
    startMouseY = 0,
    startPosX = 18,
    startPosY = -50,
    dragScale = 1.0,
    dragMaxX = 1544,
    dragMinY = -540,
}

local function _gtaSetPerFrameUpdate(enable)
    local umg = UpdateManager and UpdateManager.GetInstance and UpdateManager:GetInstance()
    if not umg then return end
    if _G._GTAMenuUpdateFn and umg.RemoveUpdate then
        pcall(function() umg:RemoveUpdate(_G._GTAMenuUpdateFn) end)
        _G._GTAMenuUpdateFn = nil
    end
    if enable and umg.AddUpdate then
        local fn = function()
            if _G._GTAMenuTickInput then pcall(_G._GTAMenuTickInput) end
        end
        _G._GTAMenuUpdateFn = fn
        pcall(function() umg:AddUpdate(fn) end)
    end
end

local _GTA_BLOCKED_CAM_COMPS = {
    MobileTouchCamera = true,
    TouchInputController = true,
    CameraMove = true,
    PhysicsRaycaster = true,
    Physics2DRaycaster = true,
}

function _G._GTAMenuSetWorldInputBlocked(block)
    local g = _G._GTAMenuInputGuard
    if not g then return end
    block = not not block
    if g.blocked == block then return end
    g.blocked = block
    pcall(function()
        if block then
            g.saved = {}
            local cam = CS and CS.UnityEngine and CS.UnityEngine.Camera and CS.UnityEngine.Camera.main
            if cam and not IsNull(cam) then
                local arr = cam.gameObject:GetComponents(typeof(CS.UnityEngine.Behaviour))
                if arr then
                    for i = 0, arr.Length - 1 do
                        local c = arr[i]
                        if c and not IsNull(c) then
                            local tn = tostring(c:GetType().Name)
                            if _GTA_BLOCKED_CAM_COMPS[tn] and c.enabled then
                                table.insert(g.saved, c)
                                c.enabled = false
                            end
                        end
                    end
                end
            end
        else
            for i = 1, #(g.saved or {}) do
                local c = g.saved[i]
                if c and not IsNull(c) then
                    pcall(function() c.enabled = true end)
                end
            end
            g.saved = {}
        end
    end)
end

function _G._GTAMenuTickInput()
    local st = _G._GTAMenuState
    local g = _G._GTAMenuInputGuard
    local w = _G._GTAMenuWidgets
    local rootGo = _G._GTAMenuRootGo
    if not (st and st.open and g and w and w.rootRt and rootGo and not IsNull(rootGo) and rootGo.activeInHierarchy) then
        if g then
            g.dragging = false
            if g.blocked then _G._GTAMenuSetWorldInputBlocked(false) end
        end
        return
    end
    local inp = CS and CS.UnityEngine and CS.UnityEngine.Input
    local rtu = CS and CS.UnityEngine and CS.UnityEngine.RectTransformUtility
    if not (inp and rtu) then return end
    local mp = inp.mousePosition
    if not mp then return end

    -- Fast path while actively dragging: zero GetComponent/Raycast calls, pure 60-144fps position update!
    local lmbHeld = (inp.GetMouseButton and inp.GetMouseButton(0)) == true
    local lmbDown = lmbHeld and (not g.prevLmb)
    g.prevLmb = lmbHeld

    if g.dragging then
        if lmbHeld then
            local sf = g.dragScale or 1.0
            local nx = g.startPosX + (mp.x - g.startMouseX) / sf
            local ny = g.startPosY + (mp.y - g.startMouseY) / sf
            if nx < 0 then nx = 0 elseif nx > (g.dragMaxX or 1544) then nx = g.dragMaxX or 1544 end
            if ny > 0 then ny = 0 elseif ny < (g.dragMinY or -540) then ny = g.dragMinY or -540 end
            w.rootRt.anchoredPosition = CS.UnityEngine.Vector2(nx, ny)
            st.posX = nx
            st.posY = ny
            _G._GTAMenuSetWorldInputBlocked(true)
            return
        else
            g.dragging = false
        end
    end

    local mp2 = CS.UnityEngine.Vector2(mp.x, mp.y)
    local overMenu = false
    pcall(function()
        overMenu = rtu.RectangleContainsScreenPoint(w.rootRt, mp2, nil) == true
    end)

    -- Header drag-to-move (exclude right-side [-][+][X] button strip of 104px)
    if lmbDown and overMenu and w.hdrRt and not IsNull(w.hdrRt) then
        local overHdr = false
        pcall(function() overHdr = rtu.RectangleContainsScreenPoint(w.hdrRt, mp2, nil) == true end)
        if overHdr then
            local okLp, lp = pcall(function()
                local ok2, pt = rtu.ScreenPointToLocalPointInRectangle(w.hdrRt, mp2, nil)
                return ok2 and pt or nil
            end)
            -- hdrRt pivot is (0,1), so lp.x is 0..W; buttons start at W-98
            local inButtons = (okLp and lp and lp.x and lp.x >= ((w.width or 376) - 104))
            if not inButtons then
                local sf = 1.0
                local cGo = _G._HeinZOverlayCanvasGo
                if cGo and not IsNull(cGo) then
                    pcall(function()
                        local cv = cGo:GetComponent(typeof(CS.UnityEngine.Canvas))
                        if cv and cv.scaleFactor and cv.scaleFactor > 0 then sf = cv.scaleFactor end
                    end)
                end
                local scrW = (CS.UnityEngine.Screen and CS.UnityEngine.Screen.width or 1920) / sf
                local scrH = (CS.UnityEngine.Screen and CS.UnityEngine.Screen.height or 1080) / sf
                g.dragScale = sf
                g.dragMaxX = math.max(0, scrW - (w.width or 376))
                g.dragMinY = -math.max(0, scrH - (w.height or 540))
                g.dragging = true
                g.startMouseX = mp.x
                g.startMouseY = mp.y
                local ap = w.rootRt.anchoredPosition
                g.startPosX = ap.x
                g.startPosY = ap.y
            end
        end
    end

    _G._GTAMenuSetWorldInputBlocked(overMenu or g.dragging)
end

function _G.ToggleGTAMenu(forceState)
    local st = _G._GTAMenuState
    if forceState ~= nil then
        st.open = not not forceState
    else
        st.open = not st.open
    end
    if st.open then
        if st.activeServerId <= 0 then
            local p = LuaEntry and LuaEntry.Player
            local curSid = (p and p.GetCurServerId and tonumber(p:GetCurServerId() or 0)) or (p and tonumber(p.serverId or 0)) or 0
            st.activeServerId = curSid
            if st.stateInput == "" and curSid > 0 then st.stateInput = tostring(curSid) end
        end
        if #(st.hqList or {}) == 0 then
            _G.HeinZIndexLoadedHQs(st.activeServerId)
        end
        _gtaSetPerFrameUpdate(true)
    else
        st.isTyping = false
        if _G._GTAMenuInputGuard then _G._GTAMenuInputGuard.dragging = false end
        _gtaSetPerFrameUpdate(false)
        pcall(_G._GTAMenuSetWorldInputBlocked, false)
    end
    pcall(_G.RefreshGTAMenuUI)
    return st.open
end

local function _gtaResolveFont(um)
    if _G._GTAMenuFont and not IsNull(_G._GTAMenuFont) then return _G._GTAMenuFont end
    local ok, tmps = pcall(function()
        return um and um.container and um.container:GetComponentsInChildren(typeof(CS.TMPro.TextMeshProUGUI), true)
    end)
    if ok and tmps and tmps.Length > 0 and tmps[0].font then
        _G._GTAMenuFont = tmps[0].font
        return _G._GTAMenuFont
    end
    return nil
end

local function _gtaMakePanel(name, parent, layer, x, y, w, h, color)
    local go = CS.UnityEngine.GameObject(name)
    go.layer = layer
    go.transform:SetParent(parent, false)
    local rt = go:AddComponent(typeof(CS.UnityEngine.RectTransform))
    rt.anchorMin = CS.UnityEngine.Vector2(0, 1)
    rt.anchorMax = CS.UnityEngine.Vector2(0, 1)
    rt.pivot = CS.UnityEngine.Vector2(0, 1)
    rt.anchoredPosition = CS.UnityEngine.Vector2(x, y)
    rt.sizeDelta = CS.UnityEngine.Vector2(w, h)
    local img = go:AddComponent(typeof(CS.UnityEngine.UI.Image))
    img.color = color
    return go, rt, img
end

local function _gtaMakeLabel(name, parent, layer, font, text, size, color, align, x, y, w, h)
    local go = CS.UnityEngine.GameObject(name)
    go.layer = layer
    go.transform:SetParent(parent, false)
    local rt = go:AddComponent(typeof(CS.UnityEngine.RectTransform))
    rt.anchorMin = CS.UnityEngine.Vector2(0, 1)
    rt.anchorMax = CS.UnityEngine.Vector2(0, 1)
    rt.pivot = CS.UnityEngine.Vector2(0, 1)
    rt.anchoredPosition = CS.UnityEngine.Vector2(x, y)
    rt.sizeDelta = CS.UnityEngine.Vector2(w, h)
    local tmp = go:AddComponent(typeof(CS.TMPro.TextMeshProUGUI))
    if font then tmp.font = font end
    tmp.fontSize = size
    tmp.color = color
    tmp.alignment = align or CS.TMPro.TextAlignmentOptions.MidlineLeft
    tmp.enableWordWrapping = false
    tmp.raycastTarget = false
    tmp.text = text or ""
    return go, tmp
end

local function _gtaMakeButton(name, parent, layer, font, label, x, y, w, h, bgColor, textColor, onClick)
    local go, rt, img = _gtaMakePanel(name, parent, layer, x, y, w, h, bgColor)
    local btn = go:AddComponent(typeof(CS.UnityEngine.UI.Button))
    btn.targetGraphic = img
    local _, tmp = _gtaMakeLabel("Label", go.transform, layer, font, label, 12.5, textColor or CS.UnityEngine.Color(0.95, 0.97, 1, 1), CS.TMPro.TextAlignmentOptions.Center, 4, 0, w - 8, h)
    if type(onClick) == "function" then
        btn.onClick:AddListener(function() pcall(onClick) end)
    end
    return go, btn, img, tmp
end

local function _gtaMakeInput(name, parent, layer, font, placeholder, initialVal, x, y, w, h, onChanged)
    local go, rt, img = _gtaMakePanel(name, parent, layer, x, y, w, h, CS.UnityEngine.Color(0.08, 0.11, 0.17, 0.95))
    local inp = go:AddComponent(typeof(CS.TMPro.TMP_InputField))
    local vpGo = CS.UnityEngine.GameObject("Viewport")
    vpGo.layer = layer
    vpGo.transform:SetParent(go.transform, false)
    local vpRt = vpGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
    vpRt.anchorMin = CS.UnityEngine.Vector2.zero
    vpRt.anchorMax = CS.UnityEngine.Vector2.one
    vpRt.offsetMin = CS.UnityEngine.Vector2(8, 2)
    vpRt.offsetMax = CS.UnityEngine.Vector2(-8, -2)
    vpGo:AddComponent(typeof(CS.UnityEngine.UI.RectMask2D))

    local phGo = CS.UnityEngine.GameObject("Placeholder")
    phGo.layer = layer
    phGo.transform:SetParent(vpGo.transform, false)
    local phRt = phGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
    phRt.anchorMin = CS.UnityEngine.Vector2.zero
    phRt.anchorMax = CS.UnityEngine.Vector2.one
    phRt.offsetMin = CS.UnityEngine.Vector2.zero
    phRt.offsetMax = CS.UnityEngine.Vector2.zero
    local phTmp = phGo:AddComponent(typeof(CS.TMPro.TextMeshProUGUI))
    if font then phTmp.font = font end
    phTmp.fontSize = 12.5
    phTmp.color = CS.UnityEngine.Color(0.55, 0.62, 0.74, 0.85)
    phTmp.alignment = CS.TMPro.TextAlignmentOptions.MidlineLeft
    phTmp.text = placeholder or ""

    local txGo = CS.UnityEngine.GameObject("Text")
    txGo.layer = layer
    txGo.transform:SetParent(vpGo.transform, false)
    local txRt = txGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
    txRt.anchorMin = CS.UnityEngine.Vector2.zero
    txRt.anchorMax = CS.UnityEngine.Vector2.one
    txRt.offsetMin = CS.UnityEngine.Vector2.zero
    txRt.offsetMax = CS.UnityEngine.Vector2.zero
    local txTmp = txGo:AddComponent(typeof(CS.TMPro.TextMeshProUGUI))
    if font then txTmp.font = font end
    txTmp.fontSize = 12.5
    txTmp.color = CS.UnityEngine.Color(0.96, 0.98, 1.0, 1.0)
    txTmp.alignment = CS.TMPro.TextAlignmentOptions.MidlineLeft

    inp.textViewport = vpRt
    inp.textComponent = txTmp
    inp.placeholder = phTmp
    inp.targetGraphic = img
    inp.text = tostring(initialVal or "")
    inp.onSelect:AddListener(function() _G._GTAMenuState.isTyping = true end)
    inp.onDeselect:AddListener(function() _G._GTAMenuState.isTyping = false end)
    if type(onChanged) == "function" then
        inp.onValueChanged:AddListener(function(val) pcall(onChanged, val) end)
    end
    return go, inp
end

function _G.RefreshGTAMenuUI()
    local st = _G._GTAMenuState
    -- Normalize legacy tab ids on hot-reload
    if st.tab == "search" or st.tab == "map" then st.tab = "scout" end
    if st.tab == "quick" then st.tab = "qol" end

    local parentRect, uiLayer, um = _hzEnsureOverlayCanvasParent()
    if not parentRect or IsNull(parentRect) then return end
    local rootGo = _G._GTAMenuRootGo

    if not st.open then
        if rootGo and not IsNull(rootGo) and rootGo.activeSelf then
            rootGo:SetActive(false)
        end
        return
    end

    local font = _gtaResolveFont(um)
    local W = 392
    local H = 548

    -- Cohesive minimal 2-tone GTA 5 palette (Obsidian Charcoal + Cobalt Blue accent)
    local C_BG      = CS.UnityEngine.Color(0.05, 0.06, 0.09, 0.95)
    local C_HDR     = CS.UnityEngine.Color(0.11, 0.34, 0.66, 0.98)
    local C_ACCENT  = CS.UnityEngine.Color(0.13, 0.40, 0.76, 0.98)
    local C_SLATE   = CS.UnityEngine.Color(0.10, 0.12, 0.17, 0.94)
    local C_CARD    = CS.UnityEngine.Color(0.07, 0.09, 0.13, 0.96)
    local C_ON      = CS.UnityEngine.Color(0.11, 0.34, 0.24, 0.96)
    local C_CLOSE   = CS.UnityEngine.Color(0.46, 0.14, 0.17, 0.95)
    local C_FOOT    = CS.UnityEngine.Color(0.04, 0.05, 0.08, 0.98)
    local C_TEXT    = CS.UnityEngine.Color(0.95, 0.96, 0.98, 1.00)
    local C_MUTED   = CS.UnityEngine.Color(0.65, 0.70, 0.78, 1.00)

    if not rootGo or IsNull(rootGo) then
        local existing = parentRect:Find("HeinZGTAPopupMenu")
        if existing and not IsNull(existing) then
            CS.UnityEngine.Object.Destroy(existing.gameObject)
        end
        if um and um.m_topCanvas and not IsNull(um.m_topCanvas) and um.m_topCanvas ~= parentRect then
            local staleTop = um.m_topCanvas:Find("HeinZGTAPopupMenu")
            if staleTop and not IsNull(staleTop) then
                CS.UnityEngine.Object.Destroy(staleTop.gameObject)
            end
        end

        rootGo = CS.UnityEngine.GameObject("HeinZGTAPopupMenu")
        rootGo.layer = uiLayer
        local rRt = rootGo:AddComponent(typeof(CS.UnityEngine.RectTransform))
        rootGo.transform:SetParent(parentRect, false)
        rRt.anchorMin = CS.UnityEngine.Vector2(0, 1)
        rRt.anchorMax = CS.UnityEngine.Vector2(0, 1)
        rRt.pivot = CS.UnityEngine.Vector2(0, 1)
        rRt.anchoredPosition = CS.UnityEngine.Vector2(st.posX or 18, st.posY or -44)
        rRt.sizeDelta = CS.UnityEngine.Vector2(W, H)

        local bgImg = rootGo:AddComponent(typeof(CS.UnityEngine.UI.Image))
        bgImg.color = C_BG
        bgImg.raycastTarget = true
        local cg = rootGo:AddComponent(typeof(CS.UnityEngine.CanvasGroup))
        cg.alpha = st.alpha or 0.90
        cg.blocksRaycasts = true
        cg.interactable = true

        -- Header Banner (Cobalt Blue - Drag to Move)
        local hdrGo = _gtaMakePanel("Header", rootGo.transform, uiLayer, 0, 0, W, 44, C_HDR)
        local hdrRt = hdrGo:GetComponent(typeof(CS.UnityEngine.RectTransform))
        local _, hdrTitle = _gtaMakeLabel("Title", hdrGo.transform, uiLayer, font, "<b>HEINZ MENU</b>", 14.5, C_TEXT, CS.TMPro.TextAlignmentOptions.MidlineLeft, 12, -2, 240, 22)
        local _, hdrSub = _gtaMakeLabel("Sub", hdrGo.transform, uiLayer, font, "Drag | INS / F8", 10.5, CS.UnityEngine.Color(0.82, 0.90, 1.0, 0.92), CS.TMPro.TextAlignmentOptions.MidlineLeft, 12, -22, 260, 18)

        _gtaMakeButton("AlphaMinus", hdrGo.transform, uiLayer, font, "-", W - 96, -9, 26, 26, C_SLATE, C_TEXT, function()
            _G.SetGTAMenuAlpha((_G._GTAMenuState.alpha or 0.90) - 0.15)
        end)
        _gtaMakeButton("AlphaPlus", hdrGo.transform, uiLayer, font, "+", W - 66, -9, 26, 26, C_SLATE, C_TEXT, function()
            _G.SetGTAMenuAlpha((_G._GTAMenuState.alpha or 0.90) + 0.15)
        end)
        _gtaMakeButton("CloseBtn", hdrGo.transform, uiLayer, font, "X", W - 34, -9, 26, 26, C_CLOSE, C_TEXT, function()
            _G.ToggleGTAMenu(false)
        end)

        -- Tab Bar (4 clean tabs: SCOUT | RSS | QOL | UI)
        local pw = W - 20
        local tabDefs = {
            { id = "scout", label = "SCOUT" },
            { id = "rss",   label = "RSS" },
            { id = "qol",   label = "QOL" },
            { id = "ui",    label = "UI" },
        }
        local tabBtns = {}
        local tabW = math.floor((pw - 12) / #tabDefs)
        for ti, td in ipairs(tabDefs) do
            local tx = 10 + (ti - 1) * (tabW + 4)
            local _, _, tImg, tLbl = _gtaMakeButton("Tab_" .. td.id, rootGo.transform, uiLayer, font, td.label, tx, -50, tabW, 28, C_SLATE, C_TEXT, function()
                _G._GTAMenuState.tab = td.id
                if td.id == "scout" and #(_G._GTAMenuState.hqList or {}) == 0 then
                    _G.HeinZIndexLoadedHQs(_G._GTAMenuState.activeServerId)
                elseif td.id == "rss" then
                    pcall(_G.HeinZFindNearestRss, _G._GTAMenuState.rssType, _G._GTAMenuState.rssLevel, false)
                end
                pcall(_G.RefreshGTAMenuUI)
            end)
            tLbl.fontSize = 12
            tabBtns[td.id] = { img = tImg, lbl = tLbl }
        end

        -- Status Footer Strip
        local footGo = _gtaMakePanel("Footer", rootGo.transform, uiLayer, 0, -(H - 28), W, 28, C_FOOT)
        local _, footTmp = _gtaMakeLabel("FooterText", footGo.transform, uiLayer, font, st.statusText, 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 10, 0, W - 20, 28)

        -- =====================================================================
        -- TAB 1: SCOUT (State Picker + Rich HQ Filters + Snap + Map Layers)
        -- =====================================================================
        local scoutPane = _gtaMakePanel("Pane_scout", rootGo.transform, uiLayer, 10, -84, pw, H - 118, CS.UnityEngine.Color(0, 0, 0, 0))

        _gtaMakeLabel("LblState", scoutPane.transform, uiLayer, font, "<b>STATE</b>", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, 0, 46, 28)
        local _, stateInp = _gtaMakeInput("InputState", scoutPane.transform, uiLayer, font, "702", st.stateInput, 48, 0, 74, 28, function(val)
            _G._GTAMenuState.stateInput = tostring(val or "")
        end)
        _gtaMakeButton("BtnLoadState", scoutPane.transform, uiLayer, font, "Go & Load", 128, 0, 114, 28, C_ACCENT, C_TEXT, function()
            _G.HeinZGoToStateAndLoadHQs(_G._GTAMenuState.stateInput)
        end)
        _gtaMakeButton("BtnFullLoad", scoutPane.transform, uiLayer, font, "Full", 248, 0, 58, 28, C_SLATE, C_TEXT, function()
            if _G.TriggerFullMapLoad then pcall(_G.TriggerFullMapLoad, true) end
            _G._GTAMenuState.statusText = "Full state map load triggered."
            pcall(_G.RefreshGTAMenuUI)
        end)
        _gtaMakeButton("BtnHomeState", scoutPane.transform, uiLayer, font, "Home", 312, 0, pw - 312, 28, C_SLATE, C_TEXT, function()
            local p = LuaEntry and LuaEntry.Player
            local hSid = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or 0
            _G.HeinZGoToStateAndLoadHQs(hSid)
        end)

        local _, searchInp = _gtaMakeInput("InputSearch", scoutPane.transform, uiLayer, font, "Search name, [TAG], or x,y...", st.searchQuery, 0, -34, pw - 74, 28, function(val)
            _G.HeinZFilterHQSearch(val)
            pcall(_G.RefreshGTAMenuUI)
        end)
        _gtaMakeButton("BtnReindex", scoutPane.transform, uiLayer, font, "Index", pw - 68, -34, 68, 28, C_SLATE, C_TEXT, function()
            local cnt = _G.HeinZIndexLoadedHQs(_G._GTAMenuState.activeServerId)
            _G._GTAMenuState.statusText = string.format("Indexed %d HQs from memory.", cnt)
            pcall(_G.RefreshGTAMenuUI)
        end)

        -- Richer Filter Bar: Min HQ Lv | Shield Filter | Sort Mode
        _gtaMakeLabel("LblMinHq", scoutPane.transform, uiLayer, font, "Min HQ", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, -68, 46, 26)
        local _, minHqInp = _gtaMakeInput("InputMinHq", scoutPane.transform, uiLayer, font, "0", (st.minHqLv and st.minHqLv > 0) and tostring(st.minHqLv) or "", 48, -68, 46, 26, function(val)
            _G._GTAMenuState.minHqLv = math.max(0, math.floor(tonumber(val) or 0))
            _G.HeinZFilterHQSearch(nil)
            pcall(_G.RefreshGTAMenuUI)
        end)
        local _, _, _, shieldBtnTmp = _gtaMakeButton("BtnShieldFilter", scoutPane.transform, uiLayer, font, "Shield: ALL", 100, -68, 134, 26, C_SLATE, C_TEXT, function()
            local cur = _G._GTAMenuState.shieldFilter or "all"
            if cur == "all" then _G._GTAMenuState.shieldFilter = "open"
            elseif cur == "open" then _G._GTAMenuState.shieldFilter = "shielded"
            else _G._GTAMenuState.shieldFilter = "all" end
            _G.HeinZFilterHQSearch(nil)
            pcall(_G.RefreshGTAMenuUI)
        end)
        shieldBtnTmp.fontSize = 11
        local _, _, _, sortBtnTmp = _gtaMakeButton("BtnSortMode", scoutPane.transform, uiLayer, font, "Sort: HQ Lv", 240, -68, pw - 240, 26, C_SLATE, C_TEXT, function()
            local sm = _G._GTAMenuState.sortMode or "hq"
            if sm == "hq" then _G._GTAMenuState.sortMode = "arena"
            elseif sm == "arena" then _G._GTAMenuState.sortMode = "name"
            else _G._GTAMenuState.sortMode = "hq" end
            _G.HeinZFilterHQSearch(nil)
            pcall(_G.RefreshGTAMenuUI)
        end)
        sortBtnTmp.fontSize = 11

        -- 6 Crisp Clickable HQ Result Rows
        local resultRows = {}
        for ri = 1, 6 do
            local ry = -100 - (ri - 1) * 35
            local rowGo, _, rowImg, rowTmp = _gtaMakeButton("HQRow_" .. ri, scoutPane.transform, uiLayer, font, "", 0, ry, pw, 31, C_SLATE, C_TEXT, function()
                local curSt = _G._GTAMenuState
                local idx = ((curSt.page - 1) * curSt.pageSize) + ri
                local item = curSt.filtered and curSt.filtered[idx]
                if item then
                    local okJ = _G.HeinZSnapCameraToTile(item.x, item.y, item.serverId)
                    local ap = (item.arenaPower and item.arenaPower > 0) and item.arenaPower or (item.crossArenaPower or 0)
                    local tp = item.totalPower or 0
                    local intelStr = ""
                    if ap > 0 then
                        intelStr = " | AP " .. _hzFmtCompact(ap)
                    elseif tp > 0 then
                        intelStr = " | P " .. _hzFmtCompact(tp)
                    end
                    if item.winPct then
                        intelStr = intelStr .. string.format(" | W:%d%% L:~%d%%", item.winPct, item.lossPct or 0)
                    end
                    if item.scoutRss and (item.scoutRss.total or 0) > 0 then
                        intelStr = intelStr .. " | RSS " .. _hzFmtCompact(item.scoutRss.total)
                    end
                    curSt.statusText = string.format("%s (%d,%d)%s %s", item.name, item.x, item.y, intelStr, okJ and "[OK]" or "")
                    pcall(_G.RefreshGTAMenuUI)
                end
            end)
            rowTmp.alignment = CS.TMPro.TextAlignmentOptions.MidlineLeft
            rowTmp.fontSize = 11.5
            resultRows[ri] = { go = rowGo, tmp = rowTmp, img = rowImg }
        end

        -- Paging Bar
        local _, pageInfoTmp = _gtaMakeLabel("PageInfo", scoutPane.transform, uiLayer, font, "0 HQs", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.Center, 80, -314, pw - 160, 26)
        _gtaMakeButton("BtnPrevPage", scoutPane.transform, uiLayer, font, "< Prev", 0, -314, 76, 26, C_SLATE, C_TEXT, function()
            local curSt = _G._GTAMenuState
            if curSt.page > 1 then curSt.page = curSt.page - 1; pcall(_G.RefreshGTAMenuUI) end
        end)
        _gtaMakeButton("BtnNextPage", scoutPane.transform, uiLayer, font, "Next >", pw - 76, -314, 76, 26, C_SLATE, C_TEXT, function()
            local curSt = _G._GTAMenuState
            local maxP = math.max(1, math.ceil(#(curSt.filtered or {}) / curSt.pageSize))
            if curSt.page < maxP then curSt.page = curSt.page + 1; pcall(_G.RefreshGTAMenuUI) end
        end)

        -- Compact Map Layers Strip inside Scout
        _gtaMakeLabel("LblLayers", scoutPane.transform, uiLayer, font, "<b>MAP LAYERS</b>", 10.5, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, -348, pw, 18)
        local layerDefs = {
            { field = "masterEnabled", short = "Map",    world = true },
            { field = "showHQs",       short = "HQ",     world = true },
            { field = "showZombies",   short = "Mob",    world = true },
            { field = "showBoomers",   short = "Boomer", world = true },
            { field = "showResources", short = "Res",    world = true },
        }
        local mapRowTmps = {}
        local layW = math.floor((pw - 16) / #layerDefs)
        for li, ld in ipairs(layerDefs) do
            local lx = (li - 1) * (layW + 4)
            local _, _, lImg, lTmp = _gtaMakeButton("Layer_" .. ld.field, scoutPane.transform, uiLayer, font, ld.short, lx, -370, layW, 28, C_SLATE, C_TEXT, function()
                if _G._MasterToggles then
                    _G._MasterToggles[ld.field] = not _G._MasterToggles[ld.field]
                    if ld.world and _G.ApplyToggleChangeImmediate then
                        pcall(_G.ApplyToggleChangeImmediate)
                    else
                        pcall(_G.RefreshMasterOverlayUI)
                    end
                    _G._GTAMenuState.statusText = ld.short .. " layer -> " .. (_G._MasterToggles[ld.field] and "ON" or "OFF")
                    pcall(_G.RefreshGTAMenuUI)
                end
            end)
            lTmp.fontSize = 11
            mapRowTmps[ld.field] = { tmp = lTmp, img = lImg, short = ld.short }
        end

        -- =====================================================================
        -- TAB 2: RSS (Resource Type + Level + Formation + Find / Gather)
        -- =====================================================================
        local rssPane = _gtaMakePanel("Pane_rss", rootGo.transform, uiLayer, 10, -84, pw, H - 118, CS.UnityEngine.Color(0, 0, 0, 0))

        _gtaMakeLabel("LblRssType", rssPane.transform, uiLayer, font, "<b>RESOURCE TYPE</b>", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, 0, pw, 20)
        local rssDefs = {
            { id = "Food",        short = "Food" },
            { id = "Wood",        short = "Wood" },
            { id = "Electricity", short = "Elec" },
            { id = "Zent",        short = "Zent" },
            { id = "Diamonds",    short = "Diam" },
        }
        local rssTypeBtns = {}
        local rbw = math.floor((pw - 16) / #rssDefs)
        for ri, rd in ipairs(rssDefs) do
            local rx = (ri - 1) * (rbw + 4)
            local _, _, rImg, rTmp = _gtaMakeButton("RssType_" .. rd.id, rssPane.transform, uiLayer, font, rd.short, rx, -24, rbw, 30, C_SLATE, C_TEXT, function()
                _G._GTAMenuState.rssType = rd.id
                pcall(_G.HeinZFindNearestRss, rd.id, _G._GTAMenuState.rssLevel, false)
                pcall(_G.RefreshGTAMenuUI)
            end)
            rTmp.fontSize = 11.5
            rssTypeBtns[rd.id] = { img = rImg, tmp = rTmp }
        end

        _gtaMakeLabel("LblRssLv", rssPane.transform, uiLayer, font, "<b>TARGET LEVEL (1 - 10)</b>", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, -66, pw, 20)
        local rssLvInp = nil
        local function _setRssLv(newLv)
            local lv = math.max(1, math.min(10, math.floor(tonumber(newLv) or 8)))
            _G._GTAMenuState.rssLevel = lv
            if rssLvInp and not IsNull(rssLvInp) then pcall(function() rssLvInp.text = tostring(lv) end) end
            pcall(_G.HeinZFindNearestRss, _G._GTAMenuState.rssType, lv, false)
            pcall(_G.RefreshGTAMenuUI)
        end
        _gtaMakeButton("RssLvMinus", rssPane.transform, uiLayer, font, "-", 0, -90, 42, 30, C_SLATE, C_TEXT, function()
            _setRssLv((_G._GTAMenuState.rssLevel or 8) - 1)
        end)
        _, rssLvInp = _gtaMakeInput("InputRssLv", rssPane.transform, uiLayer, font, "8", tostring(st.rssLevel or 8), 48, -90, 74, 30, function(val)
            local n = tonumber(val)
            if n then
                _G._GTAMenuState.rssLevel = math.max(1, math.min(10, math.floor(n)))
                pcall(_G.HeinZFindNearestRss, _G._GTAMenuState.rssType, _G._GTAMenuState.rssLevel, false)
                pcall(_G.RefreshGTAMenuUI)
            end
        end)
        _gtaMakeButton("RssLvPlus", rssPane.transform, uiLayer, font, "+", 128, -90, 42, 30, C_SLATE, C_TEXT, function()
            _setRssLv((_G._GTAMenuState.rssLevel or 8) + 1)
        end)
        _gtaMakeButton("RssLvQ6", rssPane.transform, uiLayer, font, "Lv 6", 184, -90, 58, 30, C_SLATE, C_TEXT, function() _setRssLv(6) end)
        _gtaMakeButton("RssLvQ8", rssPane.transform, uiLayer, font, "Lv 8", 248, -90, 58, 30, C_SLATE, C_TEXT, function() _setRssLv(8) end)
        _gtaMakeButton("RssLvQ10", rssPane.transform, uiLayer, font, "Lv 10", 312, -90, pw - 312, 30, C_SLATE, C_TEXT, function() _setRssLv(10) end)

        _gtaMakeLabel("LblRssForm", rssPane.transform, uiLayer, font, "<b>FORMATION</b>", 11, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, -132, pw, 20)
        local formDefs = {
            { id = 0, label = "AUTO" },
            { id = 1, label = "F1" },
            { id = 2, label = "F2" },
            { id = 3, label = "F3" },
            { id = 4, label = "F4" },
        }
        local rssFormBtns = {}
        local fbw = math.floor((pw - 16) / #formDefs)
        for fi, fd in ipairs(formDefs) do
            local fx = (fi - 1) * (fbw + 4)
            local _, _, fImg, fTmp = _gtaMakeButton("RssForm_" .. fd.id, rssPane.transform, uiLayer, font, fd.label, fx, -156, fbw, 30, C_SLATE, C_TEXT, function()
                _G._GTAMenuState.rssForm = fd.id
                pcall(_G.RefreshGTAMenuUI)
            end)
            fTmp.fontSize = 11.5
            rssFormBtns[fd.id] = { img = fImg, tmp = fTmp }
        end

        local rssCard = _gtaMakePanel("RssPreviewCard", rssPane.transform, uiLayer, 0, -198, pw, 54, C_CARD)
        local _, rssPrevTmp = _gtaMakeLabel("RssPreviewTxt", rssCard.transform, uiLayer, font, st.rssPreview, 11.5, C_TEXT, CS.TMPro.TextAlignmentOptions.MidlineLeft, 10, 0, pw - 20, 54)

        local actW = math.floor((pw - 8) / 2)
        _gtaMakeButton("BtnRssFind", rssPane.transform, uiLayer, font, "FIND & SNAP", 0, -264, actW, 36, C_SLATE, C_TEXT, function()
            pcall(_G.HeinZFindNearestRss, _G._GTAMenuState.rssType, _G._GTAMenuState.rssLevel, true)
            pcall(_G.RefreshGTAMenuUI)
        end)
        _gtaMakeButton("BtnRssGather", rssPane.transform, uiLayer, font, "GATHER NOW", actW + 8, -264, pw - actW - 8, 36, C_ACCENT, C_TEXT, function()
            pcall(_G.HeinZSendGatherMarch, _G._GTAMenuState.rssType, _G._GTAMenuState.rssLevel, _G._GTAMenuState.rssForm)
            pcall(_G.RefreshGTAMenuUI)
        end)
        _gtaMakeButton("BtnRssScanArea", rssPane.transform, uiLayer, font, "Scan Map Tiles (Full Load)", 0, -308, pw, 32, C_SLATE, C_TEXT, function()
            if _G.TriggerFullMapLoad then pcall(_G.TriggerFullMapLoad, true) end
            _G._GTAMenuState.statusText = "Full map scan started; press Find & Snap in a moment."
            pcall(_G.RefreshGTAMenuUI)
        end)

        -- =====================================================================
        -- TAB 3: QOL (Instant 1-Click Commands - Zero Paid Spend)
        -- =====================================================================
        local qolPane = _gtaMakePanel("Pane_qol", rootGo.transform, uiLayer, 10, -84, pw, H - 118, CS.UnityEngine.Color(0, 0, 0, 0))
        _gtaMakeLabel("LblQolHead", qolPane.transform, uiLayer, font, "<b>INSTANT COMMANDS (100% FREE)</b>", 10.5, C_MUTED, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, 0, pw, 20)

        local qolCmds = {
            { id = "ally_help",    label = "Alliance Help All" },
            { id = "ally_gifts",   label = "Claim Alliance Gifts" },
            { id = "ally_donate",  label = "Free Tech Donate" },
            { id = "vip_free",     label = "Free Weekly / VIP" },
            { id = "snap_home",    label = "Snap to My HQ" },
            { id = "toggle_scene", label = "World / City View" },
            { id = "save_cache",   label = "Save Map Cache" },
            { id = "close_popups", label = "Close Popups" },
        }
        local colW = math.floor((pw - 8) / 2)
        for qi, qc in ipairs(qolCmds) do
            local col = (qi - 1) % 2
            local row = math.floor((qi - 1) / 2)
            local qx = col * (colW + 8)
            local qy = -26 - row * 44
            local _, _, _, qTmp = _gtaMakeButton("QoL_" .. qc.id, qolPane.transform, uiLayer, font, qc.label, qx, qy, colW, 38, C_SLATE, C_TEXT, function()
                pcall(_G.HeinZRunQoLCommand, qc.id)
                pcall(_G.RefreshGTAMenuUI)
            end)
            qTmp.fontSize = 11.5
        end

        local qolCard = _gtaMakePanel("QoLInfoCard", qolPane.transform, uiLayer, 0, -212, pw, 92, C_CARD)
        local _, qolInfoTmp = _gtaMakeLabel("QoLInfoTxt", qolCard.transform, uiLayer, font, "Account Status", 11.5, C_MUTED, CS.TMPro.TextAlignmentOptions.TopLeft, 10, -8, pw - 20, 78)

        -- =====================================================================
        -- TAB 4: UI (Opacity, Scale, HUD Bar, Reset Position & Hotkeys)
        -- =====================================================================
        local uiPane = _gtaMakePanel("Pane_ui", rootGo.transform, uiLayer, 10, -84, pw, H - 118, CS.UnityEngine.Color(0, 0, 0, 0))
        local _, alphaLbl = _gtaMakeLabel("AlphaVal", uiPane.transform, uiLayer, font, "Menu Opacity: 90%", 11.5, C_TEXT, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, 0, pw, 22)
        local presets = { 0.30, 0.50, 0.70, 0.85, 1.00 }
        local alphaBtns = {}
        local pbW = math.floor((pw - 16) / #presets)
        for pi, pv in ipairs(presets) do
            local _, _, aImg = _gtaMakeButton("AlphaP_" .. pi, uiPane.transform, uiLayer, font, string.format("%d%%", math.floor(pv * 100)), (pi - 1) * (pbW + 4), -26, pbW, 30, C_SLATE, C_TEXT, function()
                _G.SetGTAMenuAlpha(pv)
                _G._GTAMenuState.statusText = string.format("Menu opacity set to %d%%", math.floor(pv * 100))
            end)
            alphaBtns[pi] = { img = aImg, val = pv }
        end

        local _, scaleLbl = _gtaMakeLabel("ScaleVal", uiPane.transform, uiLayer, font, "Overlay Scale: 92%", 11.5, C_TEXT, CS.TMPro.TextAlignmentOptions.MidlineLeft, 0, -68, pw, 22)
        local scalePresets = { 0.80, 0.90, 1.00, 1.10 }
        local scaleBtns = {}
        local sbW = math.floor((pw - 12) / #scalePresets)
        for si, sv in ipairs(scalePresets) do
            local _, _, sImg = _gtaMakeButton("ScaleP_" .. si, uiPane.transform, uiLayer, font, string.format("%d%%", math.floor(sv * 100)), (si - 1) * (sbW + 4), -94, sbW, 30, C_SLATE, C_TEXT, function()
                _G.SetGTAMenuScale(sv)
            end)
            scaleBtns[si] = { img = sImg, val = sv }
        end

        local _, _, hudBarImg, hudBarTmp = _gtaMakeButton("UiToggleHudBar", uiPane.transform, uiLayer, font, "Top HUD Bar: ON", 0, -138, actW, 32, C_SLATE, C_TEXT, function()
            if _G._MasterToggles then
                _G._MasterToggles.showOverlay = (_G._MasterToggles.showOverlay == false)
                pcall(_G.RefreshMasterOverlayUI)
                _G._GTAMenuState.statusText = "Top HUD Bar -> " .. (_G._MasterToggles.showOverlay ~= false and "ON" or "OFF")
                pcall(_G.RefreshGTAMenuUI)
            end
        end)
        hudBarTmp.fontSize = 11.5
        _gtaMakeButton("UiResetPos", uiPane.transform, uiLayer, font, "Reset Position", actW + 8, -138, pw - actW - 8, 32, C_SLATE, C_TEXT, function()
            _G._GTAMenuState.posX = 18
            _G._GTAMenuState.posY = -44
            if _G._GTAMenuWidgets and _G._GTAMenuWidgets.rootRt then
                _G._GTAMenuWidgets.rootRt.anchoredPosition = CS.UnityEngine.Vector2(18, -44)
            end
            _G._GTAMenuState.statusText = "Menu position reset to top-left."
            pcall(_G.RefreshGTAMenuUI)
        end)

        local _, _, warOptImg, warOptTmp = _gtaMakeButton("UiToggleWarOpt", uiPane.transform, uiLayer, font, "War Smooth Optimizer: AUTO", 0, -176, pw, 30, C_ON, C_TEXT, function()
            if _G._MasterToggles then
                local cur = tostring(_G._MasterToggles.warSmooth or "auto")
                local nxt = (cur == "auto" or cur == "true") and "max" or (cur == "max" and "off" or "auto")
                _G._MasterToggles.warSmooth = nxt
                if _G._MasterTickBattleOptimizer then pcall(_G._MasterTickBattleOptimizer, true) end
                pcall(_G.RefreshMasterOverlayUI)
                local lbl = (nxt == "max") and "MAX WAR (Locked Ultra-Smooth)" or (nxt == "auto" and "AUTO (Battle-Aware)" or "OFF")
                _G._GTAMenuState.statusText = "War Smooth Optimizer -> " .. lbl
                pcall(_G.RefreshGTAMenuUI)
            end
        end)
        warOptTmp.fontSize = 11.5

        local hkCard = _gtaMakePanel("HotkeysCard", uiPane.transform, uiLayer, 0, -214, pw, 118, C_CARD)
        _gtaMakeLabel("HotkeysHelp", hkCard.transform, uiLayer, font, "<b>CONTROLS & HOTKEYS</b>\n[INS] / [F8]   Open or Close Menu  |  [Home] Top HUD Bar\n[F1 - F5]      Map Overhaul & Layers\n[F6]           Full State Map Load\n[F7]           Toggle War Smooth Battle Optimizer", 11.0, C_MUTED, CS.TMPro.TextAlignmentOptions.TopLeft, 10, -8, pw - 20, 104)

        _G._GTAMenuRootGo = rootGo
        _G._GTAMenuCanvasGroup = cg
        _G._GTAMenuWidgets = {
            rootRt = rRt,
            hdrRt = hdrRt,
            width = W,
            height = H,
            hdrTitle = hdrTitle,
            hdrSub = hdrSub,
            tabBtns = tabBtns,
            footTmp = footTmp,
            panes = { scout = scoutPane, rss = rssPane, qol = qolPane, ui = uiPane },
            stateInp = stateInp,
            searchInp = searchInp,
            minHqInp = minHqInp,
            shieldBtnTmp = shieldBtnTmp,
            sortBtnTmp = sortBtnTmp,
            resultRows = resultRows,
            pageInfoTmp = pageInfoTmp,
            mapRowTmps = mapRowTmps,
            rssTypeBtns = rssTypeBtns,
            rssFormBtns = rssFormBtns,
            rssPrevTmp = rssPrevTmp,
            qolInfoTmp = qolInfoTmp,
            alphaLbl = alphaLbl,
            alphaBtns = alphaBtns,
            scaleLbl = scaleLbl,
            warOptImg = warOptImg,
            warOptTmp = warOptTmp,
            scaleBtns = scaleBtns,
            hudBarImg = hudBarImg,
            hudBarTmp = hudBarTmp,
        }
    end

    if not rootGo.activeSelf then rootGo:SetActive(true) end
    rootGo.transform:SetAsLastSibling()

    local cg = _G._GTAMenuCanvasGroup
    if cg and not IsNull(cg) then cg.alpha = st.alpha or 0.90 end

    local w = _G._GTAMenuWidgets
    if not w then return end

    -- Header & footer
    local sidTxt = (st.activeServerId and st.activeServerId > 0) and ("S" .. tostring(st.activeServerId)) or "Current"
    w.hdrSub.text = string.format("Drag  |  %s  |  %d%%  |  [INS/F8]", sidTxt, math.floor((st.alpha or 0.90) * 100))
    w.footTmp.text = tostring(st.statusText or "")

    -- Active tab highlight & pane visibility
    for tid, paneGo in pairs(w.panes) do
        local isAct = (tid == st.tab)
        if paneGo and not IsNull(paneGo) and paneGo.activeSelf ~= isAct then
            paneGo:SetActive(isAct)
        end
        local tb = w.tabBtns[tid]
        if tb and tb.img and not IsNull(tb.img) then
            tb.img.color = isAct and C_ACCENT or C_SLATE
        end
    end

    -- SCOUT tab live refresh
    if st.tab == "scout" then
        local shF = st.shieldFilter or "all"
        if w.shieldBtnTmp then
            w.shieldBtnTmp.text = (shF == "open" and "Shield: OPEN") or (shF == "shielded" and "Shield: SHD") or "Shield: ALL"
        end
        if w.sortBtnTmp then
            w.sortBtnTmp.text = (st.sortMode == "name" and "Sort: Name") or (st.sortMode == "arena" and "Sort: Arena") or "Sort: HQ Lv"
        end
        local list = st.filtered or {}
        local total = #list
        local maxP = math.max(1, math.ceil(total / (st.pageSize or 6)))
        if st.page > maxP then st.page = maxP end
        local startIdx = (st.page - 1) * (st.pageSize or 6)
        w.pageInfoTmp.text = string.format("%d HQs  (Pg %d/%d)", total, st.page, maxP)
        for ri = 1, 6 do
            local row = w.resultRows[ri]
            local item = list[startIdx + ri]
            if item then
                if not row.go.activeSelf then row.go:SetActive(true) end
                local tagPart = (item.tag and item.tag ~= "") and ("[" .. item.tag .. "] ") or ""
                local shPart = item.shielded and "<color=#94A3B8>SHD</color>" or "<color=#86EFAC>OPEN</color>"
                local ap = (item.arenaPower and item.arenaPower > 0) and item.arenaPower or (item.crossArenaPower or 0)
                local tp = item.totalPower or 0
                local midPart = string.format("(%d,%d)", item.x, item.y)
                if ap > 0 then
                    midPart = "AP:" .. _hzFmtCompact(ap) .. (item.winPct and string.format(" %d%%W", item.winPct) or "")
                elseif tp > 0 then
                    midPart = "P:" .. _hzFmtCompact(tp) .. (item.winPct and string.format(" %d%%W", item.winPct) or "")
                elseif item.scoutRss and (item.scoutRss.total or 0) > 0 then
                    midPart = "RSS:" .. _hzFmtCompact(item.scoutRss.total)
                end
                row.tmp.text = string.format(" %s<b>%s</b>  HQ%d  %s  %s", tagPart, item.name, item.lv, midPart, shPart)
            else
                if row.go.activeSelf then row.go:SetActive(false) end
            end
        end
        if _G._MasterToggles and w.mapRowTmps then
            for field, info in pairs(w.mapRowTmps) do
                local on = (_G._MasterToggles[field] ~= false)
                info.tmp.text = info.short .. (on and " *" or "")
                if info.img and not IsNull(info.img) then
                    info.img.color = on and C_ON or C_SLATE
                end
            end
        end
    elseif st.tab == "rss" then
        for rid, b in pairs(w.rssTypeBtns or {}) do
            if b.img and not IsNull(b.img) then
                b.img.color = (rid == st.rssType) and C_ACCENT or C_SLATE
            end
        end
        for fid, b in pairs(w.rssFormBtns or {}) do
            if b.img and not IsNull(b.img) then
                b.img.color = (fid == (st.rssForm or 0)) and C_ACCENT or C_SLATE
            end
        end
        if w.rssPrevTmp then
            w.rssPrevTmp.text = tostring(st.rssPreview or "")
        end
    elseif st.tab == "qol" then
        if w.qolInfoTmp then
            local p = LuaEntry and LuaEntry.Player
            local hx, hy = _hzGetMyHomeXY()
            local homeSid = (p and p.GetSelfServerId and tonumber(p:GetSelfServerId() or 0)) or 0
            local shSec = 0
            pcall(function()
                local pe = p and (p.protectEndTime or (p.GetProtectEndTime and p:GetProtectEndTime())) or 0
                shSec = math.max(0, (tonumber(pe) or 0) - os.time())
            end)
            local shTxt = shSec > 0 and string.format("%dh %dm left", math.floor(shSec / 3600), math.floor((shSec % 3600) / 60)) or "UNSHIELDED"
            local freeF, totF = 0, 0
            pcall(function()
                local af = DataCenter and DataCenter.ArmyFormationDataManager
                local list = af and (af.ArmyFormationList or (af.GetArmyFormationList and af:GetArmyFormationList())) or nil
                if type(list) == "table" then
                    for _, f in pairs(list) do
                        if type(f) == "table" and f.uuid then
                            totF = totF + 1
                            if (tonumber(f.state or 0) or 0) == 0 then freeF = freeF + 1 end
                        end
                    end
                end
            end)
            w.qolInfoTmp.text = string.format("<b>ACCOUNT STATUS</b>\nHome State: S%d   |   HQ: (%d, %d)\nPeace Shield: %s\nFormations: %d / %d Free", homeSid, hx, hy, shTxt, freeF, totF)
        end
    elseif st.tab == "ui" then
        if w.alphaLbl then
            w.alphaLbl.text = string.format("<b>Menu Opacity:</b> %d%%", math.floor((st.alpha or 0.90) * 100))
        end
        for _, ab in ipairs(w.alphaBtns or {}) do
            if ab.img and not IsNull(ab.img) then
                ab.img.color = (math.abs((st.alpha or 0.90) - ab.val) < 0.04) and C_ACCENT or C_SLATE
            end
        end
        if w.scaleLbl then
            w.scaleLbl.text = string.format("<b>Overlay Scale:</b> %d%%", math.floor((st.uiScale or 0.92) * 100))
        end
        for _, sb in ipairs(w.scaleBtns or {}) do
            if sb.img and not IsNull(sb.img) then
                sb.img.color = (math.abs((st.uiScale or 0.92) - sb.val) < 0.04) and C_ACCENT or C_SLATE
            end
        end
        if w.hudBarTmp and w.hudBarImg then
            local barOn = (_G._MasterToggles and _G._MasterToggles.showOverlay ~= false)
            w.hudBarTmp.text = "Top HUD Bar: " .. (barOn and "ON" or "OFF")
            w.hudBarImg.color = barOn and C_ON or C_SLATE
        end
        if w.warOptTmp and w.warOptImg then
            local wm = tostring((_G._MasterToggles and _G._MasterToggles.warSmooth) or "auto")
            if wm == "true" then wm = "auto" elseif wm == "false" then wm = "off" end
            local ct = tonumber(_G._MasterCombatTier) or 0
            local tierLbl = (wm == "off") and "OFF" or (wm == "max" and "MAX LOCKED" or (ct >= 2 and "AUTO (MAX)" or (ct == 1 and "AUTO (WAR)" or "AUTO")))
            w.warOptTmp.text = "War Smooth Optimizer: " .. tierLbl
            w.warOptImg.color = (wm == "off") and C_SLATE or ((wm == "max" or ct >= 1) and C_ACCENT or C_ON)
        end
    end
end

-- Shared spatial visibility & toggle filter (used by ApplyLastZWorldMaster, ApplyToggleChangeImmediate, and runCameraStreamer)
function _G.ShouldBuildPointNow(selfMgr, pointIndex, entry, camX, camY, isEvictCheck)
    if type(entry) ~= "table" then return false end
    local toggles = _G._MasterToggles
    local px = entry._px
    local py = entry._py
    if px == nil or py == nil then
        px, py = FastIndexToXY(pointIndex)
        entry._px = px
        entry._py = py
    end
    local dist = math.max(math.abs(px - camX), math.abs(py - camY))

    if toggles and toggles.masterEnabled == false then
        return dist <= (isEvictCheck and 48 or 38)
    end

    local pi = entry.pointInfo
    if not pi then
        return dist <= (isEvictCheck and 110 or 80)
    end

    local pType = entry.pointType or pi.PointType or pi.pointType or -1
    if pType == 4 then
        local mCat = GetMonsterCategory(entry)
        if mCat == "BOOMER" or mCat == "BOSS" then
            if toggles and toggles.showBoomers == false then return false end
            return true
        else
            if toggles and toggles.showZombies == false then return false end
            return true
        end
    elseif pType == 7 then
        if toggles and toggles.showResources == false then return false end
        return true
    elseif pType == 6 then
        if toggles and toggles.showHQs == false then return false end
        return true
    end

    -- All point types (HQs, Resources, Zombies, Boomers, Radar 22, Cities 11, Alliance 15, Treasures): 100% corner-to-corner globally visible!
    return true
end

local HYSTERESIS_COOLDOWN = 0.35
_G._lastStableBand = _G._lastStableBand or "NEAR"
_G._lastBandSwitchTime = _G._lastBandSwitchTime or 0

local function GetHysteresisLod(rawLod)
    local now = CS.UnityEngine.Time.unscaledTime
    local curBand = _G._lastStableBand
    if curBand == "NEAR" then
        if rawLod >= 4 or (rawLod == 3 and (now - _G._lastBandSwitchTime) >= HYSTERESIS_COOLDOWN) then
            _G._lastStableBand = "FAR"
            _G._lastBandSwitchTime = now
            return math.max(3, rawLod)
        else
            return math.min(2, rawLod)
        end
    else
        if rawLod <= 1 or (rawLod == 2 and (now - _G._lastBandSwitchTime) >= HYSTERESIS_COOLDOWN) then
            _G._lastStableBand = "NEAR"
            _G._lastBandSwitchTime = now
            return math.min(2, rawLod)
        else
            return math.max(3, rawLod)
        end
    end
end

local _camTileCacheFrame = -1
local _camTileCacheMgr = nil
local _camTileCacheX, _camTileCacheY = nil, nil

local _camZoomCacheFrame = -1
local _camZoomCacheVal = nil
local _camZoomCacheHasCam = false

local function GetActualCameraTilePos(mgr, ws)
    local timeApi = CS and CS.UnityEngine and CS.UnityEngine.Time
    local curFrame = timeApi and timeApi.frameCount or nil
    if curFrame ~= nil and curFrame > 0 and curFrame == _camTileCacheFrame and _camTileCacheMgr == mgr and _camTileCacheX ~= nil and _camTileCacheY ~= nil then
        return _camTileCacheX, _camTileCacheY
    end
    local csWorld = CS.SceneManager and CS.SceneManager.World
    if csWorld and not IsNull(csWorld) and SceneUtils and SceneUtils.WorldToTileXZ and ForceChangeScene then
        local ok, wx, wy, wz = pcall(csWorld.GetCurTarget, csWorld)
        if ok and wx and wz and (wx > 0 or wz > 0) then
            if mgr and mgr.curCameraTarget and mgr.curCameraTarget.Set then
                mgr.curCameraTarget:Set(wx, wy, wz)
            end
            local tx, ty = SceneUtils.WorldToTileXZ(wx, wz, ForceChangeScene.World)
            if tx and ty and tx >= 0 and ty >= 0 then
                _G._lastValidCamX = tx
                _G._lastValidCamY = ty
                if curFrame ~= nil and curFrame > 0 then
                    _camTileCacheFrame = curFrame
                    _camTileCacheMgr = mgr
                    _camTileCacheX = tx
                    _camTileCacheY = ty
                end
                return tx, ty
            end
        end
    end
    local mainCam = CS and CS.UnityEngine and CS.UnityEngine.Camera and CS.UnityEngine.Camera.main
    if not IsNull(mainCam) and SceneUtils and SceneUtils.WorldToTileXZ and ForceChangeScene then
        local pos = mainCam.transform.position
        local fwd = mainCam.transform.forward
        if fwd.y ~= 0 then
            local t = -pos.y / fwd.y
            local gx = pos.x + fwd.x * t
            local gz = pos.z + fwd.z * t
            local tx, ty = SceneUtils.WorldToTileXZ(gx, gz, ForceChangeScene.World)
            if tx and ty and tx >= 0 and ty >= 0 then
                _G._lastValidCamX = tx
                _G._lastValidCamY = ty
                if curFrame ~= nil and curFrame > 0 then
                    _camTileCacheFrame = curFrame
                    _camTileCacheMgr = mgr
                    _camTileCacheX = tx
                    _camTileCacheY = ty
                end
                return tx, ty
            end
        end
    end
    if mgr and mgr.curCameraTarget and (mgr.curCameraTarget.x > 0 or mgr.curCameraTarget.z > 0) and SceneUtils and SceneUtils.WorldToTileXZ and ForceChangeScene then
        local tx, ty = SceneUtils.WorldToTileXZ(mgr.curCameraTarget.x, mgr.curCameraTarget.z, ForceChangeScene.World)
        if tx and ty and tx > 0 and ty > 0 then
            _G._lastValidCamX = tx
            _G._lastValidCamY = ty
            if curFrame ~= nil and curFrame > 0 then
                _camTileCacheFrame = curFrame
                _camTileCacheMgr = mgr
                _camTileCacheX = tx
                _camTileCacheY = ty
            end
            return tx, ty
        end
    end
    if _G._lastValidCamX and _G._lastValidCamY then
        return _G._lastValidCamX, _G._lastValidCamY
    end
    if mgr and mgr.reqPos and mgr.reqPos.x and mgr.reqPos.x > 0 then
        return mgr.reqPos.x, mgr.reqPos.y
    end
    return 500, 500
end

local function GetCameraZoom(ws, mgr)
    local timeApi = CS and CS.UnityEngine and CS.UnityEngine.Time
    local curFrame = timeApi and timeApi.frameCount or nil
    if curFrame ~= nil and curFrame > 0 and curFrame == _camZoomCacheFrame and _camZoomCacheVal ~= nil then
        return _camZoomCacheVal, _camZoomCacheHasCam
    end
    local z = nil
    local hasRealCam = false
    local cam = ws and ws.Camera
    if cam then
        if type(cam.GetZoom) == "function" then
            local okZ, zv = pcall(cam.GetZoom, cam)
            if okZ and type(zv) == "number" and zv > 0 then z = zv; hasRealCam = true end
        end
        if not z and type(cam.GetCamDist) == "function" then
            local okD, dv = pcall(cam.GetCamDist, cam)
            if okD and type(dv) == "number" and dv > 0 then z = dv; hasRealCam = true end
        end
        if not z and type(cam.GetLodDistance) == "function" then
            local okL, lv = pcall(cam.GetLodDistance, cam)
            if okL and type(lv) == "number" and lv > 0 then z = lv; hasRealCam = true end
        end
        if not z and type(cam.camZoom) == "number" and cam.camZoom > 0 then
            z = cam.camZoom; hasRealCam = true
        elseif not z and cam.touchCamera then
            local okTcZ, tcZ = pcall(function() return cam.touchCamera.CamZoom or cam.touchCamera.camZoom end)
            if okTcZ and type(tcZ) == "number" and tcZ > 0 then
                z = tcZ; hasRealCam = true
            end
        end
    end
    if not z then
        local curLod = (mgr and tonumber(mgr.lodLv)) or 4
        local lodArr = cam and cam.LodArray
        if type(lodArr) == "table" and tonumber(lodArr[curLod]) then
            z = tonumber(lodArr[curLod])
            hasRealCam = (cam ~= nil)
        else
            local fallbackLodZoom = { [1]=150, [2]=240, [3]=500, [4]=800, [5]=1200, [6]=2200, [7]=4100, [8]=5000, [9]=6000, [10]=7001 }
            z = fallbackLodZoom[curLod] or math.max(500, curLod * 650)
        end
    end
    if curFrame ~= nil and curFrame > 0 then
        _camZoomCacheFrame = curFrame
        _camZoomCacheVal = z
        _camZoomCacheHasCam = hasRealCam
    end
    return z, hasRealCam
end

local function ComputeAdaptiveIconScale(baseSize, camZoom)
    local z = tonumber(camZoom)
    if type(z) ~= "number" or z ~= z then z = 800 end
    if z < 150 then
        z = 150
    elseif z > 7001 then
        z = 7001
    end
    local mult
    if z <= 800 then
        mult = math.max(0.85, (z / 650.0) ^ 0.85)
    elseif z <= 1200 then
        mult = 1.19 + (z - 800.0) * (1.80 - 1.19) / 400.0
    else
        mult = math.min(14.0, 1.80 + (z - 1200.0) * 0.0013)
    end
    local bs = tonumber(baseSize)
    if type(bs) ~= "number" or bs ~= bs then bs = 1.0 end
    local s = bs * mult
    return CS.UnityEngine.Vector3(s, s, 1.0)
end

local function GetMasterRefCache()
    local rc = _G._MasterReflectionCache
    if rc then return rc end
    local flags = CS.System.Reflection.BindingFlags
    local toInt = CS.System.Convert.ToInt32
    local allFlags = toInt(flags.Public) + toInt(flags.NonPublic) + toInt(flags.Instance)
    local boxedInts = {}
    for idx = 1, 12 do
        boxedInts[idx] = toInt(idx)
    end
    rc = {
        allFlags = allFlags,
        toInt = toInt,
        boxedInts = boxedInts,
        boxed2048 = toInt(2048),
        shadowField = nil,
        shadowVal2048 = nil,
        zoomParamsField = nil,
        adjSettingsField = nil,
        adjTargetsField = nil,
        adjShowLodsField = nil,
        typeAnimator = typeof(CS.UnityEngine.Animator),
        typeParticle = typeof(CS.UnityEngine.ParticleSystem),
        typeRenderer = typeof(CS.UnityEngine.Renderer),
        typeAutoAdjustLod = typeof(CS.AutoAdjustLod),
        cullTransform = CS.UnityEngine.AnimatorCullingMode.CullUpdateTransforms,
        particlePause = CS.UnityEngine.ParticleSystemCullingMode.Pause,
        shadowOff = CS.UnityEngine.Rendering.ShadowCastingMode.Off,
        vecScale25 = CS.UnityEngine.Vector3(2.5, 2.5, 2.5),
        vecOne = CS.UnityEngine.Vector3.one,
    }
    _G._MasterReflectionCache = rc
    return rc
end

-- =============================================================================
-- MAIN UI RIGHT-SIDE EVENT BUTTON PROTECTION + ZERO-LAG CROSS-STATE WAR ENGINE
-- =============================================================================
local function _hzSetUpvalueByName(fn, targetName, newVal)
    if type(fn) ~= "function" or not debug or not debug.getupvalue or not debug.setupvalue then
        return false
    end
    for i = 1, 32 do
        local name = debug.getupvalue(fn, i)
        if not name then break end
        if name == targetName then
            pcall(debug.setupvalue, fn, i, newVal)
            return true
        end
    end
    return false
end

local function _hzIsSelfOrSelfFightMarch(marchUuid)
    if not marchUuid or marchUuid == 0 then return false end
    local wmdm = DataCenter and DataCenter.WorldMarchDataManager
    local bpl = DataCenter and DataCenter.BattlePresentationLodManager
    if bpl and type(bpl.IsBattleFocusRelated) == "function" then
        local okR, rel = pcall(bpl.IsBattleFocusRelated, bpl, marchUuid)
        if okR and rel == true then return true end
    end
    if wmdm and type(wmdm.ownerMarches) == "table" and wmdm.ownerMarches[marchUuid] then
        return true
    end
    if wmdm and type(wmdm.GetMarch) == "function" then
        local okM, m = pcall(wmdm.GetMarch, wmdm, marchUuid)
        if okM and type(m) == "table" then
            local myUid = LuaEntry and LuaEntry.Player and tostring(LuaEntry.Player.uid or "")
            if myUid and myUid ~= "" and tostring(m.uid or m.ownerUid or "") == myUid then
                return true
            end
        end
    end
    return false
end

function _G._MasterReconcileRightEventButtons()
    pcall(function()
        local uim = UIManager and UIManager.GetInstance and UIManager:GetInstance()
        local mainUi = uim and uim.GetWindow and uim:GetWindow("MainUI_SU")
        local rl = mainUi and mainUi.View and mainUi.View.rightLayer
        if not rl then return end

        local cls = getmetatable(rl) and getmetatable(rl).__index
        local modCls = package.loaded and package.loaded["UI.MainUI_SU.Component.UIPVEMainRight.UIPVEMainRight"]
        local targets = {}
        if type(cls) == "table" then targets[#targets + 1] = cls end
        if type(modCls) == "table" and modCls ~= cls then targets[#targets + 1] = modCls end

        for _, tCls in ipairs(targets) do
            if not tCls._hzEventBtnHookedV1 then
                tCls._hzEventBtnHookedV1 = true
                if type(tCls.UpdateLod) == "function" then
                    local origUpdateLod = tCls.UpdateLod
                    tCls._hzOrigUpdateLod = origUpdateLod
                    tCls.UpdateLod = function(selfRl, lod, ...)
                        local r = origUpdateLod(selfRl, lod, ...)
                        -- Keep right-side event buttons (Event Center, Hot Events, VS Duel, Season, State Ruler, etc.)
                        -- visible in City and across normal/tactical World zoom (lod <= 4); only hide at ultra-far map (lod >= 5).
                        pcall(function()
                            local inWorld = (SceneManager and SceneManager.CurrSceneID == 2)
                            local numLod = tonumber(lod) or 1
                            local userFolded = (selfRl.showActivityBtn1 and not IsNull(selfRl.showActivityBtn1) and selfRl.showActivityBtn1.activeSelf == true)
                            if (not userFolded) and selfRl.volcanoSimpleModeActive ~= true and ((not inWorld) or numLod <= 4) then
                                if type(selfRl.SetActivityEntranceRootsActive) == "function" then
                                    selfRl:SetActivityEntranceRootsActive(true)
                                end
                            end
                        end)
                        return r
                    end
                end
                if type(tCls.SetVolcanoSimpleModeActive) == "function" then
                    local origSetVolcano = tCls.SetVolcanoSimpleModeActive
                    tCls._hzOrigSetVolcanoSimpleMode = origSetVolcano
                    tCls.SetVolcanoSimpleModeActive = function(selfRl, active, ...)
                        -- Prevent automatic stutter/combat SimpleMode from hiding right-side event buttons outside Volcano War.
                        if active == true then
                            local smm = DataCenter and DataCenter.SimpleModeManager
                            local inVolcano = false
                            if smm and type(smm.IsVolcanoSimpleModeScene) == "function" then
                                local okV, resV = pcall(smm.IsVolcanoSimpleModeScene, smm)
                                inVolcano = (okV and resV == true)
                            end
                            if not inVolcano then
                                return origSetVolcano(selfRl, false, ...)
                            end
                        end
                        return origSetVolcano(selfRl, active, ...)
                    end
                end
            end
        end

        -- Immediate live reconciliation: restore event buttons if stranded hidden in City or lod <= 4
        local inWorld = (SceneManager and SceneManager.CurrSceneID == 2)
        local curLod = tonumber(rl.lod) or (DataCenter and DataCenter.WorldPointManager and tonumber(DataCenter.WorldPointManager.lodLv)) or 1
        local userFolded = (rl.showActivityBtn1 and not IsNull(rl.showActivityBtn1) and rl.showActivityBtn1.activeSelf == true)
        if rl.volcanoSimpleModeActive == true then
            local smm = DataCenter and DataCenter.SimpleModeManager
            local inVolcano = false
            if smm and type(smm.IsVolcanoSimpleModeScene) == "function" then
                local okV, resV = pcall(smm.IsVolcanoSimpleModeScene, smm)
                inVolcano = (okV and resV == true)
            end
            if not inVolcano and type(rl.SetVolcanoSimpleModeActive) == "function" then
                pcall(rl.SetVolcanoSimpleModeActive, rl, false)
            end
        end
        if (not userFolded) and ((not inWorld) or curLod <= 4) then
            local entHidden = (rl.popupEntranceContent and not IsNull(rl.popupEntranceContent) and rl.popupEntranceContent.activeSelf == false)
            local ent2Hidden = (rl.popupEntranceContent2 and not IsNull(rl.popupEntranceContent2) and rl.popupEntranceContent2.activeSelf == false)
            if (entHidden or ent2Hidden) and type(rl.SetActivityEntranceRootsActive) == "function" then
                pcall(rl.SetActivityEntranceRootsActive, rl, true)
            end
        end
    end)
end

local function _hzEnsureBattleFloodShield()
    -- Idempotent hook on WorldMarchBattleManager to stop floating damage/skill Canvas rebuild freezes during huge cross-state battles
    local wmbm = DataCenter and DataCenter.WorldMarchBattleManager
    if not wmbm then return end
    local cls = getmetatable(wmbm) and getmetatable(wmbm).__index
    if type(cls) ~= "table" or cls._hzBattleFloodHookedV1 then return end
    cls._hzBattleFloodHookedV1 = true

    local lastSkillTs = {}
    local lastShieldTs = {}
    local lastBloodTs = {}
    local lastPruneClk = 0

    local function maybePrune(nowClk)
        if (nowClk - lastPruneClk) < 15.0 then return end
        lastPruneClk = nowClk
        lastSkillTs = {}
        lastShieldTs = {}
        lastBloodTs = {}
        pcall(function()
            local cur = DataCenter and DataCenter.WorldMarchBattleManager
            if cur and type(cur._finishRoundMap) == "table" then
                local n = 0
                for _ in pairs(cur._finishRoundMap) do n = n + 1 end
                if n > 250 then cur._finishRoundMap = {} end
            end
        end)
    end

    if type(cls.ShowTroopDamageDes) == "function" then
        local orig = cls.ShowTroopDamageDes
        cls.ShowTroopDamageDes = function(selfM, targetUuid, ...)
            local tier = tonumber(_G._MasterCombatTier) or 0
            if tier >= 1 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
                if not _hzIsSelfOrSelfFightMarch(targetUuid) then
                    return
                end
            end
            return orig(selfM, targetUuid, ...)
        end
    end

    if type(cls.ShowTroopBloodHurt) == "function" then
        local orig = cls.ShowTroopBloodHurt
        cls.ShowTroopBloodHurt = function(selfM, hurtTargetUuid, ...)
            local tier = tonumber(_G._MasterCombatTier) or 0
            if tier >= 1 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
                if not _hzIsSelfOrSelfFightMarch(hurtTargetUuid) then
                    if tier >= 2 then return end
                    local nowClk = os.clock()
                    maybePrune(nowClk)
                    local prev = lastBloodTs[hurtTargetUuid] or 0
                    if (nowClk - prev) < 0.85 then return end
                    lastBloodTs[hurtTargetUuid] = nowClk
                end
            end
            return orig(selfM, hurtTargetUuid, ...)
        end
    end

    if type(cls.ShowTroopSkill) == "function" then
        local orig = cls.ShowTroopSkill
        cls.ShowTroopSkill = function(selfM, targetUuid, selfSkillId, hurtSkillId, selfArmyUuid, ...)
            local tier = tonumber(_G._MasterCombatTier) or 0
            if tier >= 1 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
                if (not _hzIsSelfOrSelfFightMarch(targetUuid)) and (not _hzIsSelfOrSelfFightMarch(selfArmyUuid)) then
                    if tier >= 2 then return end
                    local nowClk = os.clock()
                    maybePrune(nowClk)
                    local key = selfArmyUuid or targetUuid or 0
                    local prev = lastSkillTs[key] or 0
                    if (nowClk - prev) < 1.35 then return end
                    lastSkillTs[key] = nowClk
                end
            end
            return orig(selfM, targetUuid, selfSkillId, hurtSkillId, selfArmyUuid, ...)
        end
    end

    if type(cls.ShowShieldEffect) == "function" then
        local orig = cls.ShowShieldEffect
        cls.ShowShieldEffect = function(selfM, atkUuid, ...)
            local tier = tonumber(_G._MasterCombatTier) or 0
            if tier >= 1 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
                if not _hzIsSelfOrSelfFightMarch(atkUuid) then
                    if tier >= 2 then return end
                    local nowClk = os.clock()
                    maybePrune(nowClk)
                    local prev = lastShieldTs[atkUuid] or 0
                    if (nowClk - prev) < 1.25 then return end
                    lastShieldTs[atkUuid] = nowClk
                end
            end
            return orig(selfM, atkUuid, ...)
        end
    end
end

local function _hzComputeCombatMetrics()
    local troops = 0
    local marches = 0
    local bQueue = 0
    local isCrossFight = false
    local isForeignServer = false
    local smoothFps = 120.0

    local wtm = WorldTroopManager and WorldTroopManager.GetInstance and WorldTroopManager:GetInstance()
    if wtm then
        troops = tonumber(wtm.cachedTroopCount) or 0
        if troops == 0 and type(wtm.troopDic) == "table" then
            for _ in pairs(wtm.troopDic) do troops = troops + 1 end
        end
    end

    local wmdm = DataCenter and DataCenter.WorldMarchDataManager
    if wmdm and type(wmdm.allMarches) == "table" then
        for _ in pairs(wmdm.allMarches) do marches = marches + 1 end
    end

    local wmbm = DataCenter and DataCenter.WorldMarchBattleManager
    if wmbm then
        bQueue = tonumber(wmbm._battleQueueSize) or 0
    end

    local cwm = DataCenter and DataCenter.CrossWonderManager
    if cwm and type(cwm.IsInFightTime) == "function" then
        local okF, rF = pcall(cwm.IsInFightTime, cwm)
        if okF and rF == true then isCrossFight = true end
    end

    local p = LuaEntry and LuaEntry.Player
    local wpm = DataCenter and DataCenter.WorldPointManager
    if p and wpm then
        local homeSid = tonumber(p.serverId) or 0
        local curSid = tonumber(wpm.aoiServerId) or homeSid
        if homeSid > 0 and curSid > 0 and curSid ~= homeSid then
            isForeignServer = true
        end
    end

    local timeApi = CS and CS.UnityEngine and CS.UnityEngine.Time
    if timeApi and type(timeApi.smoothDeltaTime) == "number" and timeApi.smoothDeltaTime > 0.0005 then
        smoothFps = 1.0 / timeApi.smoothDeltaTime
    end

    return troops, marches, bQueue, isCrossFight, isForeignServer, smoothFps
end

function _G._MasterTickBattleOptimizer(forceApply)
    local toggles = _G._MasterToggles
    local rawMode = toggles and toggles.warSmooth
    local warMode = (rawMode == false or rawMode == "off") and "off" or ((rawMode == "max") and "max" or "auto")
    local warSmoothOn = (warMode ~= "off")
    local inWorld = (SceneManager and SceneManager.CurrSceneID == 2)
    local troops, marches, bQueue, isCrossFight, isForeignServer, smoothFps = _hzComputeCombatMetrics()

    local desiredTier = 0
    if warMode == "max" then
        desiredTier = 2
    elseif warSmoothOn and inWorld then
        if troops >= 18 or marches >= 22 or bQueue >= 12 or (smoothFps < 48.0 and (troops >= 6 or marches >= 8)) then
            desiredTier = 2
        elseif troops >= 6 or marches >= 8 or bQueue >= 4 or isCrossFight or (smoothFps < 62.0 and (troops >= 3 or marches >= 5)) then
            desiredTier = 1
        end
    end

    -- Hysteresis: hold higher tier for at least 6 seconds so we never thrash quality settings mid-skirmish
    local prevTier = tonumber(_G._MasterCombatTier) or 0
    local nowClk = os.clock()
    if desiredTier > prevTier then
        _G._MasterCombatTierPeakClk = nowClk
    elseif desiredTier < prevTier and not forceApply then
        if (nowClk - (tonumber(_G._MasterCombatTierPeakClk) or 0)) < 6.0 then
            desiredTier = prevTier
        end
    end

    local tierChanged = (desiredTier ~= prevTier) or (forceApply == true) or (_G._MasterPerfDirty == true)
    _G._MasterCombatTier = desiredTier

    -- 1. Tune Last Z native WorldTroopRenderLimiter, WorldTroopFireEffectLimiter, WorldMarchDataManager, BattlePresentationLodManager
    if tierChanged then
        pcall(function()
            local rlMod = package.loaded and package.loaded["Scene.WorldTroopManager_SLG.WorldTroopRenderLimiter"]
            if type(rlMod) == "table" and type(rlMod.IsEnabled) == "function" then
                local enableLim = (warSmoothOn and desiredTier >= 1)
                _hzSetUpvalueByName(rlMod.IsEnabled, "_isEnabled", enableLim)
                if type(rlMod.SetupShadow) == "function" then
                    _hzSetUpvalueByName(rlMod.SetupShadow, "_highMax", desiredTier >= 2 and 4 or (desiredTier == 1 and 10 or 20))
                    _hzSetUpvalueByName(rlMod.SetupShadow, "_lowMax", desiredTier >= 2 and 8 or (desiredTier == 1 and 16 or 30))
                end
                if type(rlMod.IsShadowLimitEnabled) == "function" then
                    _hzSetUpvalueByName(rlMod.IsShadowLimitEnabled, "_highMax", desiredTier >= 2 and 4 or (desiredTier == 1 and 10 or 20))
                end
                if type(rlMod.IsTrailLimitEnabled) == "function" then
                    _hzSetUpvalueByName(rlMod.IsTrailLimitEnabled, "_trailMax", desiredTier >= 2 and 0 or (desiredTier == 1 and 6 or 15))
                end
            end

            local flMod = package.loaded and package.loaded["Scene.WorldTroopManager_SLG.WorldTroopFireEffectLimiter"]
            if type(flMod) == "table" and type(flMod.IsEnabled) == "function" then
                local enableFire = (warSmoothOn and desiredTier >= 1)
                _hzSetUpvalueByName(flMod.IsEnabled, "_isEnabled", enableFire)
                _hzSetUpvalueByName(flMod.IsEnabled, "_troopCountMin", desiredTier >= 2 and 4 or 6)
                if type(flMod.TryAcquire) == "function" then
                    _hzSetUpvalueByName(flMod.TryAcquire, "_invCellSize", 0.05)
                    _hzSetUpvalueByName(flMod.TryAcquire, "_max", desiredTier >= 2 and 3 or (desiredTier == 1 and 5 or 12))
                end
            end

            local wmdm = DataCenter and DataCenter.WorldMarchDataManager
            if wmdm then
                if warSmoothOn and desiredTier >= 1 then
                    wmdm._combatSlimOn = true
                    wmdm._displayLimitOn = true
                    wmdm._displayLimitThreshold = desiredTier >= 2 and 30 or 50
                    wmdm._displayLimit = desiredTier >= 2 and 75 or 120
                else
                    wmdm._combatSlimOn = false
                    wmdm._displayLimitOn = false
                    wmdm._displayLimitThreshold = 260
                    wmdm._displayLimit = 600
                end
            end

            local bpl = DataCenter and DataCenter.BattlePresentationLodManager
            if bpl then
                local bplCls = getmetatable(bpl) and getmetatable(bpl).__index
                if type(bplCls) == "table" then
                    local thresh = (warSmoothOn and desiredTier >= 2) and 10 or ((warSmoothOn and desiredTier == 1) and 16 or 40)
                    _hzSetUpvalueByName(bplCls.IsActive, "TROOP_COUNT_THRESHOLD", thresh)
                    _hzSetUpvalueByName(bplCls.GetTroopCount, "TROOP_COUNT_THRESHOLD", thresh)
                end
                if warSmoothOn and desiredTier >= 1 then
                    bpl.sampleHideMod = (desiredTier >= 2) and 2 or 3
                else
                    bpl.sampleHideMod = 4
                end
            end

            local wmbm = DataCenter and DataCenter.WorldMarchBattleManager
            if wmbm then
                local wCls = getmetatable(wmbm) and getmetatable(wmbm).__index
                if type(wCls) == "table" then
                    local throttleMs = (warSmoothOn and desiredTier >= 2) and 700 or ((warSmoothOn and desiredTier == 1) and 420 or 200)
                    local parseBudget = (warSmoothOn and desiredTier >= 2) and 5 or ((warSmoothOn and desiredTier == 1) and 6 or 8)
                    _hzSetUpvalueByName(wCls.ShouldThrottle, "BATTLE_THROTTLE_INTERVAL_MS", throttleMs)
                    _hzSetUpvalueByName(wCls.ProcessBattleQueue, "BATTLE_THROTTLE_INTERVAL_MS", throttleMs)
                    _hzSetUpvalueByName(wCls.ProcessBattleQueue, "BATTLE_PARSE_BUDGET_PER_FRAME", parseBudget)
                end
            end
        end)

        -- 2. Apply adaptive Unity QualitySettings & URP settings (zero MSAA overhead, dynamic shadow culling in battle)
        pcall(function()
            local app = CS.UnityEngine.Application
            local qs = CS.UnityEngine.QualitySettings
            local gs = CS.UnityEngine.Rendering and CS.UnityEngine.Rendering.GraphicsSettings
            local rp = gs and (gs.currentRenderPipeline or gs.renderPipelineAsset)
            local targetFps = (not warSmoothOn) and 144 or (desiredTier >= 2 and 90 or (desiredTier == 1 and 120 or 144))

            if app and app.targetFrameRate ~= targetFps then
                app.targetFrameRate = targetFps
            end
            if qs then
                if qs.vSyncCount ~= 0 then qs.vSyncCount = 0 end
                if qs.antiAliasing ~= 0 then qs.antiAliasing = 0 end
                if qs.softParticles ~= false then qs.softParticles = false end
                if qs.realtimeReflectionProbes ~= false then qs.realtimeReflectionProbes = false end
                if qs.maxQueuedFrames ~= 2 then qs.maxQueuedFrames = 2 end
                if qs.asyncUploadTimeSlice ~= 8 then qs.asyncUploadTimeSlice = 8 end
                if qs.asyncUploadBufferSize ~= 128 then qs.asyncUploadBufferSize = 128 end
                if qs.asyncUploadPersistentBuffer ~= true then qs.asyncUploadPersistentBuffer = true end

                if warSmoothOn and desiredTier >= 1 then
                    qs.shadows = CS.UnityEngine.ShadowQuality.Disable
                    if qs.shadowDistance ~= 0.0 then qs.shadowDistance = 0.0 end
                    if qs.shadowCascades ~= 0 then qs.shadowCascades = 0 end
                    if qs.particleRaycastBudget ~= 0 then qs.particleRaycastBudget = 0 end
                    if qs.pixelLightCount ~= (desiredTier >= 2 and 0 or 1) then
                        qs.pixelLightCount = desiredTier >= 2 and 0 or 1
                    end
                    local targetLodBias = desiredTier >= 2 and 0.72 or 0.92
                    if math.abs((qs.lodBias or 1.0) - targetLodBias) > 0.05 then qs.lodBias = targetLodBias end
                    if CS.UnityEngine.SkinWeights and CS.UnityEngine.SkinWeights.TwoBones ~= nil then
                        qs.skinWeights = CS.UnityEngine.SkinWeights.TwoBones
                    end
                    if desiredTier >= 2 and CS.UnityEngine.AnisotropicFiltering then
                        qs.anisotropicFiltering = CS.UnityEngine.AnisotropicFiltering.Disable
                    end
                else
                    qs.shadows = CS.UnityEngine.ShadowQuality.HardOnly
                    if qs.shadowCascades ~= 1 then qs.shadowCascades = 1 end
                    if qs.shadowDistance ~= 55.0 then qs.shadowDistance = 55.0 end
                    qs.shadowResolution = CS.UnityEngine.ShadowResolution.Medium
                    if qs.particleRaycastBudget ~= 16 then qs.particleRaycastBudget = 16 end
                    if qs.pixelLightCount ~= 2 then qs.pixelLightCount = 2 end
                    if math.abs((qs.lodBias or 1.0) - 1.25) > 0.05 then qs.lodBias = 1.25 end
                    if CS.UnityEngine.AnisotropicFiltering then
                        qs.anisotropicFiltering = CS.UnityEngine.AnisotropicFiltering.Enable
                    end
                end
            end

            if rp and not IsNull(rp) then
                rp.msaaSampleCount = 1
                if warSmoothOn and desiredTier >= 1 then
                    rp.shadowDistance = 0.0
                    rp.shadowCascadeCount = 1
                else
                    rp.shadowDistance = 55.0
                    rp.shadowCascadeCount = 1
                end
            end

            -- Keep SimpleModeManager stutter detector calibrated so high FPS target never false-triggers SimpleMode UI hiding
            local smm = DataCenter and DataCenter.SimpleModeManager
            if smm and type(smm._stutterSlowThreshold) == "number" and smm._stutterSlowThreshold < 0.065 then
                smm._stutterSlowThreshold = 0.065
            end
            _G._MasterPerfDirty = false
        end)
    end

    -- 3. Adaptive farClipPlane based on actual camera zoom (saves huge culling work when zoomed in during war)
    pcall(function()
        local curWs = SceneManager and SceneManager.World
        if curWs and curWs.Camera and curWs.Camera.camera and not IsNull(curWs.Camera.camera) then
            local camZoom = GetCameraZoom(curWs, DataCenter and DataCenter.WorldPointManager)
            local desiredFar = math.max(1200.0, math.min(12000.0, (tonumber(camZoom) or 200) * 3.5))
            if desiredTier >= 2 and (tonumber(camZoom) or 200) <= 600 then
                desiredFar = math.max(900.0, (tonumber(camZoom) or 200) * 2.8)
            end
            if math.abs(curWs.Camera.camera.farClipPlane - desiredFar) > 150.0 then
                curWs.Camera.camera.farClipPlane = desiredFar
            end
        end
    end)

    return desiredTier
end

function _G.ApplyLastZWorldMaster()
    local app = CS.UnityEngine.Application
    local qs = CS.UnityEngine.QualitySettings
    local mgr = DataCenter and DataCenter.WorldPointManager
    local ws = SceneManager and SceneManager.World
    local rc = GetMasterRefCache()

    -- Protect right-side event buttons (Event Center, Hot Events, VS Duel, Season, State Ruler, etc.) & battle flood shield
    pcall(_G._MasterReconcileRightEventButtons)
    pcall(_hzEnsureBattleFloodShield)

    -- Apply adaptive zero-lag graphics & battle performance governor
    _G._MasterPerfDirty = true
    pcall(_G._MasterTickBattleOptimizer, true)

    local ok_qsu, qsu = pcall(require, "Util.QualitySettingUtil")
    if ok_qsu and qsu then
        if qsu._origSetGraphicQuality == nil and type(qsu.SetGraphicQuality) == "function" then
            qsu._origSetGraphicQuality = qsu.SetGraphicQuality
        end
        local origSetGraphicQuality = qsu._origSetGraphicQuality
        qsu.SetGraphicQuality = function(...)
            if origSetGraphicQuality then pcall(origSetGraphicQuality, ...) end
            _G._MasterPerfDirty = true
            pcall(_G._MasterTickBattleOptimizer, true)
        end
    end

    -- Anti-stutter incremental Lua GC tuning (prevents 460MB+ heap stop-the-world freezes during mass battles)
    pcall(collectgarbage, "setpause", 120)
    pcall(collectgarbage, "setstepmul", 300)

    if not mgr then
        return "WAITING_FOR_WORLD_POINT_MANAGER"
    end

    -- Camera setup (adaptive far clip plane: crisp at strategic zoom, lean during close-up battle)
    if ws and ws.Camera then
        ws.Camera.ReCalcFarPlane = function(self, camDist)
            if self.camera and not IsNull(self.camera) then
                local z = tonumber(camDist) or 400.0
                self.camera.farClipPlane = math.max(1200.0, math.min(12000.0, z * 3.5))
                self.camera.nearClipPlane = 20.0
            end
        end
        if ws.Camera.camera and not IsNull(ws.Camera.camera) then
            local initZ = GetCameraZoom(ws, mgr)
            ws.Camera.camera.farClipPlane = math.max(1200.0, math.min(12000.0, (tonumber(initZ) or 400.0) * 3.5))
            ws.Camera.camera.nearClipPlane = 20.0
        end
    end
    local mainCam = CS.UnityEngine.Camera.main
    if not IsNull(mainCam) then
        mainCam.farClipPlane = 6000.0
        mainCam.nearClipPlane = 20.0
    end

    -- Scrolling and panning overhaul
    if ws and ws.Camera and ws.Camera.touchCamera and not IsNull(ws.Camera.touchCamera) then
        local tc = ws.Camera.touchCamera
        pcall(function() tc.AutoScrollVelocityMax = 1600.0 end)
        pcall(function() tc.AutoScrollDamp = 700.0 end)
        pcall(function() tc.zoomTime = 0.06 end)
        pcall(function() tc.CamFollowFactor = 45.0 end)

        if tc.AutoScrollDamps then
            tc.AutoScrollDamps:Clear()
            local smoothDamps = { 200, 250, 300, 350, 400, 500, 600, 750, 900, 1000 }
            for i = 1, #smoothDamps do tc.AutoScrollDamps:Add(smoothDamps[i]) end
        end

        if rc.zoomParamsField == nil then
            rc.zoomParamsField = tc:GetType():GetField("zoomParams", rc.allFlags) or false
        end
        local zparams = rc.zoomParamsField and rc.zoomParamsField:GetValue(tc)
        if zparams and zparams.Count >= 3 then
            pcall(function() zparams[0].sensitivity = 150.0 end)
            pcall(function() zparams[1].sensitivity = 200.0 end)
            pcall(function() zparams[2].sensitivity = 400.0 end)
        end
    end

    if ws and ws.Camera then
        ws.Camera.SetScrollDamps = function(self) end
        if ws.Camera.AfterUpdateAction then
            ws.Camera.AfterUpdateAction["KeyboardWASDPanning"] = nil
        end
    end

    -- Smart adjuster expander (cached FieldInfo & boxed Int32)
    local function ensureAdjusterReflection(adj)
        if rc.adjSettingsField ~= nil then return rc.adjSettingsField end
        local adjType = (adj and adj:GetType()) or rc.typeAutoAdjustLod
        if not adjType then return false end
        local f = adjType:GetField("settings", rc.allFlags) or false
        rc.adjSettingsField = f
        if f and adj then
            local arr = f:GetValue(adj)
            if arr and arr.GetType then
                local settingType = arr:GetType():GetElementType()
                if settingType then
                    rc.adjTargetsField = settingType:GetField("targets", rc.allFlags) or false
                    rc.adjShowLodsField = settingType:GetField("showLods", rc.allFlags) or false
                end
            end
        end
        return f
    end
    pcall(ensureAdjusterReflection, nil)

    local _expandedAdjusterCache = setmetatable({}, { __mode = "k" })

    local function expandAdjuster(adj, force)
        if not adj or IsNull(adj) then return false end
        if not force and (_expandedAdjusterCache[adj] or (type(adj) == "table" and adj._masterExpanded == true)) then
            return true
        end
        local f = rc.adjSettingsField or ensureAdjusterReflection(adj)
        if not f then return false end
        local arr = f:GetValue(adj)
        if not arr or arr.Length == 0 then return false end
        local tF = rc.adjTargetsField
        local lF = rc.adjShowLodsField
        if tF == nil or lF == nil then
            local settingType = arr:GetType():GetElementType()
            tF = settingType:GetField("targets", rc.allFlags) or false
            lF = settingType:GetField("showLods", rc.allFlags) or false
            rc.adjTargetsField = tF
            rc.adjShowLodsField = lF
        end
        local boxedInts = rc.boxedInts

        for i = 0, arr.Length - 1 do
            local s = arr[i]
            local targets = tF and tF:GetValue(s)
            local llist = lF and lF:GetValue(s)
            if targets and llist then
                for t = 0, targets.Length - 1 do
                    local tObj = targets[t]
                    if not IsNull(tObj) then
                        local tname = tObj.name
                        local lowerName = string.lower(tname or "")
                        if tname == "ModelGo" or tname == "Model" or tname == "ModelInstance" or tname == "PosGo" then
                            llist:Clear()
                            llist:Add(boxedInts[1])
                            llist:Add(boxedInts[2])
                        elseif lowerName == "icon" or tname == "IconHouse" or tname == "IconNormal" or tname == "FarIcon" or tname == "lodSetObj" then
                            llist:Clear()
                            for l = 3, 12 do llist:Add(boxedInts[l]) end
                        elseif tname == "NameLabel" or tname == "LevelLabel" or string.find(tname, "Near") or string.find(tname, "ModelHead") or tname == "ModelLabel" or string.find(tname, "Far") or string.find(tname, "IconHead") or tname == "IconLabel" then
                            llist:Clear()
                            for l = 1, 12 do llist:Add(boxedInts[l]) end
                        end
                    end
                end
            end
        end

        local curLod = GetHysteresisLod((mgr and mgr.lodLv) or 1)
        pcall(adj.UpdateLod, adj, curLod)
        _expandedAdjusterCache[adj] = true
        if type(adj) == "table" then
            adj._masterExpanded = true
        end
        return true
    end

    if WorldPointObject and not WorldPointObject.__masterAdjusterHooked then
        local old_SetAutoAdjustLod = WorldPointObject.SetAutoAdjustLod
        WorldPointObject.SetAutoAdjustLod = function(self)
            if old_SetAutoAdjustLod then old_SetAutoAdjustLod(self) end
            if self.adjuster and not IsNull(self.adjuster) then
                expandAdjuster(self.adjuster, false)
            end
        end
        WorldPointObject.__masterAdjusterHooked = true
    end

    local function _setCullingMode(comp, val)
        if comp.cullingMode ~= val then
            comp.cullingMode = val
        end
    end

    _G._MasterSeenMaterialIds = _G._MasterSeenMaterialIds or {}
    _G._MasterSeenMaterialIdsPrev = _G._MasterSeenMaterialIdsPrev or {}
    _G._MasterSeenMatCount = _G._MasterSeenMatCount or 0
    local function optimizeInstance(inst)
        if IsNull(inst) then return end
        local instType = type(inst)
        if (instType ~= "userdata" and instType ~= "table") or not inst.GetComponentsInChildren then
            return
        end
        local okAnim, animators = pcall(inst.GetComponentsInChildren, inst, rc.typeAnimator, true)
        if okAnim and animators then
            local cullMode = rc.cullTransform
            for i = 0, animators.Length - 1 do
                local comp = animators[i]
                if not IsNull(comp) then
                    pcall(_setCullingMode, comp, cullMode)
                end
            end
        end
        local okPart, particles = pcall(inst.GetComponentsInChildren, inst, rc.typeParticle, true)
        if okPart and particles then
            local pPause = rc.particlePause
            for i = 0, particles.Length - 1 do
                local comp = particles[i]
                if not IsNull(comp) then
                    pcall(_setCullingMode, comp, pPause)
                end
            end
        end
        local okRend, renderers = pcall(inst.GetComponentsInChildren, inst, rc.typeRenderer, true)
        if okRend and renderers then
            local currMats = _G._MasterSeenMaterialIds
            local prevMats = _G._MasterSeenMaterialIdsPrev
            for i = 0, renderers.Length - 1 do
                local sm = renderers[i].sharedMaterial
                if not IsNull(sm) then
                    local matId = sm.GetInstanceID and sm:GetInstanceID() or nil
                    local inCurr = (matId ~= nil and currMats[matId] == true)
                    local inPrev = (matId ~= nil and (not inCurr) and prevMats[matId] == true)
                    if inPrev then
                        if (_G._MasterSeenMatCount or 0) >= 2048 then
                            prevMats = currMats
                            currMats = {}
                            _G._MasterSeenMaterialIdsPrev = prevMats
                            _G._MasterSeenMaterialIds = currMats
                            _G._MasterSeenMatCount = 0
                        end
                        currMats[matId] = true
                        _G._MasterSeenMatCount = (_G._MasterSeenMatCount or 0) + 1
                    elseif not inCurr then
                        if matId ~= nil then
                            if (_G._MasterSeenMatCount or 0) >= 2048 then
                                prevMats = currMats
                                currMats = {}
                                _G._MasterSeenMaterialIdsPrev = prevMats
                                _G._MasterSeenMaterialIds = currMats
                                _G._MasterSeenMatCount = 0
                            end
                            currMats[matId] = true
                            _G._MasterSeenMatCount = (_G._MasterSeenMatCount or 0) + 1
                        end
                        if not IsNull(sm.shader) then
                            local sName = sm.shader.name or ""
                            if string.find(sName, "Instanc") or string.find(sName, "Standard") or string.find(sName, "Universal") or string.find(sName, "URP") then
                                if sm.enableInstancing ~= true then
                                    sm.enableInstancing = true
                                end
                            end
                        end
                    end
                end
            end
        end
    end

    -- Raise BuildIconInstanceRenderer LOD_VISIBLE_MAX (7 -> 20) so GPU-instanced icons render up to lodLv=10+
    local function patchBiirLodCeiling(tbl)
        if type(tbl) ~= "table" or not debug or not debug.getupvalue or not debug.setupvalue then
            return 0
        end
        local patched = 0
        for _, mName in ipairs({ "Render", "_AddToBatch" }) do
            local fn = tbl[mName]
            if type(fn) == "function" then
                for uIdx = 1, 20 do
                    local uName, uVal = debug.getupvalue(fn, uIdx)
                    if not uName then break end
                    if uName == "LOD_VISIBLE_MAX" and type(uVal) == "number" and uVal < 12 then
                        debug.setupvalue(fn, uIdx, 20)
                        patched = patched + 1
                    end
                end
            end
        end
        return patched
    end

    do
        local okB, biir = pcall(require, "SlgEngine.DataCenter.WorldPointManager.BuildIconInstanceRenderer")
        if okB and type(biir) == "table" then
            patchBiirLodCeiling(biir)
            if type(_G._class) == "table" and type(_G._class[biir]) == "table" then
                patchBiirLodCeiling(_G._class[biir])
            end
            local bMt = getmetatable(biir)
            if bMt and type(bMt.__index) == "table" then
                patchBiirLodCeiling(bMt.__index)
            end
        end
        if mgr and mgr.GetIconRenderer then
            local okIr, liveIr = pcall(mgr.GetIconRenderer, mgr)
            if okIr and type(liveIr) == "table" then
                patchBiirLodCeiling(liveIr)
                local lMt = getmetatable(liveIr)
                if lMt and type(lMt.__index) == "table" then
                    patchBiirLodCeiling(lMt.__index)
                end
            end
        end
    end

    -- Expand WorldLodManager.maxLodDict & icon templateDict entries up to lod 12 (keeping 3D Model/PosGo at 1..2)
    do
        local wlm = DataCenter and DataCenter.WorldLodManager
        if wlm then
            if type(wlm.maxLodDict) == "table" then
                for _, t in ipairs({1001, 1002, 1003, 1004, 1005, 1006, 2001, 2002, 2003, 2008, 3001, 3002, 3003, 5002, 5003, 5004, 5005, 5007, 5008, 5010, 5011, 6000}) do
                    local curM = tonumber(wlm.maxLodDict[t])
                    if curM ~= nil and curM < 12 then
                        wlm.maxLodDict[t] = 12
                    end
                end
            end
            if type(wlm.templateDict) == "table" then
                for _, tpl in pairs(wlm.templateDict) do
                    if type(tpl) == "table" and (tonumber(tpl.lodStart) or 0) >= 3 then
                        local lp = string.lower(tostring(tpl.path or ""))
                        if lp == "icon" or lp == "iconhouse" or lp == "iconnormal" or lp == "faricon" then
                            if (tonumber(tpl.lodEnd) or 0) < 12 then
                                tpl.lodEnd = 12
                            end
                        end
                    end
                end
            end
        end
    end

    -- Keep strategic map backdrop (Worldmap_L2_*) and zone boundaries (ZoneRoot) underneath tactical icons
    local function expandLayerAdjuster(targetGo, curLod)
        if not targetGo or IsNull(targetGo) then return end
        local f = rc.adjSettingsField or ensureAdjusterReflection(nil)
        local lF = rc.adjShowLodsField
        local boxedInts = rc.boxedInts
        local function patchAdj(adj)
            if not adj or IsNull(adj) then return end
            local fUse = f or ensureAdjusterReflection(adj)
            local arr = fUse and fUse:GetValue(adj)
            if not arr or arr.Length == 0 then return end
            local lFUse = rc.adjShowLodsField or lF
            if lFUse == nil and arr.GetType then
                local stype = arr:GetType():GetElementType()
                if stype then
                    rc.adjTargetsField = stype:GetField("targets", rc.allFlags) or false
                    rc.adjShowLodsField = stype:GetField("showLods", rc.allFlags) or false
                    lFUse = rc.adjShowLodsField
                end
            end
            if lFUse and boxedInts then
                for si = 0, arr.Length - 1 do
                    local llist = lFUse:GetValue(arr[si])
                    if llist then
                        local has11, has12 = false, false
                        for j = 0, (llist.Count or 0) - 1 do
                            local lv = tonumber(llist[j])
                            if lv == 11 then has11 = true end
                            if lv == 12 then has12 = true end
                        end
                        if not has11 and boxedInts[11] then llist:Add(boxedInts[11]) end
                        if not has12 and boxedInts[12] then llist:Add(boxedInts[12]) end
                    end
                end
                pcall(adj.UpdateLod, adj, curLod)
            end
        end
        if targetGo.GetComponent then
            local okC, singleAdj = pcall(targetGo.GetComponent, targetGo, rc.typeAutoAdjustLod)
            if okC and singleAdj then patchAdj(singleAdj) end
        end
        if targetGo.GetComponentsInChildren then
            local okA, adjs = pcall(targetGo.GetComponentsInChildren, targetGo, rc.typeAutoAdjustLod, true)
            if okA and adjs then
                for i = 0, adjs.Length - 1 do
                    patchAdj(adjs[i])
                end
            end
        end
    end

    local function stabilizeStrategicMapLayers(force)
        local curMgr = DataCenter and DataCenter.WorldPointManager
        if not curMgr or curMgr.isInit ~= true then return false end
        local bigDone = (_G._MasterBigMapStabilizedMgr == curMgr)
        local zoneDone = (_G._MasterZoneRootStabilizedMgr == curMgr)
        if not force and bigDone and zoneDone then
            return true
        end
        local goCls = CS and CS.UnityEngine and CS.UnityEngine.GameObject
        if not goCls or not goCls.Find then return false end
        local anyFound = false
        local bigMapFound = false
        local zoneRootFound = false
        local curLod = tonumber(curMgr.lodLv) or 10
        local function patchOverlayRoot(rootGo, subPrefix, sortOrd, maxQueue)
            if not rootGo or IsNull(rootGo) then return end
            anyFound = true
            expandLayerAdjuster(rootGo, curLod)
            if not rootGo.GetComponentsInChildren then return end
            local okR, renderers = pcall(rootGo.GetComponentsInChildren, rootGo, rc.typeRenderer, true)
            if not okR or not renderers then return end
            for i = 0, renderers.Length - 1 do
                local rend = renderers[i]
                if not IsNull(rend) then
                    local goName = (rend.gameObject and rend.gameObject.name) or ""
                    local matchSub = (subPrefix == nil)
                        or (string.find(goName, subPrefix, 1, true) ~= nil)
                        or (rend.transform and rend.transform.parent and string.find(rend.transform.parent.name or "", subPrefix, 1, true) ~= nil)
                    if matchSub then
                        pcall(function() rend.sortingOrder = sortOrd end)
                        local mat = rend.sharedMaterial or rend.material
                        if not IsNull(mat) then
                            pcall(function()
                                if (tonumber(mat.renderQueue) or 3000) >= maxQueue then
                                    mat.renderQueue = maxQueue
                                end
                                if mat.HasProperty and mat:HasProperty("_ZWrite") then
                                    mat:SetInt("_ZWrite", 0)
                                end
                            end)
                        end
                    end
                end
            end
        end
        if force or not bigDone then
            for _, mapName in ipairs({ "WorldBigMap_S4(Clone)/Worldmap_L2_S4", "WorldBigMap_S3(Clone)/Worldmap_L2_S3", "WorldBigMap_S4(Clone)", "WorldBigMap_S3(Clone)", "WorldBigMap_S2(Clone)", "WorldBigMap_S1(Clone)", "WorldBigMap(Clone)" }) do
                local okF, mapGo = pcall(goCls.Find, mapName)
                if okF and mapGo and not IsNull(mapGo) then
                    local prefix = nil
                    if not string.find(mapName, "/", 1, true) then
                        prefix = "Worldmap_L2"
                    end
                    patchOverlayRoot(mapGo, prefix, -20, 2995)
                    bigMapFound = true
                end
            end
        end
        if force or not zoneDone then
            local okZSub, zoneSubGo = pcall(goCls.Find, "ZoneMapRoot(Clone)/ZoneRoot")
            if okZSub and zoneSubGo and not IsNull(zoneSubGo) then
                patchOverlayRoot(zoneSubGo, nil, -10, 2998)
                zoneRootFound = true
            end
            local okZ, zoneGo = pcall(goCls.Find, "ZoneMapRoot(Clone)")
            if okZ and zoneGo and not IsNull(zoneGo) then
                local zrTr = zoneGo.transform and zoneGo.transform.Find and zoneGo.transform:Find("ZoneRoot")
                if zrTr and not IsNull(zrTr) and zrTr.gameObject then
                    patchOverlayRoot(zrTr.gameObject, nil, -10, 2998)
                    zoneRootFound = true
                else
                    patchOverlayRoot(zoneGo, "ZoneRoot", -10, 2998)
                    zoneRootFound = true
                end
            end
        end
        if bigMapFound then
            _G._MasterBigMapStabilizedMgr = curMgr
        end
        if zoneRootFound then
            _G._MasterZoneRootStabilizedMgr = curMgr
        end
        return anyFound
    end
    _G._MasterStabilizeStrategicMapLayers = stabilizeStrategicMapLayers
    if mgr and mgr.isInit == true and (tonumber(mgr.lodLv) or 0) >= 5 then
        pcall(stabilizeStrategicMapLayers, false)
    end

    -- Resource nodes overhaul
    local RESOURCE_LOD_ICON = {
        [1] = "Assets/Main/Sprites/LodIcon/mine_lod_metal.png",
        [2] = "Assets/Main/Sprites/LodIcon/mine_lod_wood.png",
        [12] = "Assets/Main/Sprites/LodIcon/mine_lod_electricity.png",
        [14] = "Assets/Main/Sprites/LodIcon/mine_lod_money.png",
        [15] = "Assets/Main/Sprites/LodIcon/gold_select.png"
    }
    local DEFAULT_RESOURCE_LOD_ICON = "Assets/Main/Sprites/LodIcon/mine_lod_money.png"
    local RESOURCE_ICON_CFG = {
        offset = CS.UnityEngine.Vector3(0, 2, 0),
        scale = CS.UnityEngine.Vector3(2.7, 2.7, 1.0)
    }

    -- Monster GPU-instanced proxy configuration (pType == 4 zoomed-out / distant rendering)
    local MONSTER_LOD_ICON = {
        ZOMBIE = "Assets/Main/Sprites/LodIcon/shachong.png",
        BOOMER = "Assets/Main/Sprites/LodIcon/G_Sj_iocnboss_1.png",
        BOSS   = "Assets/Main/Sprites/LodIcon/UIworld_img_boss.png",
    }
    local MONSTER_ICON_CFG = {
        offset = CS.UnityEngine.Vector3(0, 1.6, 0),
        scale  = CS.UnityEngine.Vector3(2.2, 2.2, 1.0),
    }
    local MONSTER_BOSS_CFG = {
        offset = CS.UnityEngine.Vector3(0, 2.2, 0),
        scale  = CS.UnityEngine.Vector3(3.0, 3.0, 1.0),
    }
    local MONSTER_LABEL_CFG = {
        offset = CS.UnityEngine.Vector3(0, 0.35, 0),
        scale  = CS.UnityEngine.Vector3(1.0, 1.0, 1.0),
    }

    -- Far-HQ GPU-instanced proxy configuration (pType == 6 zoomed-out / distant rendering)
    local HQ_LOD_ICON = {
        SELF    = "Assets/Main/Sprites/LodIcon/G_chengshisuolue_02.png",
        ALLY    = "Assets/Main/Sprites/LodIcon/G_chengshisuolue_03.png",
        ENEMY   = "Assets/Main/Sprites/LodIcon/G_chengshisuolue_05.png",
        NEUTRAL = "Assets/Main/Sprites/LodIcon/G_chengshisuolue_01.png",
        SHIELD  = "Assets/Main/Sprites/LodIcon/map_huzhao.png",
    }
    local HQ_ICON_CFG = {
        offset = CS.UnityEngine.Vector3(0, 1.8, 0),
        scale  = CS.UnityEngine.Vector3(2.6, 2.6, 1.0),
    }
    local HQ_SHIELD_CFG = {
        offset = CS.UnityEngine.Vector3(0, 2.15, 0),
        scale  = CS.UnityEngine.Vector3(3.2, 3.2, 1.0),
    }
    _G._MasterDynamicIconConfigs = {
        RESOURCE = RESOURCE_ICON_CFG,
        MONSTER  = MONSTER_ICON_CFG,
        BOSS     = MONSTER_BOSS_CFG,
        HQ       = HQ_ICON_CFG,
        SHIELD   = HQ_SHIELD_CFG,
    }

    local function RefreshDynamicIconConfigs(camZoom, force)
        local z = tonumber(camZoom) or GetCameraZoom(SceneManager and SceneManager.World, mgr)
        if type(z) ~= "number" or z ~= z then z = 800 end
        if not force and math.abs(z - (_G._MasterLastCfgZoom or -9999)) < 80 then
            return false
        end
        _G._MasterLastCfgZoom = z
        RESOURCE_ICON_CFG.scale = ComputeAdaptiveIconScale(2.7, z)
        MONSTER_ICON_CFG.scale  = ComputeAdaptiveIconScale(2.2, z)
        MONSTER_BOSS_CFG.scale  = ComputeAdaptiveIconScale(3.0, z)
        HQ_ICON_CFG.scale       = ComputeAdaptiveIconScale(2.6, z)
        HQ_SHIELD_CFG.scale     = ComputeAdaptiveIconScale(3.2, z)
        return true
    end
    _G._MasterRefreshDynamicIconConfigs = RefreshDynamicIconConfigs
    pcall(RefreshDynamicIconConfigs, GetCameraZoom(ws, mgr), true)

    local _MonsterFallbackBatch = _G._MasterMonsterFallbackBatch
    if not _MonsterFallbackBatch then
        _MonsterFallbackBatch = {
            entries = {},
            count = 0,
            dirty = false,
            chunks = {},
            mesh = nil,
            mat = nil,
            mpb = nil,
            hookedCamera = false,
        }
        _G._MasterMonsterFallbackBatch = _MonsterFallbackBatch
    elseif _MonsterFallbackBatch.mat then
        pcall(function() _MonsterFallbackBatch.mat.renderQueue = 4002 end)
    end

    local function _ensureFallbackAssets()
        local fb = _MonsterFallbackBatch
        if fb.mat then
            pcall(function() fb.mat.renderQueue = 4002 end)
        end
        if fb.mesh and fb.mat then return true end
        local ue = CS and CS.UnityEngine
        if not ue or not ue.Mesh or not ue.Material or not ue.Shader or not ue.Graphics then
            return false
        end
        local ok = pcall(function()
            if not fb.mesh then
                local m = ue.Mesh()
                m.name = "MasterMonsterProxyQuad"
                local verts = CS.System.Array.CreateInstance(typeof(ue.Vector3), 4)
                verts[0] = ue.Vector3(-0.5, -0.5, 0)
                verts[1] = ue.Vector3(0.5, -0.5, 0)
                verts[2] = ue.Vector3(0.5, 0.5, 0)
                verts[3] = ue.Vector3(-0.5, 0.5, 0)
                local tris = CS.System.Array.CreateInstance(typeof(CS.System.Int32), 6)
                tris[0] = 0; tris[1] = 2; tris[2] = 1
                tris[3] = 0; tris[4] = 3; tris[5] = 2
                m.vertices = verts
                m.triangles = tris
                m:RecalculateBounds()
                fb.mesh = m
            end
            if not fb.mat then
                local shader = ue.Shader.Find("Universal Render Pipeline/Unlit")
                    or ue.Shader.Find("Sprites/Default")
                    or ue.Shader.Find("Unlit/Color")
                if shader then
                    local mat = ue.Material(shader)
                    mat.enableInstancing = true
                    pcall(function() mat.renderQueue = 4002 end)
                    if ue.Color then
                        pcall(function() mat.color = ue.Color(0.95, 0.35, 0.25, 0.9) end)
                    end
                    fb.mat = mat
                end
            end
            if not fb.mpb and ue.MaterialPropertyBlock then
                fb.mpb = ue.MaterialPropertyBlock()
            end
        end)
        return ok and fb.mesh ~= nil and fb.mat ~= nil
    end

    local function _rebuildFallbackChunks()
        local fb = _MonsterFallbackBatch
        fb.dirty = false
        fb.chunks = {}
        if fb.count <= 0 then return end
        local ue = CS and CS.UnityEngine
        local sysArr = CS and CS.System and CS.System.Array
        if not ue or not ue.Matrix4x4 or not ue.Quaternion then return end
        local list = {}
        for _, item in pairs(fb.entries) do
            list[#list + 1] = item
        end
        fb.count = #list
        local rot = ue.Quaternion.Euler(60, 0, 0)
        local idx = 1
        while idx <= #list do
            local endIdx = math.min(#list, idx + 1022)
            local sliceLen = endIdx - idx + 1
            local matArr = (sysArr and sysArr.CreateInstance)
                and sysArr.CreateInstance(typeof(ue.Matrix4x4), sliceLen)
                or {}
            for i = 0, sliceLen - 1 do
                local it = list[idx + i]
                local mat = ue.Matrix4x4.TRS(it.pos, rot, it.scale)
                if type(matArr) == "table" then
                    matArr[i + 1] = mat
                else
                    matArr[i] = mat
                end
            end
            fb.chunks[#fb.chunks + 1] = { mats = matArr, len = sliceLen }
            idx = endIdx + 1
        end
    end

    function _MonsterFallbackBatch.Set(pointIndex, pos, cfg)
        if not pointIndex or not pos then return false end
        local fb = _MonsterFallbackBatch
        if fb.entries[pointIndex] == nil then
            fb.count = fb.count + 1
        end
        local off = (cfg and cfg.offset) or MONSTER_ICON_CFG.offset
        local sc = (cfg and cfg.scale) or MONSTER_ICON_CFG.scale
        local ue = CS and CS.UnityEngine
        local drawPos = (ue and ue.Vector3)
            and ue.Vector3((pos.x or 0) + (off.x or 0), (pos.y or 0) + (off.y or 0), (pos.z or 0) + (off.z or 0))
            or pos
        fb.entries[pointIndex] = { pos = drawPos, scale = sc }
        fb.dirty = true
        return true
    end

    function _MonsterFallbackBatch.Remove(pointIndex)
        local fb = _MonsterFallbackBatch
        if pointIndex ~= nil and fb.entries[pointIndex] ~= nil then
            fb.entries[pointIndex] = nil
            fb.count = math.max(0, fb.count - 1)
            fb.dirty = true
        end
    end

    function _MonsterFallbackBatch.Clear()
        local fb = _MonsterFallbackBatch
        fb.entries = {}
        fb.count = 0
        fb.chunks = {}
        fb.dirty = false
    end

    function _MonsterFallbackBatch.Render(cam)
        local fb = _MonsterFallbackBatch
        if fb.count <= 0 then return end
        local ueCam = CS and CS.UnityEngine and CS.UnityEngine.Camera
        if cam ~= nil and ueCam and ueCam.main and not IsNull(ueCam.main) and cam ~= ueCam.main then
            return
        end
        local curMgr = DataCenter and DataCenter.WorldPointManager
        if not curMgr or curMgr.isInit ~= true then return end
        if not _ensureFallbackAssets() then return end
        if fb.dirty then
            _rebuildFallbackChunks()
        end
        local gfx = CS and CS.UnityEngine and CS.UnityEngine.Graphics
        if not gfx or not gfx.DrawMeshInstanced then return end
        for i = 1, #fb.chunks do
            local c = fb.chunks[i]
            pcall(gfx.DrawMeshInstanced, fb.mesh, 0, fb.mat, c.mats, c.len, fb.mpb)
        end
    end

    if not _MonsterFallbackBatch.hookedCamera then
        local ueCam = CS and CS.UnityEngine and CS.UnityEngine.Camera
        if ueCam then
            local cb = function(cam)
                _MonsterFallbackBatch.Render(cam)
            end
            local okHook = pcall(function()
                local cur = ueCam.onPreCull
                if cur == nil then
                    ueCam.onPreCull = cb
                elseif type(cur) == "function" then
                    ueCam.onPreCull = function(cam)
                        cur(cam)
                        cb(cam)
                    end
                else
                    local okAdd = pcall(function()
                        ueCam.onPreCull = cur + cb
                    end)
                    if not okAdd then
                        ueCam.onPreCull("+", cb)
                    end
                end
            end)
            if okHook and ueCam.onPreCull ~= nil then
                _MonsterFallbackBatch.hookedCamera = true
            end
        end
    end

    local ok_wroi, wroi = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldResObjectInstanced")
    if ok_wroi and wroi then
        wroi._IsResourceLodVisible = function(self) return true end
        wroi._ShouldShowInstancedLabel = function(self, info)
            if (self.lodLv or 1) > 2 or not self.pointIndex then return false end
            local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
            local px, py = FastIndexToXY(self.pointIndex)
            return math.abs(px - camX) <= 85 and math.abs(py - camY) <= 85
        end

        wroi._GetFarIconPath = function(self, info)
            local bi = info and info.resourceInfo
            if nil == bi then return DEFAULT_RESOURCE_LOD_ICON end
            local rt = GetTableData(TableName.GatherResource, bi.resourceId, "resource_type")
            return RESOURCE_LOD_ICON[rt] or DEFAULT_RESOURCE_LOD_ICON
        end

        wroi._GetFarIconConfig = function(self, info)
            return RESOURCE_ICON_CFG
        end

        wroi.RefreshInstancedFarIcon = function(self, info, forceAll)
            local path = self:_GetFarIconPath(info)
            local cfg = self:_GetFarIconConfig(info)
            if nil == path or "" == path then path = DEFAULT_RESOURCE_LOD_ICON end
            if nil == self.cachedWorldPos and self.pointIndex and SceneUtils and SceneUtils.TileIndexToWorld and ForceChangeScene then
                self.cachedWorldPos = SceneUtils.TileIndexToWorld(self.pointIndex, ForceChangeScene.World)
            end
            if nil == self.cachedWorldPos then return end

            local iconRenderer = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
            if not iconRenderer then return end

            if nil == self.iconHandle then
                self.iconHandle = iconRenderer:AddIcon(self.cachedWorldPos, path, cfg)
                self.iconPath = path
            elseif forceAll or self.iconPath ~= path then
                if forceAll and iconRenderer.RemoveIcon then
                    pcall(iconRenderer.RemoveIcon, iconRenderer, self.iconHandle)
                    self.iconHandle = iconRenderer:AddIcon(self.cachedWorldPos, path, cfg)
                else
                    self.iconHandle = iconRenderer:UpdateIcon(self.iconHandle, self.cachedWorldPos, path, cfg)
                end
                self.iconPath = path
            end
            if self.pointIndex and self.iconHandle ~= nil then
                _G._MasterResInstancedObjs = _G._MasterResInstancedObjs or {}
                _G._MasterResInstancedObjs[self.pointIndex] = self
            end
        end
        if type(wroi.DestroyInstancedFarIcon) == "function" then
            local origDestroyFar = wroi._origDestroyInstancedFarIcon or wroi.DestroyInstancedFarIcon
            wroi._origDestroyInstancedFarIcon = origDestroyFar
            wroi.DestroyInstancedFarIcon = function(self, ...)
                if self.pointIndex and _G._MasterResInstancedObjs then
                    _G._MasterResInstancedObjs[self.pointIndex] = nil
                end
                return origDestroyFar(self, ...)
            end
        end
    end

    local function applySmartInstancedLodState(self, info, forceAll)
        local toggles = _G._MasterToggles
        if toggles and (toggles.masterEnabled == false or toggles.showResources == false) then
            if self.RemoveInstancedModel then self:RemoveInstancedModel() end
            if self.DestroyInstancedFarIcon then self:DestroyInstancedFarIcon() end
            if self.RemoveInstancedLabel then self:RemoveInstancedLabel() end
            return
        end
        local rawLod = self.lodLv or 0
        local useNear3D = false
        if rawLod <= 2 and self.pointIndex then
            local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
            local px, py = FastIndexToXY(self.pointIndex)
            if math.abs(px - camX) <= 85 and math.abs(py - camY) <= 85 then
                useNear3D = true
            end
        end
        if useNear3D then
            self:RefreshInstancedModel(info, forceAll)
            if self.DestroyInstancedFarIcon then self:DestroyInstancedFarIcon() end
        else
            self:RemoveInstancedModel()
            self:RefreshInstancedFarIcon(info, forceAll)
        end
        self:RefreshInstancedLabel(info)
    end

    local function fastInstancedLodChange(self, lod)
        local oldLod = self.lodLv or 0
        if oldLod == lod then return end
        self.lodLv = lod
        if lod >= 3 and oldLod >= 3 then return end

        local px = self._cachedTileX
        local py = self._cachedTileY
        if not px or not py then
            px, py = FastIndexToXY(self.pointIndex)
            self._cachedTileX = px
            self._cachedTileY = py
        end
        local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
        local wasNear = oldLod <= 2 and math.abs(px - camX) <= 85 and math.abs(py - camY) <= 85
        local isNear = lod <= 2 and math.abs(px - camX) <= 85 and math.abs(py - camY) <= 85
        if wasNear == isNear and oldLod >= 3 and lod >= 3 then return end

        local info = mgr and mgr:GetPointInfo(self.pointIndex)
        if info then self:_ApplyInstancedLodState(info) end
    end

    local ok_wir, wir = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldInstancedRepresentation")
    if ok_wir and wir then
        wir.RefreshInstancedFarIcon = function(self, info, forceAll)
            local path = self:_GetFarIconPath(info)
            local cfg = self:_GetFarIconConfig(info)
            if nil == path or "" == path then return end
            if nil == self.cachedWorldPos and self.pointIndex and SceneUtils and SceneUtils.TileIndexToWorld and ForceChangeScene then
                self.cachedWorldPos = SceneUtils.TileIndexToWorld(self.pointIndex, ForceChangeScene.World)
            end
            if nil == self.cachedWorldPos then return end

            local iconRenderer = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
            if not iconRenderer then return end

            if nil == self.iconHandle then
                self.iconHandle = iconRenderer:AddIcon(self.cachedWorldPos, path, cfg)
                self.iconPath = path
            elseif forceAll or self.iconPath ~= path then
                if forceAll and iconRenderer.RemoveIcon then
                    pcall(iconRenderer.RemoveIcon, iconRenderer, self.iconHandle)
                    self.iconHandle = iconRenderer:AddIcon(self.cachedWorldPos, path, cfg)
                else
                    self.iconHandle = iconRenderer:UpdateIcon(self.iconHandle, self.cachedWorldPos, path, cfg)
                end
                self.iconPath = path
            end
        end

        wir._ApplyInstancedLodState = applySmartInstancedLodState
        wir._InstancedOnLodChanged = fastInstancedLodChange
    end
    if ok_wroi and wroi then
        wroi._ApplyInstancedLodState = applySmartInstancedLodState
        wroi._InstancedOnLodChanged = fastInstancedLodChange
        local wroiMt = getmetatable(wroi)
        if wroiMt and type(wroiMt.__index) == "table" then
            wroiMt.__index._ApplyInstancedLodState = applySmartInstancedLodState
            wroiMt.__index._InstancedOnLodChanged = fastInstancedLodChange
            wroiMt.__index.RefreshInstancedFarIcon = wroi.RefreshInstancedFarIcon
            wroiMt.__index._ShouldShowInstancedLabel = wroi._ShouldShowInstancedLabel
            wroiMt.__index._IsResourceLodVisible = wroi._IsResourceLodVisible
        end
    end

    -- Seasonal buildings
    local ok_wboil, wboil = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldBuildObjectInstancedLod")
    if ok_wboil and wboil then
        wboil.CreateGameObject = function(self)
            local baseCls = WorldPointObject
            if baseCls and baseCls.CreateGameObject then baseCls.CreateGameObject(self) end

            self.lodLv = CS.SceneManager.World ~= nil and CS.SceneManager.World:GetLodLevel() or 0
            local info = mgr and mgr:GetPointInfo(self.pointIndex)
            if nil == info then return end
            if self:_RefreshData(info) == false then return end

            self.cachedWorldPos = SceneUtils.TileIndexToWorld(self.pointIndex, ForceChangeScene.World)
            if (self.lodLv or 0) <= 2 then
                self:CreateModelInstance(info)
                self:CreateLabel(info)
            else
                self:CreateFarIcon(info)
                if self.DestroyLabel then self:DestroyLabel() end
            end
            self:_CheckOverlays(info)
        end

        wboil.OnLodChanged = function(self, lod)
            if self.lodLv == lod then return end
            local oldLod = self.lodLv or 0
            self.lodLv = lod
            local oldNear = oldLod <= 2
            local newNear = lod <= 2
            if oldNear ~= newNear then
                local info = mgr and mgr:GetPointInfo(self.pointIndex)
                if nil ~= info then self:_RefreshData(info) end
                if newNear then
                    if self.DestroyFarIcon then self:DestroyFarIcon() end
                    if info then
                        self:CreateModelInstance(info)
                        self:CreateLabel(info)
                    end
                else
                    if self.DestroyModelInstance then self:DestroyModelInstance() end
                    if self.DestroyLabel then self:DestroyLabel() end
                    if info then
                        self:CreateFarIcon(info)
                    end
                end
            end
            self:_OnLodSwitched()
            self:UpdateTargetAnchor()
        end
    end

    -- Player bases
    local ok_wbo, wbo = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldBuildObject")
    if ok_wbo and wbo then
        if not wbo.__masterHooked then
            wbo.__masterHooked = true
            local origSetAutoAdjustLod = wbo.SetAutoAdjustLod
            wbo.SetAutoAdjustLod = function(self, info)
                if origSetAutoAdjustLod then pcall(origSetAutoAdjustLod, self, info) end
                if not self.adjuster and self.gameObject and not IsNull(self.gameObject) then
                    self.adjuster = self.gameObject:GetComponent(rc.typeAutoAdjustLod)
                end
                if self.adjuster and not IsNull(self.adjuster) then
                    expandAdjuster(self.adjuster, false)
                    self.adjuster:UpdateLod((mgr and mgr.lodLv) or 1)
                end
                if info then pcall(self.SetBuildIconColor, self, info) end
            end

            local origOnMainModelLoaded = wbo._origOnMainModelLoaded or wbo.OnMainModelLoaded
            wbo._origOnMainModelLoaded = origOnMainModelLoaded
            wbo.OnMainModelLoaded = function(self, go, ...)
                if origOnMainModelLoaded then pcall(origOnMainModelLoaded, self, go, ...) end
                local target = (not IsNull(go) and go)
                    or (not IsNull(self.model) and self.model)
                    or (not IsNull(self.mainModel) and self.mainModel)
                    or (not IsNull(self.gameObject) and self.gameObject)
                if target then
                    optimizeInstance(target)
                end
            end

            local function resolveHqIconPathAndShield(info)
                local bi = info and info.buildInfo
                local iconPath = HQ_LOD_ICON.NEUTRAL
                local ownerUid = ""
                local aid = ""
                if bi then
                    if bi.ownerUid ~= nil then ownerUid = tostring(bi.ownerUid) end
                    if bi.allianceId ~= nil then aid = tostring(bi.allianceId) end
                end
                if ownerUid == "" and info then
                    if info.ownerUid ~= nil then ownerUid = tostring(info.ownerUid) end
                    if info.playerInfo and info.playerInfo.uid ~= nil then ownerUid = tostring(info.playerInfo.uid) end
                end
                local p = LuaEntry and LuaEntry.Player
                local myUid = (p and p.uid ~= nil) and tostring(p.uid) or ""
                local myAid = ""
                if p and p.allianceId ~= nil and tostring(p.allianceId) ~= "" then
                    myAid = tostring(p.allianceId)
                elseif DataCenter and DataCenter.AllianceManager and DataCenter.AllianceManager.GetAllianceId then
                    local okA, aVal = pcall(DataCenter.AllianceManager.GetAllianceId, DataCenter.AllianceManager)
                    if okA and aVal ~= nil then myAid = tostring(aVal) end
                end
                local resolvedCityType = nil
                local okHli, hliMod = pcall(require, "SlgEngine.DataCenter.WorldPointManager.HighLodIconUtil")
                if okHli and hliMod and type(hliMod.ResolveCityLodType) == "function" and info then
                    local okRt, rt = pcall(hliMod.ResolveCityLodType, info)
                    if okRt and tonumber(rt) then resolvedCityType = tonumber(rt) end
                end
                if (myUid ~= "" and ownerUid == myUid) or resolvedCityType == 1001 then
                    iconPath = HQ_LOD_ICON.SELF
                elseif (myAid ~= "" and aid ~= "" and aid == myAid) or resolvedCityType == 1002 then
                    iconPath = HQ_LOD_ICON.ALLY
                elseif aid ~= "" then
                    iconPath = HQ_LOD_ICON.ENEMY
                else
                    if p and p.GetSelfServerId then
                        local okS, valS = pcall(p.GetSelfServerId, p)
                        if okS and valS ~= nil then
                            local mySid = tonumber(valS)
                            local hqSid = bi and tonumber(bi.serverId or 0) or 0
                            if mySid and hqSid > 0 and mySid ~= hqSid then
                                iconPath = HQ_LOD_ICON.ENEMY
                            end
                        end
                    end
                end
                local protectEnd = (bi and tonumber(bi.protectEndTime or 0)) or 0
                local hasShield = (protectEnd > 0 and protectEnd > os.time())
                return iconPath, hasShield
            end

            local function isPlayerHqPoint(self, info)
                local pType = (info and (info.pointType or info.PointType)) or self.pointType
                if pType == 6 then return true end
                local bi = info and info.buildInfo
                local bid = bi and (bi.buildId or bi.itemId)
                return bid == 400000
            end

            wbo._ClearProxyVisual = function(self)
                local ir = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
                if self._proxyIconHandle ~= nil then
                    if ir and ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyIconHandle) end
                    self._proxyIconHandle = nil
                    self._proxyIconPath = nil
                end
                if self._proxyShieldHandle ~= nil then
                    if ir and ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyShieldHandle) end
                    self._proxyShieldHandle = nil
                end
                if self.pointIndex ~= nil and _G._MasterProxyHQs then
                    _G._MasterProxyHQs[self.pointIndex] = nil
                end
            end

            wbo._EnsureProxyVisual = function(self, info, forceRescale)
                local pIdx = self.pointIndex
                if not pIdx or pIdx <= 0 then return end
                local toggles = _G._MasterToggles
                if toggles and (toggles.masterEnabled == false or toggles.showHQs == false) then
                    self:_ClearProxyVisual()
                    self._isProxyMode = true
                    return
                end
                info = info or (mgr and mgr.GetPointInfo and mgr:GetPointInfo(pIdx))
                if nil == self.cachedWorldPos and SceneUtils and SceneUtils.TileIndexToWorld and ForceChangeScene then
                    self.cachedWorldPos = SceneUtils.TileIndexToWorld(pIdx, ForceChangeScene.World)
                end
                if nil == self.cachedWorldPos then return end
                local ir = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
                if not ir or not ir.AddIcon then return end

                local iconPath, hasShield = resolveHqIconPathAndShield(info)
                if self._proxyIconHandle == nil then
                    local okAdd, handle = pcall(ir.AddIcon, ir, self.cachedWorldPos, iconPath, HQ_ICON_CFG)
                    if okAdd and handle ~= nil then
                        self._proxyIconHandle = handle
                        self._proxyIconPath = iconPath
                    end
                elseif forceRescale then
                    if ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyIconHandle) end
                    self._proxyIconHandle = nil
                    local okAdd, handle = pcall(ir.AddIcon, ir, self.cachedWorldPos, iconPath, HQ_ICON_CFG)
                    if okAdd and handle ~= nil then
                        self._proxyIconHandle = handle
                        self._proxyIconPath = iconPath
                    end
                elseif self._proxyIconPath ~= iconPath and ir.UpdateIcon then
                    local okUpd, handle = pcall(ir.UpdateIcon, ir, self._proxyIconHandle, self.cachedWorldPos, iconPath, HQ_ICON_CFG)
                    if okUpd then
                        if handle ~= nil then self._proxyIconHandle = handle end
                        self._proxyIconPath = iconPath
                    end
                end

                if hasShield then
                    if self._proxyShieldHandle == nil then
                        local okSh, shHandle = pcall(ir.AddIcon, ir, self.cachedWorldPos, HQ_LOD_ICON.SHIELD, HQ_SHIELD_CFG)
                        if okSh and shHandle ~= nil then
                            self._proxyShieldHandle = shHandle
                        end
                    elseif forceRescale then
                        if ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyShieldHandle) end
                        self._proxyShieldHandle = nil
                        local okSh, shHandle = pcall(ir.AddIcon, ir, self.cachedWorldPos, HQ_LOD_ICON.SHIELD, HQ_SHIELD_CFG)
                        if okSh and shHandle ~= nil then
                            self._proxyShieldHandle = shHandle
                        end
                    end
                elseif self._proxyShieldHandle ~= nil then
                    if ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyShieldHandle) end
                    self._proxyShieldHandle = nil
                end

                self._isProxyMode = true
                if _G._MasterProxyHQs then _G._MasterProxyHQs[pIdx] = self end
                if _G._MasterNear3DHQs then _G._MasterNear3DHQs[pIdx] = nil end
            end

            if type(wbo.CreateMain) == "function" then
                local origCreateMain = wbo._origCreateMain or wbo.CreateMain
                wbo._origCreateMain = origCreateMain
                wbo.CreateMain = function(self, info, ...)
                    local curLod = (mgr and mgr.lodLv) or 1
                    local isNear = (curLod <= 2)
                    if isNear and self.pointIndex then
                        local px = self._cachedTileX
                        local py = self._cachedTileY
                        if not px or not py then
                            px, py = FastIndexToXY(self.pointIndex)
                            self._cachedTileX = px
                            self._cachedTileY = py
                        end
                        local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
                        if math.abs(px - camX) > 110 or math.abs(py - camY) > 110 then
                            isNear = false
                        end
                    end
                    info = info or (mgr and mgr.GetPointInfo and self.pointIndex and mgr:GetPointInfo(self.pointIndex))
                    if isNear then
                        self:_ClearProxyVisual()
                        self._isProxyMode = false
                        self._masterMainCreated = true
                        if self.pointIndex and _G._MasterNear3DHQs then
                            _G._MasterNear3DHQs[self.pointIndex] = self
                        end
                        return origCreateMain(self, info, ...)
                    end
                    if isPlayerHqPoint(self, info) then
                        self:_EnsureProxyVisual(info, false)
                        return
                    end
                    self._masterMainCreated = true
                    return origCreateMain(self, info, ...)
                end
            end

            wbo.CheckIdleShowAnim = function(self) end
            wbo.OnRandomNextIdleAnim = function(self) end
            wbo.RandomNextPlayIdleTime = function(self) return 999999 end

            local origSetProtectRenderVisible = wbo.SetProtectRenderVisible
            wbo.SetProtectRenderVisible = function(self, isVisible)
                local info = mgr and mgr:GetPointInfo(self.pointIndex)
                if self._isProxyMode and self._EnsureProxyVisual then
                    pcall(self._EnsureProxyVisual, self, info, false)
                end
                local bi = info and info.buildInfo
                local protectEnd = tonumber(bi and bi.protectEndTime) or 0
                local hasShield = (protectEnd > 0) and (protectEnd > os.time())

                if hasShield then
                    if origSetProtectRenderVisible then pcall(origSetProtectRenderVisible, self, true) end
                    if self.protectRender and not IsNull(self.protectRender) then
                        if self.cachedWorldPos and self.protectRender.transform then
                            self.protectRender.transform.position = self.cachedWorldPos
                            local curLod = (mgr and mgr.lodLv) or 1
                            if curLod >= 4 then
                                self.protectRender.transform.localScale = rc.vecScale25
                            else
                                self.protectRender.transform.localScale = rc.vecOne
                            end
                        end
                        if self._cachedProtectRendererTarget ~= self.protectRender or self._cachedProtectRenderer == nil then
                            self._cachedProtectRendererTarget = self.protectRender
                            self._cachedProtectRenderer = self.protectRender:GetComponent(rc.typeRenderer) or false
                        end
                        local prMesh = self._cachedProtectRenderer
                        if prMesh and not IsNull(prMesh) then
                            if prMesh.shadowCastingMode ~= rc.shadowOff then
                                prMesh.shadowCastingMode = rc.shadowOff
                            end
                            if prMesh.receiveShadows ~= false then
                                prMesh.receiveShadows = false
                            end
                        end
                        if self.protectRender.enabled == false then self.protectRender.enabled = true end
                        if self.protectRender.gameObject and not self.protectRender.gameObject.activeSelf then
                            self.protectRender.gameObject:SetActive(true)
                        end
                    end
                else
                    if origSetProtectRenderVisible then pcall(origSetProtectRenderVisible, self, isVisible) end
                end
            end

            local function fastBuildLodChange(self, lod)
                local oldLod = self.lodLv or 0
                local px = self._cachedTileX
                local py = self._cachedTileY
                if not px or not py then
                    px, py = FastIndexToXY(self.pointIndex)
                    self._cachedTileX = px
                    self._cachedTileY = py
                end
                local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
                local isNear = (lod <= 2) and math.abs(px - camX) <= 110 and math.abs(py - camY) <= 110
                local info = mgr and mgr:GetPointInfo(self.pointIndex)
                local isHq = isPlayerHqPoint(self, info)
                local shouldProxy = (not isNear) and isHq

                if oldLod == lod and self._isProxyMode ~= nil then
                    if not isHq then
                        return
                    end
                    if self._isProxyMode == shouldProxy then
                        if shouldProxy or (self.instance and self._masterMainCreated ~= false) then
                            return
                        end
                    end
                end
                self.lodLv = lod

                if shouldProxy then
                    if self._isProxyMode and oldLod >= 3 and lod >= 3 then
                        return
                    end
                    if self.gameObject and not IsNull(self.gameObject) and self.gameObject.SetActive then
                        pcall(self.gameObject.SetActive, self.gameObject, false)
                    end
                    if self.pointIndex and _G._MasterNear3DHQs then
                        _G._MasterNear3DHQs[self.pointIndex] = nil
                    end
                    self:_EnsureProxyVisual(info, false)
                    return
                end

                if self._isProxyMode then
                    self:_ClearProxyVisual()
                    self._isProxyMode = false
                end
                if isNear and self.pointIndex and _G._MasterNear3DHQs then
                    _G._MasterNear3DHQs[self.pointIndex] = self
                end
                if self.gameObject and not IsNull(self.gameObject) and self.gameObject.SetActive then
                    pcall(self.gameObject.SetActive, self.gameObject, true)
                end

                if not self.adjuster and self.gameObject and not IsNull(self.gameObject) then
                    self.adjuster = self.gameObject:GetComponent(typeof(CS.AutoAdjustLod))
                end
                if self.adjuster and not IsNull(self.adjuster) then
                    self.adjuster:UpdateLod(lod)
                end

                if info and self.CheckShowEffect then
                    pcall(self.CheckShowEffect, self, info, lod)
                end
                if isNear and self.CreateMain and (not self.instance or not self._masterMainCreated) then
                    pcall(self.CreateMain, self, info)
                end
            end

            local origWboDestroy = wbo._origDestroy or wbo.Destroy
            wbo._origDestroy = origWboDestroy
            wbo.Destroy = function(self, ...)
                if self._ClearProxyVisual then
                    pcall(self._ClearProxyVisual, self)
                end
                if self.pointIndex ~= nil then
                    if _G._MasterProxyHQs then _G._MasterProxyHQs[self.pointIndex] = nil end
                    if _G._MasterNear3DHQs then _G._MasterNear3DHQs[self.pointIndex] = nil end
                end
                self._isProxyMode = nil
                self._masterMainCreated = nil
                if origWboDestroy then
                    return origWboDestroy(self, ...)
                end
            end

            wbo.LodChange = fastBuildLodChange
            local wboMt = getmetatable(wbo)
            if wboMt and type(wboMt.__index) == "table" then
                wboMt.__index.LodChange = fastBuildLodChange
                wboMt.__index.CreateMain = wbo.CreateMain
                wboMt.__index.Destroy = wbo.Destroy
                wboMt.__index._EnsureProxyVisual = wbo._EnsureProxyVisual
                wboMt.__index._ClearProxyVisual = wbo._ClearProxyVisual
            end
        end
    end

    -- Player HQ Labels & Depth Occlusion Fix
    local ok_uiwl, uiwl = pcall(require, "SlgEngine.DataCenter.WorldPointManager.UIWorldLabel")
    if ok_uiwl and uiwl and not uiwl.__masterLabelHooked then
        uiwl.__masterLabelHooked = true
        local function fixNameDepthAndPosition(self)
            if self.nameObj and not IsNull(self.nameObj) then
                self.nameObj.transform.localPosition = CS.UnityEngine.Vector3(0, -0.42, -0.60)
                local sr = self.nameObj:GetComponent(typeof(CS.UnityEngine.SpriteRenderer))
                if sr and not IsNull(sr) then
                    sr.sortingOrder = 50
                    if not sr.enabled then sr.enabled = true end
                end
                if self.nameTxt and not IsNull(self.nameTxt) then
                    local mr = self.nameTxt:GetComponent(typeof(CS.UnityEngine.MeshRenderer))
                    if mr and not IsNull(mr) then
                        mr.sortingOrder = 51
                        if not mr.enabled then mr.enabled = true end
                        if mr.material then
                            mr.material:SetFloat("_ZTest", 8)
                        end
                    end
                end
            end
        end

        local origSetName = uiwl.SetName
        uiwl.SetName = function(self, name, color, needFitLevel, needFitCountry)
            if origSetName then pcall(origSetName, self, name, color, needFitLevel, needFitCountry) end
            fixNameDepthAndPosition(self)
        end

        local origSetNameAutoFit = uiwl.SetNameAutoFit
        uiwl.SetNameAutoFit = function(self, ...)
            if origSetNameAutoFit then pcall(origSetNameAutoFit, self, ...) end
            fixNameDepthAndPosition(self)
        end
    end

    -- Zombies and monsters overhaul (GPU-instanced proxy at lodLv >= 3 or distant, lazy near-3D promotion)
    local ok_wmo, wmo = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldMonsterObject")
    if ok_wmo and wmo then
        local origRefreshLod = wmo._origRefreshLodType or wmo.RefreshLodType
        wmo._origRefreshLodType = origRefreshLod
        wmo.RefreshLodType = function(self)
            if self._isProxyMode then return end
            if self.lodSetObj and not IsNull(self.lodSetObj) and self.lodSetObj.gameObject then
                self.lodSetObj.gameObject:SetActive(true)
            end
            if self.lodSetObj_2 and not IsNull(self.lodSetObj_2) and self.lodSetObj_2.gameObject then
                self.lodSetObj_2.gameObject:SetActive(true)
            end
            if self.lodSetObj_3 and not IsNull(self.lodSetObj_3) and self.lodSetObj_3.gameObject then
                self.lodSetObj_3.gameObject:SetActive(true)
            end
        end

        local origCreateGO = wmo._origCreateGO or wmo.CreateGameObject
        wmo._origCreateGO = origCreateGO
        local origOnCreateGO = wmo._origOnCreateGO or wmo.OnCreateGameObject
        wmo._origOnCreateGO = origOnCreateGO
        local origDestroy = wmo._origDestroy or wmo.Destroy
        wmo._origDestroy = origDestroy
        local origUpdateGO = wmo._origUpdateGO or wmo.UpdateGameObject
        wmo._origUpdateGO = origUpdateGO
        local origSetIsBattle = wmo._origSetIsBattle or wmo.SetIsBattle
        wmo._origSetIsBattle = origSetIsBattle
        local origPlayAnim = wmo._origPlayAnim or wmo.PlayAnim
        wmo._origPlayAnim = origPlayAnim

        wmo._ShouldUseNear3D = function(self, info)
            local toggles = _G._MasterToggles
            local pIdx = self.pointIndex
            if not pIdx or pIdx <= 0 then
                return "NEAR3D"
            end
            local px = self._cachedTileX
            local py = self._cachedTileY
            if not px or not py then
                px, py = FastIndexToXY(pIdx)
                self._cachedTileX = px
                self._cachedTileY = py
            end
            local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
            local dist = math.max(math.abs(px - camX), math.abs(py - camY))
            if toggles then
                if toggles.masterEnabled == false and dist > 48 then
                    return "HIDDEN"
                end
                info = info or (mgr and mgr.GetPointInfo and mgr:GetPointInfo(pIdx))
                local cat = GetMonsterCategory({ pointInfo = info, _parsedExtra = self.monsterInfo })
                if (cat == "BOOMER" or cat == "BOSS") and toggles.showBoomers == false then
                    return "HIDDEN"
                elseif cat == "ZOMBIE" and toggles.showZombies == false then
                    return "HIDDEN"
                end
            end
            if self.isInBattle == true then
                return "NEAR3D"
            end
            local curLod = (mgr and mgr.lodLv) or 1
            if curLod >= 3 then
                return "PROXY"
            end
            if dist <= MONSTER_NEAR_3D_RADIUS then
                return "NEAR3D"
            end
            return "PROXY"
        end

        wmo._EnsureProxyVisual = function(self, info, forceRescale)
            local pIdx = self.pointIndex
            if not pIdx or pIdx <= 0 then return end
            info = info or (mgr and mgr.GetPointInfo and mgr:GetPointInfo(pIdx))
            local toggles = _G._MasterToggles
            if toggles then
                local hiddenByToggle = false
                if toggles.masterEnabled == false then
                    local px = self._cachedTileX
                    local py = self._cachedTileY
                    if not px or not py then
                        px, py = FastIndexToXY(pIdx)
                        self._cachedTileX = px
                        self._cachedTileY = py
                    end
                    local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
                    if math.max(math.abs(px - camX), math.abs(py - camY)) > 48 then
                        hiddenByToggle = true
                    end
                end
                if not hiddenByToggle then
                    local tCat = GetMonsterCategory({ pointInfo = info, _parsedExtra = self.monsterInfo })
                    if (tCat == "BOOMER" or tCat == "BOSS") and toggles.showBoomers == false then
                        hiddenByToggle = true
                    elseif tCat == "ZOMBIE" and toggles.showZombies == false then
                        hiddenByToggle = true
                    end
                end
                if hiddenByToggle then
                    self:_ClearProxyVisual()
                    self._isProxyMode = true
                    return
                end
            end
            if _G._MasterProxyMonsters then
                if self._isProxyMode then
                    _G._MasterProxyMonsters[pIdx] = self
                else
                    _G._MasterProxyMonsters[pIdx] = nil
                end
            end
            if nil == self.cachedWorldPos and SceneUtils and SceneUtils.TileIndexToWorld and ForceChangeScene then
                self.cachedWorldPos = SceneUtils.TileIndexToWorld(pIdx, ForceChangeScene.World)
            end
            if nil == self.cachedWorldPos then return end

            local mi = (info and info.monsterInfo) or (info and info._parsedExtra) or self.monsterInfo
            if not mi and info and info.extraInfo and PBController and PBController.ParsePbFromBytes then
                local okPb, parsed = pcall(PBController.ParsePbFromBytes, info.extraInfo, "protobuf.WorldPointMonster")
                if okPb and parsed then
                    mi = parsed
                    info._parsedExtra = parsed
                end
            end
            if mi then
                self.monsterInfo = mi
            end

            local cat = GetMonsterCategory({ pointInfo = info, _parsedExtra = mi })
            local path = MONSTER_LOD_ICON[cat] or MONSTER_LOD_ICON.ZOMBIE
            local cfg = (cat == "BOSS" or cat == "BOOMER") and MONSTER_BOSS_CFG or MONSTER_ICON_CFG

            local ir = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
            if ir and ir.AddIcon then
                local function isIconReadyInRenderer(renderer, handleVal, iconPath)
                    local atlas = renderer.atlas
                    local hasAtlas = (type(atlas) == "table")
                    local hasAtlasHandles = (type(renderer.atlasHandles) == "table")
                    if handleVal ~= nil and hasAtlasHandles and renderer.atlasHandles[handleVal] ~= nil then
                        if not hasAtlas or atlas.ready == true then
                            return true
                        end
                    end
                    local batches = renderer.batches
                    if type(batches) == "table" then
                        local batch = batches[iconPath]
                        return (batch ~= nil and batch.ready == true)
                    end
                    if hasAtlas or hasAtlasHandles then
                        return false
                    end
                    return true
                end
                if self._proxyIconHandle == nil then
                    local okAdd, handle = pcall(ir.AddIcon, ir, self.cachedWorldPos, path, cfg)
                    if okAdd and handle ~= nil then
                        self._proxyIconHandle = handle
                        self._proxyIconPath = path
                        if isIconReadyInRenderer(ir, handle, path) then
                            _MonsterFallbackBatch.Remove(pIdx)
                        else
                            _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
                        end
                    else
                        _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
                    end
                elseif forceRescale then
                    if ir.RemoveIcon then pcall(ir.RemoveIcon, ir, self._proxyIconHandle) end
                    self._proxyIconHandle = nil
                    local okAdd, handle = pcall(ir.AddIcon, ir, self.cachedWorldPos, path, cfg)
                    if okAdd and handle ~= nil then
                        self._proxyIconHandle = handle
                        self._proxyIconPath = path
                        if isIconReadyInRenderer(ir, handle, path) then
                            _MonsterFallbackBatch.Remove(pIdx)
                        else
                            _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
                        end
                    else
                        _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
                    end
                elseif self._proxyIconPath ~= path and ir.UpdateIcon then
                    local okUpd, handle = pcall(ir.UpdateIcon, ir, self._proxyIconHandle, self.cachedWorldPos, path, cfg)
                    if okUpd then
                        if handle ~= nil then
                            self._proxyIconHandle = handle
                        end
                        self._proxyIconPath = path
                        if isIconReadyInRenderer(ir, self._proxyIconHandle, path) then
                            _MonsterFallbackBatch.Remove(pIdx)
                        else
                            _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
                        end
                    end
                elseif isIconReadyInRenderer(ir, self._proxyIconHandle, self._proxyIconPath or path) then
                    _MonsterFallbackBatch.Remove(pIdx)
                end
            else
                _MonsterFallbackBatch.Set(pIdx, self.cachedWorldPos, cfg)
            end

            local curLod = (mgr and mgr.lodLv) or 1
            local lr = mgr and mgr.GetLabelRenderer and mgr:GetLabelRenderer()
            if curLod <= 4 and mi and mi.monsterId then
                local mId = mi.monsterId
                local cachedLv = _G._MasterMonsterLevelCache and _G._MasterMonsterLevelCache[mId]
                if cachedLv ~= nil then
                    self.monsterLevel = cachedLv
                else
                    local mtm = DataCenter and DataCenter.MonsterTemplateManager
                    if mtm and mtm.GetTableValue then
                        local okLv, lvVal = pcall(mtm.GetTableValue, mtm, mId, "level")
                        if okLv and lvVal ~= nil then
                            local numLv = tonumber(lvVal)
                            if numLv then
                                if _G._MasterMonsterLevelCache then
                                    _G._MasterMonsterLevelCache[mId] = numLv
                                end
                                self.monsterLevel = numLv
                            end
                        end
                    end
                end
                local lvNum = tonumber(self.monsterLevel or 1) or 1
                if lr and lr.AddLabel then
                    if self._proxyLabelHandle ~= nil and self._proxyLabelLv ~= lvNum then
                        if lr.RemoveLabel then
                            pcall(lr.RemoveLabel, lr, self._proxyLabelHandle)
                            self._proxyLabelHandle = nil
                            self._proxyLabelLv = nil
                        elseif lr.UpdateLabel then
                            local okUpdL, lHandle = pcall(lr.UpdateLabel, lr, self._proxyLabelHandle, self.cachedWorldPos, lvNum)
                            if okUpdL and lHandle ~= nil then
                                self._proxyLabelHandle = lHandle
                                self._proxyLabelLv = lvNum
                            end
                        end
                    end
                    if self._proxyLabelHandle == nil then
                        local okLbl, lHandle = pcall(lr.AddLabel, lr, self.cachedWorldPos, lvNum, MONSTER_LABEL_CFG)
                        if okLbl and lHandle ~= nil then
                            self._proxyLabelHandle = lHandle
                            self._proxyLabelLv = lvNum
                        end
                    end
                end
                if self._proxyLabelHandle ~= nil then
                    if pIdx and _G._MasterProxyMonsterLabels then
                        _G._MasterProxyMonsterLabels[pIdx] = self
                    end
                elseif pIdx and _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[pIdx] = nil
                end
            elseif self._proxyLabelHandle ~= nil then
                if lr and lr.RemoveLabel then
                    pcall(lr.RemoveLabel, lr, self._proxyLabelHandle)
                end
                self._proxyLabelHandle = nil
                self._proxyLabelLv = nil
                if pIdx and _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[pIdx] = nil
                end
            elseif pIdx and _G._MasterProxyMonsterLabels then
                _G._MasterProxyMonsterLabels[pIdx] = nil
            end
        end

        wmo._ClearProxyVisual = function(self)
            if self._proxyIconHandle ~= nil then
                local ir = mgr and mgr.GetIconRenderer and mgr:GetIconRenderer()
                if ir and ir.RemoveIcon then
                    pcall(ir.RemoveIcon, ir, self._proxyIconHandle)
                end
                self._proxyIconHandle = nil
                self._proxyIconPath = nil
            end
            if self._proxyLabelHandle ~= nil then
                local lr = mgr and mgr.GetLabelRenderer and mgr:GetLabelRenderer()
                if lr and lr.RemoveLabel then
                    pcall(lr.RemoveLabel, lr, self._proxyLabelHandle)
                end
                self._proxyLabelHandle = nil
                self._proxyLabelLv = nil
            end
            if self.pointIndex ~= nil then
                if _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[self.pointIndex] = nil
                end
                if _G._MasterProxyMonsters then
                    _G._MasterProxyMonsters[self.pointIndex] = nil
                end
                _MonsterFallbackBatch.Remove(self.pointIndex)
            end
        end

        wmo._ApplyMonsterLodState = function(self, info)
            local mode = self:_ShouldUseNear3D(info)
            if mode == "HIDDEN" then
                if self.gameObject or self.instance then
                    if origDestroy then pcall(origDestroy, self) end
                    self.gameObject = nil
                    self.instance = nil
                    self.model = nil
                    self.anims = nil
                    self.gpuAnims = nil
                    self.cityLabels = nil
                end
                self:_ClearProxyVisual()
                self._isProxyMode = true
                if self.pointIndex then _G._MasterNear3DMonsters[self.pointIndex] = nil end
            elseif mode == "PROXY" then
                if self.gameObject or self.instance then
                    if origDestroy then pcall(origDestroy, self) end
                    self.gameObject = nil
                    self.instance = nil
                    self.model = nil
                    self.anims = nil
                    self.gpuAnims = nil
                    self.cityLabels = nil
                end
                self._isProxyMode = true
                if self.pointIndex then _G._MasterNear3DMonsters[self.pointIndex] = nil end
                self:_EnsureProxyVisual(info)
            else
                self:_ClearProxyVisual()
                self._isProxyMode = false
                if self.pointIndex then _G._MasterNear3DMonsters[self.pointIndex] = self end
                if not self.gameObject and not self.instance then
                    if origCreateGO then origCreateGO(self) end
                elseif self.gameObject and not IsNull(self.gameObject) and self.gameObject.SetActive then
                    self.gameObject:SetActive(true)
                end
            end
        end

        wmo.CreateGameObject = function(self)
            local pIdx = self.pointIndex
            if not pIdx or pIdx <= 0 then
                if origCreateGO then return origCreateGO(self) end
                return
            end
            local info = mgr and mgr.GetPointInfo and mgr:GetPointInfo(pIdx)
            local mode = self:_ShouldUseNear3D(info)
            if mode == "HIDDEN" then
                self:_ClearProxyVisual()
                self._isProxyMode = true
                _G._MasterNear3DMonsters[pIdx] = nil
                return
            elseif mode == "PROXY" then
                self._isProxyMode = true
                _G._MasterNear3DMonsters[pIdx] = nil
                self:_EnsureProxyVisual(info)
                return
            end
            self:_ClearProxyVisual()
            self._isProxyMode = false
            _G._MasterNear3DMonsters[pIdx] = self
            if origCreateGO then return origCreateGO(self) end
        end

        wmo.OnCreateGameObject = function(self, ...)
            if self._isProxyMode then
                local firstArg = select(1, ...)
                if not self.gameObject and firstArg and not IsNull(firstArg) then
                    if type(firstArg) == "table" and firstArg.gameObject and not IsNull(firstArg.gameObject) then
                        self.gameObject = firstArg.gameObject
                    elseif type(firstArg) == "table" and firstArg.Result and not IsNull(firstArg.Result) then
                        self.gameObject = firstArg.Result
                    elseif type(firstArg) == "userdata" or (type(firstArg) == "table" and (firstArg.SetActive or firstArg.GetComponentsInChildren)) then
                        self.gameObject = firstArg
                    end
                end
                if self.gameObject and not IsNull(self.gameObject) then
                    if self.GameObjectDestroy then
                        pcall(self.GameObjectDestroy, self, self.gameObject)
                    elseif CS and CS.UnityEngine and CS.UnityEngine.Object and CS.UnityEngine.Object.Destroy then
                        pcall(CS.UnityEngine.Object.Destroy, self.gameObject)
                    elseif self.gameObject.SetActive then
                        pcall(self.gameObject.SetActive, self.gameObject, false)
                    end
                end
                if self.instance and type(self.instance) == "table" and self.instance.Destroy then
                    pcall(self.instance.Destroy, self.instance)
                end
                self.gameObject = nil
                self.instance = nil
                self.model = nil
                self.anims = nil
                self.gpuAnims = nil
                self.cityLabels = nil
                if self.pointIndex and _G._MasterNear3DMonsters then
                    _G._MasterNear3DMonsters[self.pointIndex] = nil
                end
                return
            end
            local r = origOnCreateGO and origOnCreateGO(self, ...) or nil
            local target = (not IsNull(self.gameObject) and self.gameObject)
                or (not IsNull(self.model) and self.model)
            if target then
                optimizeInstance(target)
            end
            if self.RefreshLodType then
                self:RefreshLodType()
            end
            return r
        end

        wmo.UpdateGameObject = function(self, ...)
            local info = mgr and mgr.GetPointInfo and mgr:GetPointInfo(self.pointIndex)
            local vp = mgr and mgr.allViewPoints and self.pointIndex and mgr.allViewPoints[self.pointIndex]
            if type(vp) == "table" then
                vp._monsterCat = nil
                vp._parsedExtra = nil
            end
            if info then
                if info.monsterInfo then
                    self.monsterInfo = info.monsterInfo
                elseif info.extraInfo then
                    info._parsedExtra = nil
                    self.monsterInfo = nil
                end
            end
            if self._isProxyMode then
                self:_ApplyMonsterLodState(info)
                return
            end
            local r = origUpdateGO and origUpdateGO(self, ...) or nil
            self:_ApplyMonsterLodState(info)
            return r
        end

        wmo.Destroy = function(self, ...)
            self:_ClearProxyVisual()
            if self.pointIndex ~= nil then
                _G._MasterNear3DMonsters[self.pointIndex] = nil
                if _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[self.pointIndex] = nil
                end
                if _G._MasterProxyMonsters then
                    _G._MasterProxyMonsters[self.pointIndex] = nil
                end
            end
            self._isProxyMode = nil
            if origDestroy and (self.gameObject or self.instance) then
                return origDestroy(self, ...)
            end
            self.monsterInfo = nil
            self.model = nil
            if self.RemoveAllListeners then
                pcall(self.RemoveAllListeners, self)
            end
        end

        wmo.SetIsBattle = function(self, value, ...)
            if value == true and self._isProxyMode then
                self:_ClearProxyVisual()
                self._isProxyMode = false
                if self.pointIndex then _G._MasterNear3DMonsters[self.pointIndex] = self end
                if origCreateGO and not self.gameObject and not self.instance then
                    pcall(origCreateGO, self)
                end
            end
            if origSetIsBattle then
                return origSetIsBattle(self, value, ...)
            end
        end

        -- Skip expensive 3D skeletal animations on Zombies when proxied or zoomed out to 2D icons (lodLv >= 3)
        if origPlayAnim then
            wmo.PlayAnim = function(self, animName, ...)
                if self._isProxyMode or not self.gameObject then
                    return
                end
                local curLod = (mgr and mgr.lodLv) or 1
                if curLod >= 3 and animName == "idle" then
                    return
                end
                return origPlayAnim(self, animName, ...)
            end
        end

        wmo.__masterMonsterHooked = true
    end

    -- Preserve click-to-inspect/attack on GPU-instanced proxied monsters
    local ok_wim, wim = pcall(require, "Scene.WorldScene.SubModule.WorldInputManager")
    if ok_wim and wim and wim.__masterClickHooked ~= "v8.5b" then
        wim.__masterClickHooked = "v8.5b"
        local _resolvedInClick = nil
        local _lastInputClickArg1 = nil
        local _lastInputClickArg2 = nil

        local function resolveProxyMonsterClick(posOrIdx)
            local curMgr = DataCenter and DataCenter.WorldPointManager
            if not curMgr or not curMgr.allViewPoints or posOrIdx == nil then return nil end
            local tileIndex = nil
            local posType = type(posOrIdx)
            if posType == "number" then
                tileIndex = posOrIdx
            elseif posType == "table" or posType == "userdata" then
                if posType == "table" and (posOrIdx.pointIndex or posOrIdx.tileIndex or posOrIdx.mainIndex) then
                    tileIndex = tonumber(posOrIdx.pointIndex or posOrIdx.tileIndex or posOrIdx.mainIndex)
                elseif SceneUtils and ForceChangeScene then
                    if SceneUtils.WorldToTileIndex then
                        local okTi, ti = pcall(SceneUtils.WorldToTileIndex, posOrIdx, ForceChangeScene.World)
                        if okTi and type(ti) == "number" and ti > 0 then
                            tileIndex = ti
                        end
                    end
                    if not tileIndex and SceneUtils.WorldToTileXZ and posOrIdx.x ~= nil then
                        local wz = (posOrIdx.z ~= nil) and posOrIdx.z or posOrIdx.y
                        if wz ~= nil then
                            local okXz, tx, ty = pcall(SceneUtils.WorldToTileXZ, posOrIdx.x, wz, ForceChangeScene.World)
                            if okXz and type(tx) == "number" and type(ty) == "number" and tx >= 0 and ty >= 0 then
                                tileIndex = ty * (TileCountX or 1000) + tx + 1
                            end
                        end
                    end
                end
            else
                return nil
            end
            if not tileIndex or tileIndex <= 0 then return nil end
            local vp = curMgr.allViewPoints[tileIndex]
            local mainIdx = (type(vp) == "table" and vp.mainIndex) or tileIndex
            local obj = curMgr.allObj and curMgr.allObj[mainIdx]
            if obj and obj._isProxyMode then
                return mainIdx, obj
            end
            local proxyHq = _G._MasterProxyHQs and _G._MasterProxyHQs[mainIdx]
            if proxyHq then
                return mainIdx, proxyHq
            end
            local proxyMon = _G._MasterProxyMonsters and _G._MasterProxyMonsters[mainIdx]
            if proxyMon then
                return mainIdx, proxyMon
            end
            return nil
        end

        local function resolveWorldClickPosFromWim(selfWim)
            if selfWim then
                local direct = selfWim.curClickPos or selfWim.clickPos or selfWim.touchWorldPos
                if direct ~= nil then return direct end
                if type(selfWim.GetClickWorldBulidingPos) == "function" then
                    local okBp, bp = pcall(selfWim.GetClickWorldBulidingPos, selfWim)
                    if okBp and bp ~= nil then return bp end
                end
                if type(selfWim.GetCurIndex) == "function" then
                    local okCi, ci = pcall(selfWim.GetCurIndex, selfWim)
                    if okCi and type(ci) == "number" and ci > 0 then return ci end
                end
            end
            if _lastInputClickArg1 ~= nil then
                if type(_lastInputClickArg1) == "number" then
                    return _lastInputClickArg1
                elseif (type(_lastInputClickArg1) == "table" or type(_lastInputClickArg1) == "userdata") and _lastInputClickArg1.z ~= nil and _lastInputClickArg1.z ~= 0 then
                    return _lastInputClickArg1
                end
            end
            local mainCam = CS and CS.UnityEngine and CS.UnityEngine.Camera and CS.UnityEngine.Camera.main
            local inp = CS and CS.UnityEngine and CS.UnityEngine.Input
            local screenPos = ((type(_lastInputClickArg1) == "table" or type(_lastInputClickArg1) == "userdata") and _lastInputClickArg1.x ~= nil and _lastInputClickArg1)
                or ((type(_lastInputClickArg2) == "table" or type(_lastInputClickArg2) == "userdata") and _lastInputClickArg2.x ~= nil and _lastInputClickArg2)
                or (inp and inp.mousePosition)
            if mainCam and not IsNull(mainCam) and screenPos and mainCam.ScreenPointToRay then
                local okRay, ray = pcall(mainCam.ScreenPointToRay, mainCam, screenPos)
                if okRay and ray and ray.origin and ray.direction and ray.direction.y ~= 0 then
                    local t = -ray.origin.y / ray.direction.y
                    if t > 0 then
                        return {
                            x = ray.origin.x + ray.direction.x * t,
                            y = 0,
                            z = ray.origin.z + ray.direction.z * t,
                        }
                    end
                end
            end
            return nil
        end

        local function invokeUIOnClickWorld(proxyIdx)
            if not proxyIdx or not _G.UIUtil or not _G.UIUtil.OnClickWorld then return false, nil end
            local fn = _G.UIUtil.OnClickWorld
            local firstParamName = (debug and debug.getlocal) and select(1, debug.getlocal(fn, 1)) or nil
            if firstParamName == "self" or firstParamName == "_" then
                return pcall(fn, _G.UIUtil, proxyIdx)
            end
            return pcall(fn, proxyIdx)
        end

        if type(wim.OnInputClick) == "function" then
            local origOnInputClick = wim._origOnInputClick or wim.OnInputClick
            wim._origOnInputClick = origOnInputClick
            wim.OnInputClick = function(self, a1, a2, a3, ...)
                _lastInputClickArg1 = a1
                _lastInputClickArg2 = a2
                local okIc, resIc = pcall(origOnInputClick, self, a1, a2, a3, ...)
                _lastInputClickArg1 = nil
                _lastInputClickArg2 = nil
                if not okIc then error(resIc) end
                return resIc
            end
        end

        if type(wim.GetHighLodIconCity) == "function" then
            local origGetHighCity = wim._origGetHighLodIconCity or wim.GetHighLodIconCity
            wim._origGetHighLodIconCity = origGetHighCity
            wim.GetHighLodIconCity = function(self, posOrIdx, ...)
                local okOrig, idx = pcall(origGetHighCity, self, posOrIdx, ...)
                if okOrig and idx ~= nil and idx ~= 0 then
                    return idx
                end
                local proxyIdx, proxyObj = resolveProxyMonsterClick(posOrIdx)
                if proxyIdx and (
                    (_G._MasterProxyHQs and _G._MasterProxyHQs[proxyIdx] ~= nil)
                    or (proxyObj and ((proxyObj._class_type and proxyObj._class_type.__cname) == "WorldBuildObject" or proxyObj.pointType == 6))
                ) then
                    _resolvedInClick = proxyIdx
                    return proxyIdx
                end
                if okOrig then return idx end
                return nil
            end
        end

        if type(wim.GetInstancedBuildingClickIndex) == "function" then
            local origGetIdx = wim._origGetInstancedBuildingClickIndex or wim.GetInstancedBuildingClickIndex
            wim._origGetInstancedBuildingClickIndex = origGetIdx
            wim.GetInstancedBuildingClickIndex = function(self, posOrIdx, ...)
                local okOrig, idx = pcall(origGetIdx, self, posOrIdx, ...)
                if okOrig and idx ~= nil and idx ~= 0 then
                    return idx
                end
                local proxyIdx = resolveProxyMonsterClick(posOrIdx)
                if proxyIdx then
                    _resolvedInClick = proxyIdx
                    return proxyIdx
                end
                if okOrig then return idx end
                return nil
            end
        end

        if type(wim.ClickWorld) == "function" then
            local origClickWorld = wim._origClickWorld or wim.ClickWorld
            wim._origClickWorld = origClickWorld
            wim.ClickWorld = function(self, optTileIdx, ...)
                _resolvedInClick = nil
                local okCall, res = pcall(origClickWorld, self, optTileIdx, ...)
                local wasResolvedByGetIdx = (_resolvedInClick ~= nil)
                _resolvedInClick = nil
                if not okCall then
                    if type(optTileIdx) == "number" then
                        local proxyIdx = resolveProxyMonsterClick(optTileIdx)
                        if proxyIdx then
                            local okClick, clickRes = invokeUIOnClickWorld(proxyIdx)
                            if okClick and clickRes ~= nil then
                                return clickRes
                            end
                            return okClick
                        end
                    end
                    error(res)
                end
                if (res == nil or res == false) and not wasResolvedByGetIdx then
                    local clickTarget = optTileIdx
                    if clickTarget == nil then
                        clickTarget = resolveWorldClickPosFromWim(self)
                    end
                    local proxyIdx = resolveProxyMonsterClick(clickTarget)
                    if proxyIdx then
                        local okClick, clickRes = invokeUIOnClickWorld(proxyIdx)
                        if okClick and clickRes ~= nil then
                            return clickRes
                        end
                    end
                end
                return res
            end
        end
    end

    -- Tiered streaming and persistent cache (uses shared _G.ShouldBuildPointNow)
    local ShouldBuildPointNow = _G.ShouldBuildPointNow

    mgr.aoiOptimizeEnabled = true
    mgr.aoiReconcileEnabled = true
    mgr.outOfViewOffX = 100000

    -- Patch upvalues across ALL WorldPointManager inheritance levels (instance, WorldPointManager_SLG, AND superclass _vtbl!)
    local function patchFnUpvalues(fn)
        if type(fn) ~= "function" or not debug or not debug.getupvalue or not debug.setupvalue then return 0 end
        local patched = 0
        for uIdx = 1, 30 do
            local uName, uVal = debug.getupvalue(fn, uIdx)
            if not uName then break end
            if uName == "OtherPointLod" or uName == "SelfPointLod" or uName == "OtherPlayerLod" or uName == "NightSacrificeLod" or uName == "DesertPointLod" then
                debug.setupvalue(fn, uIdx, 20)
                patched = patched + 1
            elseif (uName == "ViewLevelRange" or uName == "ViewLevelRangeLandscape" or uName == "ViewLevelRange_Old") and type(uVal) == "table" then
                for k, v in pairs(uVal) do
                    if type(v) == "table" then
                        v.x = 100000
                        v.y = 100000
                    end
                end
                for lodIdx = 1, 12 do
                    if type(uVal[lodIdx]) ~= "table" then
                        uVal[lodIdx] = { x = 100000, y = 100000 }
                    else
                        uVal[lodIdx].x = 100000
                        uVal[lodIdx].y = 100000
                    end
                end
                patched = patched + 1
            end
        end
        return patched
    end

    local function patchWpmTableUpvalues(tbl)
        if type(tbl) ~= "table" then return 0 end
        local total = 0
        for _, fn in pairs(tbl) do
            if type(fn) == "function" then
                total = total + patchFnUpvalues(fn)
            end
        end
        return total
    end

    local vtblPatchedCount = 0
    vtblPatchedCount = vtblPatchedCount + patchWpmTableUpvalues(mgr)
    -- Direct method lookups (reaches superclass BaseClass _vtbl methods immediately)
    for _, keyName in ipairs({"BuildAsync", "GetViewLevelRange", "GetLodRequestRange", "Update", "UpdateViewRequest", "DoSendViewRequest", "SendViewRequest"}) do
        if type(mgr[keyName]) == "function" then
            vtblPatchedCount = vtblPatchedCount + patchFnUpvalues(mgr[keyName])
        end
    end
    -- Walk metatable & BaseClass _class[super] _vtbl chain so every inherited function is unlocked
    local curTbl = mgr
    local visited = {}
    for _ = 1, 6 do
        if not curTbl or visited[curTbl] then break end
        visited[curTbl] = true
        local mt = getmetatable(curTbl)
        local idx = mt and mt.__index
        if type(idx) == "table" then
            vtblPatchedCount = vtblPatchedCount + patchWpmTableUpvalues(idx)
            curTbl = idx
        elseif type(idx) == "function" and debug and debug.getupvalue then
            local clsMap, sup = nil, nil
            for u = 1, 8 do
                local un, uv = debug.getupvalue(idx, u)
                if not un then break end
                if un == "_class" and type(uv) == "table" then clsMap = uv end
                if un == "super" and type(uv) == "table" then sup = uv end
            end
            while clsMap and sup and not visited[sup] do
                visited[sup] = true
                local vtbl = clsMap[sup]
                if type(vtbl) == "table" then
                    vtblPatchedCount = vtblPatchedCount + patchWpmTableUpvalues(vtbl)
                end
                sup = sup.super
            end
            break
        else
            break
        end
    end
    _G._MasterVtblPatchedCount = vtblPatchedCount

    local _HUGE_RANGE_CELL = { x = 100000, y = 100000 }
    local _HUGE_VIEW_RANGE_TABLE = {}
    for lodIdx = 1, 20 do
        _HUGE_VIEW_RANGE_TABLE[lodIdx] = _HUGE_RANGE_CELL
    end
    setmetatable(_HUGE_VIEW_RANGE_TABLE, {
        __index = function(_, key)
            if type(key) == "number" then
                return _HUGE_RANGE_CELL
            end
            return nil
        end
    })

    local _DEFAULT_REQ_RANGE_CELL = { x = 24, y = 28 }
    local _SAFE_LOD_REQUEST_RANGE = {}
    for lodIdx = 1, 20 do
        _SAFE_LOD_REQUEST_RANGE[lodIdx] = _DEFAULT_REQ_RANGE_CELL
    end
    setmetatable(_SAFE_LOD_REQUEST_RANGE, {
        __index = function(_, key)
            if type(key) == "number" then
                return _DEFAULT_REQ_RANGE_CELL
            end
            return nil
        end
    })

    if not mgr._origGetViewLevelRange and mgr.GetViewLevelRange then mgr._origGetViewLevelRange = mgr.GetViewLevelRange end
    if not mgr._origGetLodRequestRange and mgr.GetLodRequestRange then mgr._origGetLodRequestRange = mgr.GetLodRequestRange end
    mgr.GetViewLevelRange = function(self, ...)
        if _G._MasterToggles and _G._MasterToggles.masterEnabled == false and self._origGetViewLevelRange then
            local okOrig, orig = pcall(self._origGetViewLevelRange, self, ...)
            if okOrig and type(orig) == "table" and type(orig[1]) == "table" then
                return orig
            end
        end
        return _HUGE_VIEW_RANGE_TABLE
    end
    mgr.GetLodRequestRange = function(self, ...)
        if self._origGetLodRequestRange then
            local okOrig, orig = pcall(self._origGetLodRequestRange, self, ...)
            if okOrig and type(orig) == "table" and type(orig[1]) == "table" then
                local rx = tonumber(orig[1].x)
                local ry = tonumber(orig[1].y)
                if rx and ry and rx > 0 and rx <= 500 and ry > 0 and ry <= 500 then
                    for lodIdx = 1, 12 do
                        if type(orig[lodIdx]) ~= "table" then
                            orig[lodIdx] = orig[1]
                        end
                    end
                    return orig
                end
            end
        end
        return _SAFE_LOD_REQUEST_RANGE
    end

    mgr.GetViewBounds = function(self, padX, padY)
        return -100000, 100000, -100000, 100000
    end
    mgr.IsOutOfRange = function(self, ...)
        return false
    end
    local _oorFrame = -1
    local _oorCamX, _oorCamY = 500, 500
    mgr.IsOutOfRange2 = function(self, x, y, minX, maxX, minY, maxY)
        if x and y then
            local f = CS and CS.UnityEngine and CS.UnityEngine.Time and CS.UnityEngine.Time.frameCount or -2
            if f ~= _oorFrame then
                _oorFrame = f
                _oorCamX, _oorCamY = GetActualCameraTilePos(self, SceneManager and SceneManager.World)
            end
            local tw = TileCountX or 1000
            local pIdx = y * tw + x + 1
            local entry = self.allViewPoints and self.allViewPoints[pIdx]
            if entry then
                return not ShouldBuildPointNow(self, pIdx, entry, _oorCamX, _oorCamY, false)
            end
        end
        return false
    end

    -- Zoomed out (lod >= 3): request svLod = 1 (71x101 box, 3.7x area, 100% HQs/Zombies/Resources/Cities/Radar)
    -- Zoomed in (lod <= 2): request svLod = 0 (48x41 box, includes small seasonal decor tiles)
    mgr.GetServerLod = function(self, lod)
        if type(lod) == "number" and lod >= 3 then
            return 1
        end
        return 0
    end

    -- Never skip live server point/desert updates (dropped shields, moved HQs, occupied RSS, dead/respawned NPCs)
    mgr.SkipWorldPointForContinuesAoiVersion = function(self, pointId)
        return false
    end
    mgr.SkipDesertForContinuesAoiVersion = function(self, pointId)
        return false
    end

    -- High-throughput zero-stutter frame budgets using os.clock() wall-clock deltas (DoParse <= 2.5ms, BuildAsync <= 3.5ms)
    local _parseFrame = -1
    local _parseCount = 0
    local _parseStartClock = 0
    local _PARSE_BUDGET_SEC = 0.0025
    mgr.IsBusy = function(self)
        local timeApi = CS and CS.UnityEngine and CS.UnityEngine.Time
        local f = timeApi and timeApi.frameCount or 0
        local nowClk = os.clock()
        if f ~= _parseFrame then
            _parseFrame = f
            _parseCount = 0
            _parseStartClock = nowClk
        end
        _parseCount = _parseCount + 1
        if _parseCount <= 4 then
            return false
        end
        local dt = nowClk - _parseStartClock
        if dt < 0 then
            _parseStartClock = nowClk
            dt = 0
        end
        if dt >= _PARSE_BUDGET_SEC then
            return true
        end
        return _parseCount > 90
    end

    local _buildFrame = -1
    local _buildCount = 0
    local _buildStartClock = 0
    local _BUILD_BUDGET_SEC = 0.0035
    mgr.IsSyncBusy = function(self)
        local timeApi = CS and CS.UnityEngine and CS.UnityEngine.Time
        local f = timeApi and timeApi.frameCount or 0
        local nowClk = os.clock()
        if f ~= _buildFrame then
            _buildFrame = f
            _buildCount = 0
            _buildStartClock = nowClk
        end
        _buildCount = _buildCount + 1
        if _buildCount <= 4 then
            return false
        end
        local dt = nowClk - _buildStartClock
        if dt < 0 then
            _buildStartClock = nowClk
            dt = 0
        end
        if dt >= _BUILD_BUDGET_SEC then
            return true
        end
        return _buildCount > 250
    end

    if type(mgr.HandleViewPointsReply) == "function" then
        local origHandleReply = mgr._origHandleViewPointsReplyV84 or mgr.HandleViewPointsReply
        mgr._origHandleViewPointsReplyV84 = origHandleReply
        mgr.HandleViewPointsReply = function(self, msg, ...)
            if type(msg) == "table" and msg.x ~= nil and msg.y ~= nil then
                local rx = tonumber(msg.x)
                local ry = tonumber(msg.y)
                local rLod = tonumber(msg.viewLvl) or 0
                local activeSid = ResolveCacheServerId(nil, self)
                local msgSid = tonumber(msg.serverId) or activeSid
                if rx and ry and (msgSid == 0 or activeSid == 0 or msgSid == activeSid) then
                    local effSid = (msgSid > 0) and msgSid or activeSid
                    if type(msg.pointsIds) == "table" then
                        local liveSet = {}
                        for _, pid in pairs(msg.pointsIds) do
                            local nPid = tonumber(pid)
                            if nPid and nPid > 0 then
                                liveSet[nPid] = true
                            end
                        end
                        pcall(_reconcileSectorPoints, self, rx, ry, rLod, liveSet, effSid, true)
                    end
                    if type(msg.desertsIds) == "table" then
                        local liveDesertSet = {}
                        for _, did in pairs(msg.desertsIds) do
                            local nDid = tonumber(did)
                            if nDid and nDid > 0 then
                                liveDesertSet[nDid] = true
                            end
                        end
                        pcall(_reconcileSectorDeserts, self, rx, ry, rLod, liveDesertSet, effSid, true)
                    end
                end
            end
            return origHandleReply(self, msg, ...)
        end
    end

    local function _resolveVerifiedAoiCenter(selfMgr, idSet)
        local rx = selfMgr.reqPos and tonumber(selfMgr.reqPos.x) or nil
        local ry = selfMgr.reqPos and tonumber(selfMgr.reqPos.y) or nil
        if not rx or not ry or rx < 0 or ry < 0 or (rx == 0 and ry == 0) then
            return nil, nil
        end
        if type(idSet) ~= "table" or next(idSet) == nil then
            return nil, nil
        end
        -- Verify reqPos actually matches the spatial footprint of idSet so pipelined background sweeps
        -- can never reconcile a sector against a mismatched camera reqPos.
        local minX, maxX, minY, maxY = 99999, -1, 99999, -1
        for k in pairs(idSet) do
            local nk = tonumber(k)
            if nk and nk > 0 then
                local px, py = FastIndexToXY(nk)
                if px < minX then minX = px end
                if px > maxX then maxX = px end
                if py < minY then minY = py end
                if py > maxY then maxY = py end
            end
        end
        if maxX < 0 then return nil, nil end
        if rx < (minX - 40) or rx > (maxX + 40) or ry < (minY - 55) or ry > (maxY + 55) then
            return nil, nil
        end
        return rx, ry
    end

    mgr.ReconcileAoiPoints = function(self, newIdSet, newCount)
        if type(newIdSet) == "table" then
            local cx, cy = _resolveVerifiedAoiCenter(self, newIdSet)
            if cx and cy then
                local svLod = tonumber(self.aoiLodLevel) or (self.GetServerLod and self:GetServerLod(self.lodLv)) or 0
                local sid = ResolveCacheServerId(nil, self)
                self._masterLastReconcileBox = { cx = cx, cy = cy, svLod = svLod, sid = sid }
                pcall(_reconcileSectorPoints, self, cx, cy, svLod, newIdSet, sid, false)
            end
        end
        if not self.aoiPointIdSet then
            self.aoiPointIdSet = {}
        end
        for k in pairs(newIdSet or {}) do
            self.aoiPointIdSet[k] = true
        end
    end
    mgr.ReconcileAoiDeserts = function(self, newIdSet, newCount)
        if type(newIdSet) == "table" then
            local cx, cy = _resolveVerifiedAoiCenter(self, newIdSet)
            if not cx or not cy then
                local box = self._masterLastReconcileBox
                cx = box and box.cx or nil
                cy = box and box.cy or nil
            end
            if cx and cy then
                local svLod = tonumber(self.aoiLodLevel) or (self.GetServerLod and self:GetServerLod(self.lodLv)) or 0
                local sid = ResolveCacheServerId(nil, self)
                pcall(_reconcileSectorDeserts, self, cx, cy, svLod, newIdSet, sid, false)
            end
        end
        if not self.aoiDesertIdSet then
            self.aoiDesertIdSet = {}
        end
        for k in pairs(newIdSet or {}) do
            self.aoiDesertIdSet[k] = true
        end
    end

    local function _clearAllProxyRenderers(targetMgr)
        if _MonsterFallbackBatch and _MonsterFallbackBatch.Clear then
            _MonsterFallbackBatch.Clear()
        end
        _G._MasterNear3DMonsters = {}
        _G._MasterProxyMonsterLabels = {}
        _G._MasterProxyMonsters = {}
        _G._MasterProxyHQs = {}
        _G._MasterNear3DHQs = {}
        _G._MasterResInstancedObjs = {}
        _G._MasterBigMapStabilizedMgr = nil
        _G._MasterZoneRootStabilizedMgr = nil
        _G._MasterLastScaleZoom = -9999
        _G._MasterLastCfgZoom = -9999
        _camTileCacheFrame = -1
        _camTileCacheMgr = nil
        _camTileCacheX, _camTileCacheY = nil, nil
        _camZoomCacheFrame = -1
        _camZoomCacheVal = nil
        if not targetMgr then return end
        if targetMgr.GetIconRenderer then
            local okIr, ir = pcall(targetMgr.GetIconRenderer, targetMgr)
            if okIr and ir and ir.Clear then
                pcall(ir.Clear, ir)
            end
        end
        if targetMgr.GetLabelRenderer then
            local okLr, lr = pcall(targetMgr.GetLabelRenderer, targetMgr)
            if okLr and lr and lr.Clear then
                pcall(lr.Clear, lr)
            end
        end
    end

    if type(mgr.OnChangeServerRemove) == "function" then
        local origOnChangeSrv = mgr._origOnChangeServerRemoveV84 or mgr.OnChangeServerRemove
        mgr._origOnChangeServerRemoveV84 = origOnChangeSrv
        mgr.OnChangeServerRemove = function(self, ...)
            local ret = origOnChangeSrv(self, ...)
            _G._MasterAsyncRestoreToken = (_G._MasterAsyncRestoreToken or 0) + 1
            _G._MasterSpatialGrid = {}
            _G._MasterDirtyBuckets = {}
            _G._MasterViewPointCount = 0
            _G._MasterGridTableRef = nil
            _G._MasterObjCount = 0
            _G._MasterAllObjRef = nil
            _G._MasterProxyMonsters = {}
            _G._MasterProxyHQs = {}
            _G._MasterNear3DHQs = {}
            _G._MasterBigMapStabilizedMgr = nil
        _G._MasterZoneRootStabilizedMgr = nil
            _camTileCacheFrame = -1
            _camTileCacheMgr = nil
            _camZoomCacheFrame = -1
            _G._MasterStreamReset = true
            _G._MasterWorldCacheEpoch = (os.time() * 1000) + math.random(100, 999)
            return ret
        end
    end

    -- Persistent Cache Lifecycle Hooks (Per-server live-session cache; never wipe viewpoints across scene switches)
    local mt = getmetatable(mgr)
    local proto = (mt and type(mt.__index) == "table") and mt.__index or mgr
    if proto and not proto._masterCacheLifecycleHookedV86 then
        proto._masterCacheLifecycleHookedV86 = true
        proto._masterCacheLifecycleHookedV85 = true
        proto._masterCacheLifecycleHookedV84 = true
        proto._masterCacheLifecycleHookedV82 = true
        proto._masterCacheLifecycleHookedV81 = true
        proto._masterCacheLifecycleHookedV8 = true
        proto._masterCacheLifecycleHooked = true

        local origClose = proto._origCloseV8 or proto.Close
        proto._origCloseV8 = origClose
        proto.Close = function(self, ...)
            local sid = ResolveCacheServerId(nil, self)
            local tmClose = TimerManager and TimerManager.GetInstance and TimerManager:GetInstance() or nil
            if tmClose and tmClose.DelayInvoke then
                -- Defer disk flush until after City scene finishes opening so World -> HQ never stalls on JSON encoding
                tmClose:DelayInvoke(function()
                    _G.SaveWorldCacheToDisk(sid, false)
                end, 1.8)
            else
                _G.SaveWorldCacheToDisk(sid, true)
            end
            _clearAllProxyRenderers(self)
            local ret = nil
            if origClose then
                ret = origClose(self, ...)
            end
            _G._MasterAsyncRestoreToken = (_G._MasterAsyncRestoreToken or 0) + 1
            _G._MasterSpatialGrid = {}
            _G._MasterDirtyBuckets = {}
            _G._MasterViewPointCount = 0
            _G._MasterGridTableRef = nil
            _G._MasterObjCount = 0
            _G._MasterAllObjRef = nil
            _G._MasterProxyMonsters = {}
            _G._MasterProxyHQs = {}
            _G._MasterNear3DHQs = {}
            _G._MasterStreamReset = true
            return ret
        end

        local origCreateObject = proto._origCreateObjectV8 or proto.CreateObject
        proto._origCreateObjectV8 = origCreateObject
        if origCreateObject then
            proto.CreateObject = function(self, pointIndex, ...)
                _syncMasterObjCount(self)
                local had = (self.allObj ~= nil and pointIndex ~= nil and self.allObj[pointIndex] ~= nil)
                local ret = origCreateObject(self, pointIndex, ...)
                if not had and self.allObj ~= nil and pointIndex ~= nil and self.allObj[pointIndex] ~= nil then
                    _G._MasterObjCount = (_G._MasterObjCount or 0) + 1
                end
                return ret
            end
        end

        local origDestroyObject = proto._origDestroyObjectV8 or proto.DestroyObject
        proto._origDestroyObjectV8 = origDestroyObject
        if origDestroyObject then
            proto.DestroyObject = function(self, pointIndex, ...)
                _syncMasterObjCount(self)
                local prevObj = (self.allObj ~= nil and pointIndex ~= nil) and self.allObj[pointIndex] or nil
                if prevObj and prevObj._ClearProxyVisual then
                    pcall(prevObj._ClearProxyVisual, prevObj)
                end
                if pointIndex ~= nil and _G._MasterNear3DMonsters then
                    _G._MasterNear3DMonsters[pointIndex] = nil
                end
                if pointIndex ~= nil and _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[pointIndex] = nil
                end
                if pointIndex ~= nil and _G._MasterProxyMonsters then
                    _G._MasterProxyMonsters[pointIndex] = nil
                end
                if pointIndex ~= nil and _G._MasterProxyHQs then
                    _G._MasterProxyHQs[pointIndex] = nil
                end
                if pointIndex ~= nil and _G._MasterNear3DHQs then
                    _G._MasterNear3DHQs[pointIndex] = nil
                end
                local ret = origDestroyObject(self, pointIndex, ...)
                if prevObj ~= nil and (self.allObj == nil or self.allObj[pointIndex] == nil) then
                    _G._MasterObjCount = math.max(0, (_G._MasterObjCount or 1) - 1)
                end
                return ret
            end
        end

        local origStartUp = proto._origStartUpV8 or proto.StartUp
        proto._origStartUpV8 = origStartUp
        proto.StartUp = function(self, ...)
            _camTileCacheFrame = -1
            _camTileCacheMgr = nil
            _camZoomCacheFrame = -1
            _G._MasterBigMapStabilizedMgr = nil
        _G._MasterZoneRootStabilizedMgr = nil
            _G._MasterLastScaleZoom = -9999
            local res = origStartUp and origStartUp(self, ...) or nil
            -- Vanilla StartUp resets aoiReconcileEnabled to false; re-assert live AOI reconciliation immediately.
            self.aoiReconcileEnabled = true
            self.outOfViewOffX = 100000
            SyncSpatialGridIfReplaced(self)
            local sid = ResolveCacheServerId(nil, self)
            if _G._MasterActiveWorldSid and _G._MasterActiveWorldSid > 0 and sid > 0 and sid ~= _G._MasterActiveWorldSid then
                _G._MasterWorldCacheEpoch = (os.time() * 1000) + math.random(100, 999)
                _G._MasterHqByOwnerUid[sid] = {}
                _G._MasterHqByMainIdx[sid] = {}
            end
            if sid and sid > 0 then
                _G._MasterActiveWorldSid = sid
            end
            pcall(_G.RestoreWorldMapCache, sid)
            if _G.RefreshCameraSectorNow then
                pcall(_G.RefreshCameraSectorNow, self, true)
            end
            _G._ForceStreamRescan = true
            return res
        end

        local origAddPointInfo = proto._origAddPointInfoV8 or proto.AddPointInfo
        proto._origAddPointInfoV8 = origAddPointInfo
        if origAddPointInfo then
            proto.AddPointInfo = function(self, arg1, arg2, ...)
                local pKey, pInfo
                if type(arg1) == "table" and arg2 == nil then
                    pInfo = arg1
                    pKey = tonumber(arg1.pointIndex or arg1.id or arg1.mainIndex)
                else
                    pKey = tonumber(arg1) or arg1
                    pInfo = arg2
                end
                local sid = ResolveCacheServerId(nil, self)
                if IsInstancedBattlefieldWorld(sid, self) then
                    if pKey and pInfo then
                        local ptVal, bidVal, ownerUid = _extractPointMeta(pInfo)
                        local numKey = tonumber(pKey)
                        local mainIdx = (type(pInfo) == "table" and tonumber(pInfo.mainIndex or pInfo.id)) or numKey or pKey
                        if type(mainIdx) == "number" and mainIdx <= 0 and numKey then
                            mainIdx = numKey
                        end
                        -- In instanced battlefields (e.g. Canyon Clash), never cache HQs; immediately destroy any prior 3D HQ for a teleporting ownerUid
                        if ptVal == 6 and bidVal == 400000 and ownerUid ~= "" and type(mainIdx) == "number" and mainIdx > 0 and type(self.allObj) == "table" then
                            local staleKeys = nil
                            for okK, okObj in pairs(self.allObj) do
                                local nOkK = tonumber(okK)
                                if nOkK ~= mainIdx and okK ~= mainIdx then
                                    local oPi = type(okObj) == "table" and okObj.pointInfo or nil
                                    if type(oPi) == "table" then
                                        local oPt, oBid, oUid = _extractPointMeta(oPi)
                                        if oPt == 6 and oBid == 400000 and oUid == ownerUid then
                                            staleKeys = staleKeys or {}
                                            staleKeys[#staleKeys + 1] = okK
                                        end
                                    end
                                end
                            end
                            if staleKeys then
                                for _, sk in ipairs(staleKeys) do
                                    if type(self.DestroyObject) == "function" then
                                        pcall(self.DestroyObject, self, sk)
                                    end
                                    if type(self._origRemovePointInfo) == "function" then
                                        pcall(self._origRemovePointInfo, self, sk, true, false)
                                    end
                                    if self.allObj and self.allObj[sk] ~= nil then
                                        self.allObj[sk] = nil
                                    end
                                    UnindexViewPoint(sk, nil)
                                end
                            end
                        end
                    end
                    local ret = origAddPointInfo(self, arg1, arg2, ...)
                    if pKey and self.allViewPoints and self.allViewPoints[pKey] then
                        IndexViewPoint(self, pKey, self.allViewPoints[pKey], true)
                    end
                    return ret
                end
                local nowSec = os.time()
                local sessId = _G._MasterLiveSessionId
                if pKey and pInfo then
                    local ptCache = GetServerCacheTables(sid, self)
                    local hqByUid, hqByMain = _getHqMaps(sid)
                    local ptVal, bidVal, ownerUid = _extractPointMeta(pInfo)
                    local numKey = tonumber(pKey)
                    local mainIdx = (type(pInfo) == "table" and tonumber(pInfo.mainIndex or pInfo.id)) or numKey or pKey
                    if type(mainIdx) == "number" and mainIdx <= 0 and numKey then
                        mainIdx = numKey
                    end
                    local isMainTile = (numKey ~= nil and mainIdx == numKey) or (pKey == mainIdx)

                    if type(pInfo) == "table" then
                        pInfo._liveSeenAt = nowSec
                        pInfo._liveSessionId = sessId
                    end

                    -- (A) Unique HQ per ownerUid + (B) 2x2 HQ footprint clash purge + stale RSS/monster purge under HQ
                    if ptVal == 6 and bidVal == 400000 and type(mainIdx) == "number" and mainIdx > 0 then
                        if ownerUid ~= "" then
                            local oldIdx = hqByUid[ownerUid]
                            if oldIdx ~= nil and oldIdx ~= mainIdx then
                                _purgeWorldPoint(self, oldIdx, sid, "moved")
                            end
                        end
                        if isMainTile then
                            local tw = TileCountX or 1000
                            local th = TileCountY or 1000
                            local px, py = FastIndexToXY(mainIdx)
                            local avp = self.allViewPoints
                            -- If mainIdx itself previously held a different HQ owner, clear its owner mapping and record removal
                            local prevTrackedUid = hqByMain[mainIdx]
                            if prevTrackedUid ~= nil and prevTrackedUid ~= "" and prevTrackedUid ~= ownerUid then
                                if hqByUid[prevTrackedUid] == mainIdx then
                                    hqByUid[prevTrackedUid] = nil
                                end
                                local prevMainPi = (type(avp) == "table" and type(avp[mainIdx]) == "table" and avp[mainIdx].pointInfo) or (ptCache and ptCache[mainIdx])
                                if prevMainPi then
                                    _recordLiveRemoval(sid, mainIdx, prevMainPi, "replaced")
                                end
                            end
                            -- Scan 3x3 neighborhood (px-1..px+1, py-1..py+1) for any overlapping 2x2 HQ or footprint-clashing RSS/monster
                            for dx = -1, 1 do
                                local nx = px + dx
                                if nx >= 0 and nx < tw then
                                    for dy = -1, 1 do
                                        local ny = py + dy
                                        if ny >= 0 and ny < th then
                                            local nIdx = ny * tw + nx + 1
                                            if nIdx ~= mainIdx then
                                                if hqByMain[nIdx] ~= nil then
                                                    _purgeWorldPoint(self, nIdx, sid, "clash_2x2")
                                                else
                                                    local nEntry = (type(avp) == "table") and avp[nIdx] or nil
                                                    local nPi = (type(nEntry) == "table" and nEntry.pointInfo) or (ptCache and ptCache[nIdx]) or nil
                                                    if type(nPi) == "table" then
                                                        local nPt, nBid = _extractPointMeta(nPi)
                                                        if nPt == 6 and nBid == 400000 then
                                                            local otherMain = (type(nEntry) == "table" and tonumber(nEntry.mainIndex)) or tonumber(nPi.mainIndex or nPi.id) or nIdx
                                                            if otherMain and otherMain > 0 and otherMain ~= mainIdx then
                                                                local ox, oy = FastIndexToXY(otherMain)
                                                                if math.abs(ox - px) <= 1 and math.abs(oy - py) <= 1 then
                                                                    _purgeWorldPoint(self, otherMain, sid, "clash_2x2")
                                                                end
                                                            end
                                                        elseif dx >= 0 and dx <= 1 and dy >= 0 and dy <= 1 and (nPt == 4 or nPt == 7) then
                                                            _purgeWorldPoint(self, nIdx, sid, "footprint_occupied")
                                                        end
                                                    end
                                                end
                                            end
                                        end
                                    end
                                end
                            end
                            if ownerUid ~= "" then
                                hqByUid[ownerUid] = mainIdx
                            end
                            hqByMain[mainIdx] = ownerUid
                        end
                    elseif (ptVal == 4 or ptVal == 7) and numKey ~= nil and numKey > 0 then
                        -- A live monster or resource spawned on a tile where a stale HQ used to sit -> purge that stale HQ
                        if hqByMain[numKey] ~= nil then
                            _purgeWorldPoint(self, numKey, sid, "tile_replaced")
                        else
                            local prevE = self.allViewPoints and self.allViewPoints[numKey]
                            local prevP = (type(prevE) == "table" and prevE.pointInfo) or (ptCache and ptCache[numKey]) or nil
                            if type(prevP) == "table" then
                                local prevPt, prevBid = _extractPointMeta(prevP)
                                if prevPt == 6 and prevBid == 400000 then
                                    local prevMain = (type(prevE) == "table" and tonumber(prevE.mainIndex)) or tonumber(prevP.mainIndex or prevP.id) or numKey
                                    if prevMain and prevMain > 0 then
                                        _purgeWorldPoint(self, prevMain, sid, "tile_replaced")
                                    end
                                end
                            end
                        end
                    end

                    local changed = (ptCache[pKey] ~= pInfo)
                    ptCache[pKey] = pInfo
                    if numKey then
                        _indexCachePoint(sid, numKey)
                    end
                    if changed then
                        MarkWorldCacheDirty(sid, 1)
                    end
                    if ptVal == 6 or ptVal == 7 or ptVal == 11 or ptVal == 15 or ptVal == 16 or ptVal == 29 or ptVal == 32 then
                        if changed or (ptVal == 6 and bidVal == 400000 and isMainTile) then
                            local seq = (_G._MasterLivePointSeq or 0) + 1
                            _G._MasterLivePointSeq = seq
                            local ring = _G._MasterLivePointRing
                            if type(ring) ~= "table" then
                                ring = {}
                                _G._MasterLivePointRing = ring
                            end
                            local slot = ((seq - 1) % 600) + 1
                            ring[slot] = { seq = seq, k = pKey, sid = sid }
                        end
                    end
                    if self.allViewPoints and not self.allViewPoints[pKey] then
                        self.allViewPoints[pKey] = {
                            pointIndex = pKey,
                            mainIndex = mainIdx,
                            pointInfo = pInfo,
                            _liveSeenAt = nowSec,
                            _liveSessionId = sessId,
                        }
                    elseif self.allViewPoints and type(self.allViewPoints[pKey]) == "table" then
                        self.allViewPoints[pKey]._monsterCat = nil
                        self.allViewPoints[pKey]._parsedExtra = nil
                        self.allViewPoints[pKey]._liveSeenAt = nowSec
                        self.allViewPoints[pKey]._liveSessionId = sessId
                    end
                end
                local ret = origAddPointInfo(self, arg1, arg2, ...)
                if pKey and self.allViewPoints and self.allViewPoints[pKey] then
                    self.allViewPoints[pKey]._monsterCat = nil
                    self.allViewPoints[pKey]._parsedExtra = nil
                    self.allViewPoints[pKey]._liveSeenAt = nowSec
                    self.allViewPoints[pKey]._liveSessionId = sessId
                    IndexViewPoint(self, pKey, self.allViewPoints[pKey], true)
                end
                return ret
            end
        end

        local origAddDesertInfo = proto._origAddDesertInfoV8 or proto.AddDesertInfo
        proto._origAddDesertInfoV8 = origAddDesertInfo
        if origAddDesertInfo then
            proto.AddDesertInfo = function(self, arg1, arg2, ...)
                local dKey, dInfo
                if type(arg1) == "table" and arg2 == nil then
                    dInfo = arg1
                    dKey = tonumber(arg1.id or arg1.pointIndex or arg1.mainIndex)
                else
                    dKey = arg1
                    dInfo = arg2
                end
                local sid = ResolveCacheServerId(nil, self)
                if IsInstancedBattlefieldWorld(sid, self) then
                    local ret = origAddDesertInfo(self, arg1, arg2, ...)
                    if dKey and self.allViewPoints and self.allViewPoints[dKey] then
                        IndexViewPoint(self, dKey, self.allViewPoints[dKey], true)
                    end
                    return ret
                end
                if dKey and dInfo then
                    local _, desertCache = GetServerCacheTables(sid, self)
                    if desertCache[dKey] ~= dInfo then
                        desertCache[dKey] = dInfo
                        MarkWorldCacheDirty(sid, 1)
                    end
                    if self.allViewPoints and not self.allViewPoints[dKey] then
                        self.allViewPoints[dKey] = { pointIndex = dKey, desertInfo = dInfo }
                    end
                end
                local ret = origAddDesertInfo(self, arg1, arg2, ...)
                if dKey and self.allViewPoints and self.allViewPoints[dKey] then
                    IndexViewPoint(self, dKey, self.allViewPoints[dKey], true)
                end
                return ret
            end
        end
    end

    -- Full Map Preloader: Disable out-of-view zone and object purging so the entire map stays loaded
    if not mgr._origAddToDeleteList and mgr.AddToDeleteList then mgr._origAddToDeleteList = mgr.AddToDeleteList end
    if not mgr._origDeleteOutOfView and mgr.DeleteOutOfView then mgr._origDeleteOutOfView = mgr.DeleteOutOfView end
    if not mgr._origCalcOutOfViewZones and mgr.CalcOutOfViewZones then mgr._origCalcOutOfViewZones = mgr.CalcOutOfViewZones end
    if not mgr._origForceDeletePoint and mgr.ForceDeletePoint then mgr._origForceDeletePoint = mgr.ForceDeletePoint end
    if not mgr._origRemovePointInfo and mgr.RemovePointInfo then mgr._origRemovePointInfo = mgr.RemovePointInfo end

    -- Keep all offscreen objects loaded across normal world maps, but pass through natively on instanced battlefields (e.g. Canyon Clash)
    local origAddToDeleteList = mgr._origAddToDeleteList
    local origDeleteOutOfView = mgr._origDeleteOutOfView
    local origCalcOutOfViewZones = mgr._origCalcOutOfViewZones
    mgr.AddToDeleteList = function(self, index)
        if IsInstancedBattlefieldWorld(nil, self) and type(origAddToDeleteList) == "function" then
            return origAddToDeleteList(self, index)
        end
    end
    mgr.DeleteOutOfView = function(self)
        if IsInstancedBattlefieldWorld(nil, self) and type(origDeleteOutOfView) == "function" then
            return origDeleteOutOfView(self)
        end
    end
    mgr.CalcOutOfViewZones = function(self)
        if IsInstancedBattlefieldWorld(nil, self) and type(origCalcOutOfViewZones) == "function" then
            return origCalcOutOfViewZones(self)
        end
    end

    -- Only allow real server removals on normal maps; pass all removals through natively on instanced battlefields
    local origRemovePointInfo = mgr._origRemovePointInfo
    if origRemovePointInfo then
        mgr.RemovePointInfo = function(self, pointIndex, forceRemove, isOutOfView)
            if IsInstancedBattlefieldWorld(nil, self) then
                local numKey = tonumber(pointIndex)
                local key = numKey or pointIndex
                local prevEntry = self.allViewPoints and (self.allViewPoints[key] or self.allViewPoints[pointIndex])
                local ret = origRemovePointInfo(self, pointIndex, forceRemove, isOutOfView)
                UnindexViewPoint(key, prevEntry)
                return ret
            end
            if (forceRemove == true or forceRemove == nil) and isOutOfView ~= true then
                local sid = ResolveCacheServerId(nil, self)
                local numKey = tonumber(pointIndex)
                local key = numKey or pointIndex
                local prevEntry = self.allViewPoints and (self.allViewPoints[key] or self.allViewPoints[pointIndex])
                local ptCache, desertCache = GetServerCacheTables(sid, self)
                local prevPi = (type(prevEntry) == "table" and prevEntry.pointInfo) or (ptCache and (ptCache[key] or ptCache[pointIndex])) or nil
                local prevObj = self.allObj and pointIndex ~= nil and (self.allObj[key] or self.allObj[pointIndex]) or nil
                if prevObj and prevObj._ClearProxyVisual then
                    pcall(prevObj._ClearProxyVisual, prevObj)
                end
                if key ~= nil and _G._MasterNear3DMonsters then
                    _G._MasterNear3DMonsters[key] = nil
                end
                if key ~= nil and _G._MasterProxyMonsterLabels then
                    _G._MasterProxyMonsterLabels[key] = nil
                end
                if key ~= nil and _G._MasterProxyMonsters then
                    _G._MasterProxyMonsters[key] = nil
                end
                local cntBefore = _G._MasterObjCount or 0
                local ret = origRemovePointInfo(self, pointIndex, true, false)
                if prevObj ~= nil and (self.allObj == nil or self.allObj[key] == nil) and (_G._MasterObjCount or 0) == cntBefore then
                    _G._MasterObjCount = math.max(0, cntBefore - 1)
                end
                UnindexViewPoint(key, prevEntry)
                if pointIndex ~= nil then
                    if ptCache then ptCache[pointIndex] = nil end
                    if desertCache then desertCache[pointIndex] = nil end
                    if numKey ~= nil then
                        if ptCache then ptCache[numKey] = nil end
                        if desertCache then desertCache[numKey] = nil end
                        _unindexCachePoint(sid, numKey)
                    end
                    local pt, bid, uid = _extractPointMeta(prevPi)
                    local hqByUid, hqByMain = _getHqMaps(sid)
                    if pt == 6 and bid == 400000 and uid ~= "" and hqByUid[uid] == key then
                        hqByUid[uid] = nil
                    end
                    if hqByMain[key] ~= nil then
                        local tUid = hqByMain[key]
                        if hqByUid[tUid] == key then hqByUid[tUid] = nil end
                        hqByMain[key] = nil
                    end
                    _recordLiveRemoval(sid, key, prevPi, "server_remove")
                end
                MarkWorldCacheDirty(sid, 1)
                return ret
            end
        end
    end

    if type(mgr.OnLodChanged) == "function" then
        local origOnLodChanged = mgr._origOnLodChangedV8 or mgr.OnLodChanged
        mgr._origOnLodChangedV8 = origOnLodChanged
        mgr.OnLodChanged = function(self, lod, ...)
            local r = origOnLodChanged(self, lod, ...)
            _camTileCacheFrame = -1
            _camZoomCacheFrame = -1
            _G._MasterLodDirty = true
            _G._MasterReconcilePass = nil
            local curWsNow = SceneManager and SceneManager.World
            local camZoomNow, hasRealCamNow = GetCameraZoom(curWsNow, self)
            local cfgScaled = false
            if hasRealCamNow then
                cfgScaled = RefreshDynamicIconConfigs(camZoomNow, false)
            end
            if type(lod) == "number" and lod >= 5 then
                pcall(stabilizeStrategicMapLayers, false)
            end
            local startClk = os.clock()
            local budgetHit = false
            if hasRealCamNow and (cfgScaled or math.abs(camZoomNow - (_G._MasterLastScaleZoom or -9999)) >= 120) then
                local allScaled = true
                local scOps = 0
                if _G._MasterProxyHQs then
                    for pIdx, hqObj in pairs(_G._MasterProxyHQs) do
                        if hqObj and hqObj._isProxyMode and hqObj._EnsureProxyVisual then
                            local info = self.GetPointInfo and self:GetPointInfo(pIdx)
                            pcall(hqObj._EnsureProxyVisual, hqObj, info, true)
                        end
                        scOps = scOps + 1
                        if (scOps % 24 == 0) and (os.clock() - startClk) >= 0.0020 then
                            allScaled = false
                            budgetHit = true
                            break
                        end
                    end
                end
                if allScaled and _G._MasterProxyMonsters then
                    for pIdx, mObj in pairs(_G._MasterProxyMonsters) do
                        if mObj and mObj._isProxyMode and mObj._EnsureProxyVisual then
                            local info = self.GetPointInfo and self:GetPointInfo(pIdx)
                            pcall(mObj._EnsureProxyVisual, mObj, info, true)
                        end
                        scOps = scOps + 1
                        if (scOps % 24 == 0) and (os.clock() - startClk) >= 0.0020 then
                            allScaled = false
                            budgetHit = true
                            break
                        end
                    end
                end
                if allScaled and _G._MasterResInstancedObjs then
                    for pIdx, rObj in pairs(_G._MasterResInstancedObjs) do
                        if rObj and rObj.iconHandle ~= nil and rObj.RefreshInstancedFarIcon then
                            local info = self.GetPointInfo and self:GetPointInfo(pIdx)
                            if info then pcall(rObj.RefreshInstancedFarIcon, rObj, info, true) end
                        end
                        scOps = scOps + 1
                        if (scOps % 24 == 0) and (os.clock() - startClk) >= 0.0020 then
                            allScaled = false
                            budgetHit = true
                            break
                        end
                    end
                end
                local fb = _G._MasterMonsterFallbackBatch
                local dynCfgs = _G._MasterDynamicIconConfigs
                if fb and fb.count > 0 and dynCfgs and dynCfgs.MONSTER and dynCfgs.MONSTER.scale then
                    local newSc = dynCfgs.MONSTER.scale
                    for _, ent in pairs(fb.entries) do
                        ent.scale = newSc
                    end
                    fb.dirty = true
                end
                if allScaled then
                    _G._MasterLastScaleZoom = camZoomNow
                end
            end
            if type(lod) == "number" and lod >= 3 and _G._MasterNear3DMonsters then
                local countDemoted = 0
                for pIdx, mObj in pairs(_G._MasterNear3DMonsters) do
                    if mObj and mObj._ApplyMonsterLodState then
                        local info = self.GetPointInfo and self:GetPointInfo(pIdx)
                        pcall(mObj._ApplyMonsterLodState, mObj, info)
                    else
                        _G._MasterNear3DMonsters[pIdx] = nil
                    end
                    countDemoted = countDemoted + 1
                    if (countDemoted % 8 == 0) and (os.clock() - startClk) >= 0.0020 then
                        budgetHit = true
                        break
                    end
                end
            end
            if (not budgetHit) and type(lod) == "number" and lod >= 3 and _G._MasterNear3DHQs then
                local countHqDemoted = 0
                for pIdx, hqObj in pairs(_G._MasterNear3DHQs) do
                    if hqObj and hqObj.LodChange then
                        pcall(hqObj.LodChange, hqObj, lod)
                    else
                        _G._MasterNear3DHQs[pIdx] = nil
                    end
                    countHqDemoted = countHqDemoted + 1
                    if (countHqDemoted % 8 == 0) and (os.clock() - startClk) >= 0.0020 then
                        budgetHit = true
                        break
                    end
                end
            end
            if (not budgetHit) and type(lod) == "number" and lod >= 5 and _G._MasterProxyMonsterLabels then
                local lr = self.GetLabelRenderer and self:GetLabelRenderer()
                local countLbl = 0
                for pIdx, mObj in pairs(_G._MasterProxyMonsterLabels) do
                    if mObj and mObj._proxyLabelHandle ~= nil then
                        if lr and lr.RemoveLabel then
                            pcall(lr.RemoveLabel, lr, mObj._proxyLabelHandle)
                        end
                        mObj._proxyLabelHandle = nil
                        mObj._proxyLabelLv = nil
                    end
                    _G._MasterProxyMonsterLabels[pIdx] = nil
                    countLbl = countLbl + 1
                    if (countLbl % 16 == 0) and (os.clock() - startClk) >= 0.0020 then
                        break
                    end
                end
            elseif (not budgetHit) and type(lod) == "number" and lod <= 4 and _G._MasterProxyMonsters and next(_G._MasterProxyMonsters) ~= nil then
                local toggles = _G._MasterToggles
                local needCam = (lod <= 2) or (toggles ~= nil and toggles.masterEnabled == false)
                local camX, camY = 500, 500
                if needCam then
                    camX, camY = GetActualCameraTilePos(self, SceneManager and SceneManager.World)
                end
                local allObj = self.allObj
                local countRestored = 0
                for pIdx, mObj in pairs(_G._MasterProxyMonsters) do
                    if mObj and mObj._isProxyMode and mObj._proxyLabelHandle == nil and mObj._EnsureProxyVisual then
                        if allObj and allObj[pIdx] ~= mObj then
                            _G._MasterProxyMonsters[pIdx] = nil
                        else
                            local allowed = true
                            if needCam then
                                local px = mObj._cachedTileX
                                local py = mObj._cachedTileY
                                if not px or not py then
                                    px, py = FastIndexToXY(pIdx)
                                    mObj._cachedTileX = px
                                    mObj._cachedTileY = py
                                end
                                local dist = math.max(math.abs(px - camX), math.abs(py - camY))
                                if lod <= 2 and (dist <= MONSTER_NEAR_3D_RADIUS or mObj.isInBattle == true) then
                                    allowed = false
                                elseif toggles and toggles.masterEnabled == false and dist > 48 then
                                    allowed = false
                                end
                            end
                            local vp = allowed and self.allViewPoints and self.allViewPoints[pIdx] or nil
                            local info = allowed and ((vp and vp.pointInfo) or (self.GetPointInfo and self:GetPointInfo(pIdx))) or nil
                            if allowed and toggles then
                                local cat = GetMonsterCategory({ pointInfo = info, _parsedExtra = mObj.monsterInfo })
                                if (cat == "BOOMER" or cat == "BOSS") and toggles.showBoomers == false then
                                    allowed = false
                                elseif cat == "ZOMBIE" and toggles.showZombies == false then
                                    allowed = false
                                end
                            end
                            if allowed then
                                pcall(mObj._EnsureProxyVisual, mObj, info)
                            end
                        end
                    end
                    countRestored = countRestored + 1
                    if (countRestored % 16 == 0) and (os.clock() - startClk) >= 0.0020 then
                        break
                    end
                end
            end
            return r
        end
    end

    -- Sanitize mgr.lodLv to integer
    if type(mgr.lodLv) ~= "number" then
        mgr.lodLv = 4
    end

    -- Polyfill SceneManager.World fallbacks so City/World transitions never throw nil method errors
    local curWs = SceneManager and SceneManager.World
    if curWs then
        if not curWs.GetLodLevel then
            curWs.GetLodLevel = function(self)
                return (type(mgr.lodLv) == "number" and mgr.lodLv) or 4
            end
        end
        if not curWs.GetStaticMgr then
            local dummy = { AddOccupyPoints2Queued = function() end }
            curWs.GetStaticMgr = function(self) return dummy end
        end
    end

    -- Safe guard WorldHeroDispatchTaskObject against destroyed GameObject when preloading in City view
    local ok_whd, whd = pcall(require, "SlgEngine.DataCenter.WorldPointManager.WorldHeroDispatchTaskObject")
    if ok_whd and whd and not whd._masterNullGuarded then
        whd._masterNullGuarded = true
        local origUpdateReward = whd.UpdateShowRewardUI
        if type(origUpdateReward) == "function" then
            whd.UpdateShowRewardUI = function(self, ...)
                if not self or not self.gameObject or IsNull(self.gameObject) then return end
                return origUpdateReward(self, ...)
            end
        end
    end

    -- Safe guard mgr.AddOccupyPoints2Queued against uninitialized World static manager
    if mgr and mgr.AddOccupyPoints2Queued and not mgr._masterAddOccupyGuarded then
        mgr._masterAddOccupyGuarded = true
        local origAddOccupy = mgr.AddOccupyPoints2Queued
        mgr.AddOccupyPoints2Queued = function(self, tilePos, radius, points, iscity)
            local wScene = SceneManager and SceneManager.World
            if wScene and wScene.GetStaticMgr then
                local ok, smObj = pcall(wScene.GetStaticMgr, wScene)
                if ok and smObj and smObj.AddOccupyPoints2Queued then
                    return pcall(smObj.AddOccupyPoints2Queued, smObj, tilePos, radius, points, iscity)
                end
            end
        end
    end

    -- Safe guard DataCenter.BuildManager.RemoveOneWorldBuildInView (and AddOneWorldBuildInView) against nil id during World -> City DestroyAll
    local bmSafe = DataCenter and DataCenter.BuildManager
    if bmSafe and not bmSafe._masterSafeRemoveOutViewV84 then
        bmSafe._masterSafeRemoveOutViewV84 = true
        if type(bmSafe.RemoveOneWorldBuildInView) == "function" then
            local origRemOut = bmSafe._origRemoveOneWorldBuildInViewV84 or bmSafe.RemoveOneWorldBuildInView
            bmSafe._origRemoveOneWorldBuildInViewV84 = origRemOut
            bmSafe.RemoveOneWorldBuildInView = function(selfBm, id, ...)
                if id == nil or not selfBm or type(selfBm.inViewWorldBuild) ~= "table" then return end
                return origRemOut(selfBm, id, ...)
            end
        end
        if type(bmSafe.AddOneWorldBuildInView) == "function" then
            local origAddIn = bmSafe._origAddOneWorldBuildInViewV84 or bmSafe.AddOneWorldBuildInView
            bmSafe._origAddOneWorldBuildInViewV84 = origAddIn
            bmSafe.AddOneWorldBuildInView = function(selfBm, id, ...)
                if id == nil or not selfBm or type(selfBm.inViewWorldBuild) ~= "table" then return end
                return origAddIn(selfBm, id, ...)
            end
        end
    end

    -- Ensure on_LodChanged is registered on ChangeCameraLod without wiping existing game listeners
    if EventManager and EventId and EventId.ChangeCameraLod and mgr.on_LodChanged then
        local em = EventManager:GetInstance()
        if em then
            pcall(em.AddListener, em, EventId.ChangeCameraLod, mgr.on_LodChanged, mgr)
        end
    end

    -- Restore cached viewpoints once per world session (avoid redundant 50k scans on world entry while keeping small/direct tables indexed)
    if mgr.allViewPoints and mgr._masterRestoredAllViewRef == mgr.allViewPoints and _G._MasterGridTableRef == mgr.allViewPoints and (_G._MasterViewPointCount or 0) > 2500 then
        SyncSpatialGridIfReplaced(mgr)
    else
        pcall(_G.RestoreWorldMapCache)
        if mgr.allViewPoints and ((_G._MasterViewPointCount or 0) <= 2500 or _G._MasterGridTableRef ~= mgr.allViewPoints) then
            RebuildSpatialGrid(mgr)
        else
            SyncSpatialGridIfReplaced(mgr)
        end
    end

    -- Stream immediate camera viewport first (capped at 180 objects on frame 1 so HQ -> World is instant; camera streamer fills outer rings)
    local initCamX, initCamY = GetActualCameraTilePos(mgr, ws)
    if mgr.isInit == true and mgr.allViewPoints and mgr.AddToBuildList then
        if type(mgr.toBuildList) == "table" and #mgr.toBuildList > 2000 then
            mgr.toBuildList = {}
            mgr.toBuildListHead = 1
            mgr.toBuildSet = {}
        end
        local grid = _G._MasterSpatialGrid
        local camBx = math.floor(initCamX / BUCKET_SIZE)
        local camBy = math.floor(initCamY / BUCKET_SIZE)
        local minBx = math.max(0, math.floor((initCamX - 125) / BUCKET_SIZE))
        local maxBx = math.min(32, math.floor((initCamX + 125) / BUCKET_SIZE))
        local minBy = math.max(0, math.floor((initCamY - 125) / BUCKET_SIZE))
        local maxBy = math.min(32, math.floor((initCamY + 125) / BUCKET_SIZE))
        local ordered = {}
        for bx = minBx, maxBx do
            for by = minBy, maxBy do
                local bKey = by * 4096 + bx
                if grid and grid[bKey] then
                    local dx = bx - camBx
                    local dy = by - camBy
                    ordered[#ordered + 1] = { key = bKey, d2 = dx * dx + dy * dy }
                end
            end
        end
        table.sort(ordered, function(a, b) return a.d2 < b.d2 end)
        local queuedInit = 0
        for i = 1, #ordered do
            local bucket = grid[ordered[i].key]
            if bucket then
                for k, v in pairs(bucket) do
                    if type(v) == "table" and (v.mainIndex == nil or v.mainIndex == k) and (v.pointInfo ~= nil or v.desertInfo ~= nil) then
                        if not (mgr.allObj and mgr.allObj[k]) and not (mgr.toBuildSet and mgr.toBuildSet[k]) then
                            if ShouldBuildPointNow(mgr, k, v, initCamX, initCamY, false) then
                                mgr:AddToBuildList(k)
                                queuedInit = queuedInit + 1
                                if queuedInit >= 180 then break end
                            end
                        end
                    end
                end
            end
            if queuedInit >= 180 then break end
        end
    end

    if not (mgr and mgr.isInit == true) then
        mgr._masterAppliedForThisWorldSession = false
        return "HOOKS_READY_WAITING_FOR_WORLD_VIEW"
    end

    _syncMasterObjCount(mgr)

    -- Camera streamer: remove any legacy per-frame AfterUpdate hook that caused frame lag or moved transforms
    if ws and ws.Camera then
        local afterTbl = ws.Camera.AfterUpdate or ws.Camera.AfterUpdateAction
        if type(afterTbl) == "table" then
            afterTbl["Proximity3DGate"] = nil
        end
    end

    local function _applyToggleEntry(curMgr, k, obj, camX, camY)
        if not obj then return end
        local vp = curMgr.allViewPoints and curMgr.allViewPoints[k]
        local cname = (obj._class_type and obj._class_type.__cname) or ""
        if obj._ApplyMonsterLodState then
            local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(obj.pointIndex))
            pcall(obj._ApplyMonsterLodState, obj, info)
        elseif obj._ApplyInstancedLodState then
            local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(obj.pointIndex))
            if info then pcall(obj._ApplyInstancedLodState, obj, info, false) end
        elseif obj._EnsureProxyVisual and (obj._isProxyMode or cname == "WorldBuildObject") then
            local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(obj.pointIndex))
            local shouldShow = true
            if vp ~= nil then
                shouldShow = _G.ShouldBuildPointNow(curMgr, k, vp, camX, camY, false)
            end
            if obj._isProxyMode then
                if shouldShow then
                    pcall(obj._EnsureProxyVisual, obj, info, false)
                elseif obj._ClearProxyVisual then
                    pcall(obj._ClearProxyVisual, obj)
                end
            elseif obj.gameObject and not IsNull(obj.gameObject) and obj.gameObject.activeSelf ~= shouldShow then
                obj.gameObject:SetActive(shouldShow)
            end
        elseif obj.gameObject and not IsNull(obj.gameObject) then
            local shouldShow = true
            if vp ~= nil then
                shouldShow = _G.ShouldBuildPointNow(curMgr, k, vp, camX, camY, false)
            end
            if obj.gameObject.activeSelf ~= shouldShow then
                obj.gameObject:SetActive(shouldShow)
            end
        end
    end

    _G.ApplyToggleChangeImmediate = function()
        local tok = (_G._MasterToggleSweepToken or 0) + 1
        _G._MasterToggleSweepToken = tok
        local curMgr = DataCenter and DataCenter.WorldPointManager
        local curWs = SceneManager and SceneManager.World
        if curMgr and curMgr.isInit == true and curMgr.allObj then
            local camX, camY = GetActualCameraTilePos(curMgr, curWs)
            local objTbl = curMgr.allObj
            local keys = {}
            for k in pairs(objTbl) do
                keys[#keys + 1] = k
            end
            local totalKeys = #keys
            local idx = 1
            local function _toggleSlice()
                if _G._MasterToggleSweepToken ~= tok then return end
                if DataCenter and DataCenter.WorldPointManager ~= curMgr or curMgr.isInit ~= true then return end
                local startClk = os.clock()
                local processed = 0
                while idx <= totalKeys do
                    local curK = keys[idx]
                    idx = idx + 1
                    local curObj = objTbl[curK]
                    if curObj ~= nil then
                        _applyToggleEntry(curMgr, curK, curObj, camX, camY)
                    end
                    processed = processed + 1
                    if idx <= totalKeys and (processed % 64 == 0) and (os.clock() - startClk) >= 0.006 then
                        local tm = TimerManager and TimerManager:GetInstance()
                        if tm and tm.DelayInvoke then
                            tm:DelayInvoke(_toggleSlice, 0.01)
                            return
                        end
                    end
                end
            end
            pcall(_toggleSlice)
        end
        _G._ForceStreamRescan = true
        pcall(_G.RefreshMasterOverlayUI)
    end

    -- Time-sliced dead-GO sweep and existing object refresh (0.0025s os.clock() budget/tick)
    if mgr.allObj then
        local sweepTok = (_G._MasterRefreshSweepToken or 0) + 1
        _G._MasterRefreshSweepToken = sweepTok
        local objTbl = mgr.allObj
        local nowSec = os.time()
        local nextK, nextV = next(objTbl, nil)
        local function _refreshSlice()
            if _G._MasterRefreshSweepToken ~= sweepTok then return end
            local startClk = os.clock()
            local processed = 0
            while nextK ~= nil do
                local curK, curObj = nextK, nextV
                local okN, nk, nv = pcall(next, objTbl, curK)
                if okN then
                    nextK, nextV = nk, nv
                else
                    nextK, nextV = nil, nil
                end
                local cname = curObj and ((curObj._class_type and curObj._class_type.__cname) or "") or ""
                local isInstancedObj = curObj and (curObj._ApplyInstancedLodState ~= nil or string.find(cname, "Instanced", 1, true) ~= nil)
                local hasAsyncPending = curObj and (curObj.instance ~= nil)
                if not curObj or (not curObj._isProxyMode and not isInstancedObj and not hasAsyncPending and (not curObj.gameObject or IsNull(curObj.gameObject))) then
                    objTbl[curK] = nil
                    if _G._MasterNear3DMonsters then _G._MasterNear3DMonsters[curK] = nil end
                    if _G._MasterProxyMonsterLabels then _G._MasterProxyMonsterLabels[curK] = nil end
                    if _G._MasterProxyMonsters then _G._MasterProxyMonsters[curK] = nil end
                    if _G._MasterProxyHQs then _G._MasterProxyHQs[curK] = nil end
                    if _G._MasterNear3DHQs then _G._MasterNear3DHQs[curK] = nil end
                    _G._MasterObjCount = math.max(0, (_G._MasterObjCount or 1) - 1)
                else
                    if not curObj._masterExpanded and curObj.adjuster and not IsNull(curObj.adjuster) then
                        if expandAdjuster(curObj.adjuster, false) then
                            curObj._masterExpanded = true
                        end
                    end
                    local info = mgr.GetPointInfo and mgr:GetPointInfo(curObj.pointIndex)
                    if cname == "WorldBuildObject" and info then
                        if curObj._isProxyMode and curObj._EnsureProxyVisual then
                            pcall(curObj._EnsureProxyVisual, curObj, info, false)
                        else
                            if curObj.pointIndex and _G._MasterNear3DHQs then
                                _G._MasterNear3DHQs[curObj.pointIndex] = curObj
                            end
                            local curLodNow = (mgr and mgr.lodLv) or 1
                            if curLodNow >= 3 and curObj.LodChange then
                                pcall(curObj.LodChange, curObj, curLodNow)
                            else
                                if curObj.SetBuildIconColor then pcall(curObj.SetBuildIconColor, curObj, info) end
                                local bi = info.buildInfo
                                if bi and bi.protectEndTime and (bi.protectEndTime > nowSec) and curObj.SetProtectRenderVisible then
                                    pcall(curObj.SetProtectRenderVisible, curObj, true)
                                end
                            end
                        end
                    elseif cname == "WorldMonsterObject" then
                        if curObj._ApplyMonsterLodState then
                            pcall(curObj._ApplyMonsterLodState, curObj, info)
                        elseif curObj.RefreshLodType then
                            pcall(curObj.RefreshLodType, curObj)
                        end
                    elseif cname == "WorldResObjectInstanced" and info then
                        curObj._ApplyInstancedLodState = applySmartInstancedLodState
                        pcall(curObj._ApplyInstancedLodState, curObj, info, false)
                    end
                end
                processed = processed + 1
                if nextK ~= nil and (processed % 16 == 0) and (os.clock() - startClk) >= 0.0025 then
                    local tm = TimerManager and TimerManager:GetInstance()
                    if tm and tm.DelayInvoke then
                        tm:DelayInvoke(_refreshSlice, 0.02)
                        return
                    end
                end
            end
        end
        pcall(_refreshSlice)
    end

    -- One-time v8.4 ghost sanitizer on live hot-upgrade + immediate camera sector refresh
    local activeSid = ResolveCacheServerId(nil, mgr)
    if activeSid > 0 then
        _G._MasterActiveWorldSid = activeSid
        if not _G._MasterV84SanitizedByServer[activeSid] then
            _G._MasterV84SanitizedByServer[activeSid] = true
            pcall(_G.PurgeStaleWorldGhosts, activeSid)
        end
    end
    if _G.RefreshCameraSectorNow then
        pcall(_G.RefreshCameraSectorNow, mgr, true)
    end

    -- Ensure background preloader is continuously sweeping and parsing world data
    if _G.StartBackgroundWorldPreloader then
        pcall(_G.StartBackgroundWorldPreloader, false)
    end

    mgr._masterAppliedForThisWorldSession = true
    _G._MasterAppliedForThisWorldSession = true
    _G._MasterReady = true
    _G._MasterPatchVersion = "v8.5"
    _G._ForceStreamRescan = true
    pcall(_G.RefreshMasterOverlayUI)

    local totalPts = _G._MasterViewPointCount or 0
    local totalObjs = tonumber(_G._MasterObjCount or 0) or 0

    return string.format(
        "SUCCESS_MASTER_V8_0_FULL_MAP_LOAD (server=%d, vtblPatched=%d, cachedPoints=%d, activeObj=%d)",
        GetActiveWorldServerId(mgr),
        tonumber(_G._MasterVtblPatchedCount or 0) or 0,
        totalPts,
        totalObjs
    )
end


function _G.RefreshCameraSectorNow(mgr, force)
    mgr = mgr or (DataCenter and DataCenter.WorldPointManager)
    if not mgr or mgr.isInit ~= true then return false end
    local sid = GetActiveWorldServerId(mgr)
    if not sid or sid <= 0 then return false end
    local ws = SceneManager and SceneManager.World
    local camX, camY = GetActualCameraTilePos(mgr, ws)
    if not camX or not camY then return false end
    local nowClk = os.clock()
    local lastClk = _G._MasterLastLiveCamReqClk or -999
    local lastX = _G._MasterLastLiveCamReqX or -9999
    local lastY = _G._MasterLastLiveCamReqY or -9999
    if (not force) and (nowClk - lastClk) < 0.40 and math.abs(camX - lastX) < 18 and math.abs(camY - lastY) < 18 then
        return false
    end
    local tw = TileCountX or 1000
    local th = TileCountY or 1000
    local cx = math.max(0, math.min(tw - 1, math.floor(camX)))
    local cy = math.max(0, math.min(th - 1, math.floor(camY)))
    local svLod = (mgr.GetServerLod and mgr:GetServerLod(mgr.lodLv or 1)) or 0
    _G._MasterLastLiveCamReqClk = nowClk
    _G._MasterLastLiveCamReqX = cx
    _G._MasterLastLiveCamReqY = cy
    if type(mgr.DoSendViewRequest) == "function" then
        mgr.waitingForReply = false
        pcall(mgr.DoSendViewRequest, mgr, cx, cy, svLod, sid)
        return true
    end
    if SFSNetwork and SFSNetwork.SendMessage and MsgDefines and MsgDefines.GetViewLevelWorldInfo then
        SFSNetwork.SendMessage(MsgDefines.GetViewLevelWorldInfo, cx, cy, 0, svLod, sid, 0, nil, 0)
        return true
    end
    return false
end

function _G.ResetAndResyncLiveWorldMap(serverId)
    local mgr = DataCenter and DataCenter.WorldPointManager
    local sid = ResolveCacheServerId(serverId, mgr)
    local ptCache, desertCache = GetServerCacheTables(sid, mgr)
    if mgr and type(mgr.allObj) == "table" then
        local keys = {}
        for k in pairs(mgr.allObj) do keys[#keys + 1] = k end
        for i = 1, #keys do
            local k = keys[i]
            if type(mgr.DestroyObject) == "function" then
                pcall(mgr.DestroyObject, mgr, k)
            end
            mgr.allObj[k] = nil
        end
    end
    if mgr and type(mgr.allViewPoints) == "table" then
        for k in pairs(mgr.allViewPoints) do
            mgr.allViewPoints[k] = nil
        end
    end
    if type(ptCache) == "table" then
        for k in pairs(ptCache) do ptCache[k] = nil end
    end
    if type(desertCache) == "table" then
        for k in pairs(desertCache) do desertCache[k] = nil end
    end
    _G._MasterHqByOwnerUid[sid] = {}
    _G._MasterHqByMainIdx[sid] = {}
    _G._MasterCacheGridByServer[sid] = {}
    _G._MasterSpatialGrid = {}
    _G._MasterDirtyBuckets = {}
    _G._MasterViewPointCount = 0
    _G._MasterObjCount = 0
    _G._MasterProxyHQs = {}
    _G._MasterNear3DHQs = {}
    _G._MasterResInstancedObjs = {}
    _G._MasterBigMapStabilizedMgr = nil
    _G._MasterZoneRootStabilizedMgr = nil
    _G._MasterLastScaleZoom = -9999
    _G._MasterLastCfgZoom = -9999
    _camTileCacheFrame = -1
    _camTileCacheMgr = nil
    _camTileCacheX, _camTileCacheY = nil, nil
    _camZoomCacheFrame = -1
    _camZoomCacheVal = nil
    _G._MasterLiveSessionId = tostring(os.time()) .. "_" .. tostring(math.random(100000, 999999))
    _G._MasterWorldCacheEpoch = (os.time() * 1000) + math.random(100, 999)
    _G._MasterPendingAoiBoxes = {}
    _G._WorldCacheDirtyCount[sid] = 0
    _G._WorldCacheLastSaveTs[sid] = 0
    _G._MasterStreamReset = true
    _G._ForceStreamRescan = true
    if mgr then
        mgr.aoiPointIdSet = {}
        mgr.aoiDesertIdSet = {}
        if mgr.isInit == true then
            pcall(_G.RefreshCameraSectorNow, mgr, true)
        end
    end
    if _G.StartBackgroundWorldPreloader then
        pcall(_G.StartBackgroundWorldPreloader, true)
    end
    return _G._MasterWorldCacheEpoch
end


function _G.StartBackgroundWorldPreloader(forceRestart)
    local mgr = DataCenter and DataCenter.WorldPointManager
    if not mgr or not TimerManager or not LuaEntry or not LuaEntry.Player then return false end
    local serverId = GetActiveWorldServerId(mgr)
    if not serverId or serverId <= 0 then return false end
    if IsInstancedBattlefieldWorld(serverId, mgr) then
        mgr._bgSweepToken = (mgr._bgSweepToken or 0) + 1
        mgr._bgSweepActive = false
        mgr._bgSweepServerId = serverId
        if _G._FullMapLoadState then
            _G._FullMapLoadState.active = false
            _G._FullMapLoadState.serverId = serverId
        end
        pcall(_G.RefreshMasterOverlayUI)
        return false
    end

    if not forceRestart then
        local cwm = DataCenter and DataCenter.CrossWonderManager
        local inCrossWar = false
        if cwm and type(cwm.IsInFightTime) == "function" then
            local okF, rF = pcall(cwm.IsInFightTime, cwm)
            inCrossWar = (okF and rF == true)
        end
        local homeSid = LuaEntry and LuaEntry.Player and tonumber(LuaEntry.Player.serverId) or 0
        if inCrossWar and homeSid > 0 and serverId ~= homeSid then
            mgr._bgSweepToken = (mgr._bgSweepToken or 0) + 1
            mgr._bgSweepActive = false
            mgr._bgSweepServerId = serverId
            if _G._FullMapLoadState then
                _G._FullMapLoadState.active = false
                _G._FullMapLoadState.serverId = serverId
            end
            pcall(_G.RefreshMasterOverlayUI)
            return false
        end
    end

    if mgr._bgSweepActive and not forceRestart and mgr._bgSweepServerId == serverId then
        return true
    end
    mgr._bgSweepActive = true
    mgr._bgSweepServerId = serverId

    local tmManager = TimerManager:GetInstance()
    local tileW = TileCountX or 1000
    local tileH = TileCountY or 1000
    local startX, startY = 500, 500

    local curWsInit = SceneManager and SceneManager.World
    if curWsInit and curWsInit.Camera and mgr.isInit == true then
        startX, startY = GetActualCameraTilePos(mgr, curWsInit)
    else
        local p = LuaEntry.Player
        local bm = DataCenter.BuildManager
        local myHqIndex = (p and p.cityPointIndex) or (bm and bm.CityPointIndex) or 500500
        if SceneUtils and SceneUtils.IndexToTileXY then
            local hx, hy = SceneUtils.IndexToTileXY(myHqIndex)
            if hx and hy and hx > 0 and hy > 0 then startX, startY = hx, hy end
        end
    end

    -- Zero-gap overlapping svLod=1 grid (server returns 71x101 full-detail HQs/Zombies/Resources/Cities/Radar)
    -- Step 64x90 guarantees 7..11 tiles overlap on every border and full 0..999 edge-to-edge coverage (192 sectors)
    local xs = {}
    for gx = 32, tileW - 32, 64 do
        xs[#xs + 1] = gx
    end
    if #xs == 0 then
        xs[#xs + 1] = math.max(0, math.floor(tileW / 2))
    elseif xs[#xs] < (tileW - 36) then
        xs[#xs + 1] = tileW - 32
    end
    local ys = {}
    for gy = 48, tileH - 48, 90 do
        ys[#ys + 1] = gy
    end
    if #ys == 0 then
        ys[#ys + 1] = math.max(0, math.floor(tileH / 2))
    elseif ys[#ys] < (tileH - 51) then
        ys[#ys + 1] = tileH - 48
    end

    local allSectors = {}
    for ix = 1, #xs do
        local gx = xs[ix]
        for iy = 1, #ys do
            local gy = ys[iy]
            local dx = gx - startX
            local dy = gy - startY
            allSectors[#allSectors + 1] = { x = gx, y = gy, d2 = dx * dx + dy * dy }
        end
    end
    table.sort(allSectors, function(a, b) return a.d2 < b.d2 end)

    local sweepToken = (mgr._bgSweepToken or 0) + 1
    mgr._bgSweepToken = sweepToken
    local sIdx = 1
    local dirtyTicks = 0
    local fastStepDelay = forceRestart and 0.10 or 0.16
    local batchSize = forceRestart and 2 or 1
    local isSilentRefresh = (not forceRestart) and ((_G._MasterViewPointCount or 0) >= 20000)
    local lastSortX, lastSortY = startX, startY

    local function sendSectorSvLod1(gx, gy, targetSid)
        local cx = math.max(0, math.min(tileW - 1, math.floor(gx)))
        local cy = math.max(0, math.min(tileH - 1, math.floor(gy)))
        if mgr.isInit == true then
            mgr.waitingForReply = false
            mgr:DoSendViewRequest(cx, cy, 1, targetSid)
            return
        end
        -- In City view (CurrSceneID == 1), SceneUtils.ClampTilePosXY clamps to 80x80 city bounds.
        -- Send the exact GetViewLevelWorldInfo packet directly with 0..999 world coordinates so City preloading works seamlessly.
        if SFSNetwork and SFSNetwork.SendMessage and MsgDefines and MsgDefines.GetViewLevelWorldInfo then
            local realSid = targetSid
            local worldId = 0
            local p = LuaEntry and LuaEntry.Player
            if p then
                if p.IsInSelfServer then
                    local okSelf, inSelf = pcall(p.IsInSelfServer, p)
                    if okSelf and inSelf == false and p.GetCrossServerId then
                        local okCross, cSid = pcall(p.GetCrossServerId, p)
                        if okCross and tonumber(cSid) and tonumber(cSid) > 0 then
                            realSid = tonumber(cSid)
                        end
                    end
                end
                if p.GetCurWorldId then
                    local okWid, wid = pcall(p.GetCurWorldId, p)
                    if okWid and tonumber(wid) then
                        worldId = tonumber(wid)
                    end
                end
            end
            SFSNetwork.SendMessage(MsgDefines.GetViewLevelWorldInfo, cx, cy, 0, 1, realSid, worldId, nil, 0)
        end
    end

    local function reprioritizeRemaining(camX, camY)
        if sIdx >= #allSectors then return end
        local tail = {}
        local n = 0
        for i = sIdx, #allSectors do
            local sec = allSectors[i]
            local dx = sec.x - camX
            local dy = sec.y - camY
            sec.d2 = dx * dx + dy * dy
            n = n + 1
            tail[n] = sec
        end
        table.sort(tail, function(a, b) return a.d2 < b.d2 end)
        for i = 1, n do
            allSectors[sIdx + i - 1] = tail[i]
        end
        lastSortX, lastSortY = camX, camY
    end

    _G._FullMapLoadState = {
        active = true,
        silentRefresh = isSilentRefresh,
        done = 0,
        total = #allSectors,
        serverId = serverId,
        lastCompletedAt = (_G._FullMapLoadState and _G._FullMapLoadState.lastCompletedAt) or 0,
    }
    pcall(_G.RefreshMasterOverlayUI)

    local function sStep()
        if mgr._bgSweepToken ~= sweepToken then return end
        if _G._MasterToggles and _G._MasterToggles.masterEnabled == false then
            _G._FullMapLoadState.active = false
            tmManager:DelayInvoke(sStep, 1.0)
            return
        end

        local liveSid = GetActiveWorldServerId(mgr)
        if IsInstancedBattlefieldWorld(liveSid, mgr) then
            mgr._bgSweepActive = false
            _G._FullMapLoadState.active = false
            pcall(_G.RefreshMasterOverlayUI)
            return
        end
        if liveSid > 0 and liveSid ~= serverId then
            -- User switched to another state (e.g. Saturday Cross-State Capital War):
            -- Do NOT auto-blast 192 full-map sectors during live cross-state fight time unless user explicitly pressed [F6].
            _G._MasterActiveWorldSid = liveSid
            _G._MasterWorldCacheEpoch = (os.time() * 1000) + math.random(100, 999)
            _G._MasterHqByOwnerUid[liveSid] = {}
            _G._MasterHqByMainIdx[liveSid] = {}
            mgr._bgSweepActive = false
            local cwm = DataCenter and DataCenter.CrossWonderManager
            local inCrossWar = false
            if cwm and type(cwm.IsInFightTime) == "function" then
                local okF, rF = pcall(cwm.IsInFightTime, cwm)
                inCrossWar = (okF and rF == true)
            end
            local homeSid = LuaEntry and LuaEntry.Player and tonumber(LuaEntry.Player.serverId) or 0
            if inCrossWar and homeSid > 0 and liveSid ~= homeSid then
                _G._FullMapLoadState.active = false
                _G._FullMapLoadState.serverId = liveSid
                pcall(_G.RefreshMasterOverlayUI)
                return
            end
            _G.StartBackgroundWorldPreloader(true)
            return
        end

        -- Auto-pause 192-sector background world sweep during active combat / big battles so zero packets compete with war
        if (tonumber(_G._MasterCombatTier) or 0) >= 1 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
            tmManager:DelayInvoke(sStep, 2.0)
            return
        end

        local curWs = SceneManager and SceneManager.World
        local realCamX, realCamY = nil, nil
        if curWs and curWs.Camera and mgr.isInit == true then
            realCamX, realCamY = GetActualCameraTilePos(mgr, curWs)
            if realCamX and realCamY and (math.abs(realCamX - lastSortX) >= 80 or math.abs(realCamY - lastSortY) >= 80) then
                reprioritizeRemaining(realCamX, realCamY)
            end
        end

        if sIdx <= #allSectors then
            local prevReqX = mgr.reqPos and mgr.reqPos.x or nil
            local prevReqY = mgr.reqPos and mgr.reqPos.y or nil
            local sent = 0
            while sent < batchSize and sIdx <= #allSectors do
                local sec = allSectors[sIdx]
                sIdx = sIdx + 1
                sent = sent + 1
                sendSectorSvLod1(sec.x, sec.y, serverId)
            end

            if realCamX and realCamY and mgr.reqPos and mgr.reqPos.Set then
                mgr.reqPos:Set(realCamX, realCamY)
            elseif prevReqX and prevReqY and mgr.reqPos and mgr.reqPos.Set then
                mgr.reqPos:Set(prevReqX, prevReqY)
            end

            _G._FullMapLoadState.active = true
            _G._FullMapLoadState.silentRefresh = isSilentRefresh
            _G._FullMapLoadState.done = sIdx - 1
            _G._FullMapLoadState.total = #allSectors
            _G._FullMapLoadState.serverId = serverId

            dirtyTicks = dirtyTicks + sent
            if (dirtyTicks % 4) < sent then
                pcall(_G.RefreshMasterOverlayUI)
            end
            if dirtyTicks >= 40 then
                dirtyTicks = 0
                if mgr.isInit ~= true then
                    _G.SaveWorldCacheToDisk(serverId, false)
                end
            end
            tmManager:DelayInvoke(sStep, fastStepDelay)
        else
            -- Completed full 1000x1000 zero-gap map sweep. Defer 40MB disk flush until idle/City, rest 5 min, then silently refresh
            local deferTok = (_G._MasterDeferredSaveToken or 0) + 1
            _G._MasterDeferredSaveToken = deferTok
            local deferTries = 0
            local function _deferredIdleSave()
                if _G._MasterDeferredSaveToken ~= deferTok then return end
                deferTries = deferTries + 1
                local curMgr = DataCenter and DataCenter.WorldPointManager
                local inWorld = (curMgr and curMgr.isInit == true)
                local camQuiet = (os.clock() - (_G._LastCameraMoveClock or 0)) >= 1.5
                local streamIdle = (_G._MasterStreamActive ~= true)
                if (not inWorld) or (streamIdle and camQuiet) or deferTries >= 4 then
                    pcall(_G.PurgeStaleWorldGhosts, serverId)
                    _G.SaveWorldCacheToDisk(serverId, true)
                    return
                end
                tmManager:DelayInvoke(_deferredIdleSave, 1.0)
            end
            tmManager:DelayInvoke(_deferredIdleSave, 0.5)
            _G._FullMapLoadState.active = false
            _G._FullMapLoadState.silentRefresh = true
            _G._FullMapLoadState.done = #allSectors
            _G._FullMapLoadState.lastCompletedAt = os.time()
            _G._ForceStreamRescan = true
            pcall(_G.RefreshMasterOverlayUI)
            sIdx = 1
            isSilentRefresh = true
            if realCamX and realCamY then
                reprioritizeRemaining(realCamX, realCamY)
            end
            fastStepDelay = 0.16
            batchSize = 1
            tmManager:DelayInvoke(sStep, 300.0)
        end
    end
    sStep()

    -- Adaptive parser pump so incoming packets decode immediately even while in City view
    local pumpToken = (mgr._bgPumpToken or 0) + 1
    mgr._bgPumpToken = pumpToken
    local function sPump()
        if mgr._bgPumpToken ~= pumpToken then return end
        local hasPending = false
        pcall(function()
            if mgr.ParseServerDataAsync then
                mgr:ParseServerDataAsync()
            end
            local mq = mgr.messageQueue
            local pm = mgr.pointMessageArray
            if (type(mq) == "table" and #mq > 0) or (type(pm) == "table" and #pm > 0) then
                hasPending = true
            end
        end)
        tmManager:DelayInvoke(sPump, hasPending and 0.04 or 0.15)
    end
    sPump()
    return true
end

function _G.TriggerFullMapLoad(forceRestart)
    if _G._MasterToggles then
        _G._MasterToggles.masterEnabled = true
    end
    local mgr = DataCenter and DataCenter.WorldPointManager
    local status = "NO_WORLD_POINT_MANAGER"
    if _G.ApplyLastZWorldMaster then
        local ok, res = pcall(_G.ApplyLastZWorldMaster)
        status = tostring(ok) .. ": " .. tostring(res)
        _G._LastMasterStatus = status
    end
    if mgr then
        local sid = GetActiveWorldServerId(mgr)
        pcall(_G.RestoreWorldMapCache, sid)
        SyncSpatialGridIfReplaced(mgr)
        _G.StartBackgroundWorldPreloader(forceRestart ~= false)
        _G._ForceStreamRescan = true
        -- Immediately queue an initial viewport-first burst of unbuilt points in concentric spatial buckets
        if mgr.isInit == true and mgr.allViewPoints and mgr.AddToBuildList then
            local camX, camY = GetActualCameraTilePos(mgr, SceneManager and SceneManager.World)
            local camBx = math.floor(camX / BUCKET_SIZE)
            local camBy = math.floor(camY / BUCKET_SIZE)
            local burst = 0
            local grid = _G._MasterSpatialGrid
            local minBx = math.max(0, math.floor((camX - 530) / BUCKET_SIZE))
            local maxBx = math.min(20, math.floor((camX + 530) / BUCKET_SIZE))
            local minBy = math.max(0, math.floor((camY - 530) / BUCKET_SIZE))
            local maxBy = math.min(20, math.floor((camY + 530) / BUCKET_SIZE))
            local ordered = {}
            for bx = minBx, maxBx do
                for by = minBy, maxBy do
                    local bKey = by * 4096 + bx
                    if grid and grid[bKey] then
                        local dx = bx - camBx
                        local dy = by - camBy
                        ordered[#ordered + 1] = { key = bKey, d2 = dx * dx + dy * dy }
                    end
                end
            end
            table.sort(ordered, function(a, b) return a.d2 < b.d2 end)
            for i = 1, #ordered do
                local bucket = grid[ordered[i].key]
                if bucket then
                    for k, v in pairs(bucket) do
                        if type(v) == "table" and (v.mainIndex == nil or v.mainIndex == k) and (v.pointInfo ~= nil or v.desertInfo ~= nil) then
                            if not (mgr.allObj and mgr.allObj[k]) and not (mgr.toBuildSet and mgr.toBuildSet[k]) then
                                if _G.ShouldBuildPointNow(mgr, k, v, camX, camY, false) then
                                    mgr:AddToBuildList(k)
                                    burst = burst + 1
                                    if burst >= 800 then break end
                                end
                            end
                        end
                    end
                end
                if burst >= 800 then break end
            end
        end
    end
    pcall(_G.RefreshMasterOverlayUI)
    local ptCnt = _G._MasterViewPointCount or 0
    local objCnt = tonumber(_G._MasterObjCount or 0) or 0
    return string.format(
        "FULL_MAP_LOAD_TRIGGERED (server=%d, inWorld=%s, points=%d, built=%d, vtblPatched=%d)",
        GetActiveWorldServerId(mgr),
        tostring(mgr and mgr.isInit == true),
        ptCnt,
        objCnt,
        tonumber(_G._MasterVtblPatchedCount or 0) or 0
    )
end

-- Scene transitions, hotkey poller and heartbeat (boot readiness verified at top of MASTER_LUA_CODE)

local sm = SceneManager
if sm and not sm._masterAutoWorldHooked then
    sm._masterAutoWorldHooked = true
    local oldChangeToWorld = sm.ChangeToWorld
    sm.ChangeToWorld = function(self, ...)
        local res = oldChangeToWorld(self, ...)
        if TimerManager then
            local function _applyWhenWorldReady()
                local curMgr = DataCenter and DataCenter.WorldPointManager
                if curMgr and curMgr.isInit == true and not curMgr._masterAppliedForThisWorldSession then
                    if _G.ApplyLastZWorldMaster then pcall(_G.ApplyLastZWorldMaster) end
                end
            end
            TimerManager:GetInstance():DelayInvoke(_applyWhenWorldReady, 0.08)
            TimerManager:GetInstance():DelayInvoke(_applyWhenWorldReady, 0.45)
        end
        return res
    end
end

if TimerManager then
    local tmManager = TimerManager:GetInstance()

    -- Throttled 20Hz (0.05s) Hotkey Poller for F1..F6 and Home
    local hkToken = (_G._masterHotkeyToken or 0) + 1
    _G._masterHotkeyToken = hkToken
    _G._keyPrevState = _G._keyPrevState or {}

    local kc = CS.UnityEngine.KeyCode
    local inp = CS.UnityEngine.Input
    local KEY_BINDINGS = {
        { code = kc.F1,     field = "masterEnabled", isWorldToggle = true },
        { code = kc.F2,     field = "showZombies",   isWorldToggle = true },
        { code = kc.F3,     field = "showResources", isWorldToggle = true },
        { code = kc.F4,     field = "showBoomers",   isWorldToggle = true },
        { code = kc.F5,     field = "showHQs",       isWorldToggle = true },
        { code = kc.F6,     field = "__fullMapLoad", isFullLoad = true },
        { code = kc.F7,     field = "warSmooth",     isWarSmooth = true },
        { code = kc.Home,   field = "showOverlay",   isWorldToggle = false },
        { code = kc.Insert, field = "__gtaMenuIns",  isGtaMenu = true },
        { code = kc.F8,     field = "__gtaMenuF8",   isGtaMenu = true },
    }

    local function _pollHotkeysWork()
        if not inp or not _G._MasterToggles then return end
        local prev = _G._keyPrevState
        if (inp.anyKey ~= nil or inp.anyKeyDown ~= nil) and (not inp.anyKey) and (not inp.anyKeyDown) then
            local hasLatched = false
            for i = 1, #KEY_BINDINGS do
                if prev[KEY_BINDINGS[i].field] then
                    hasLatched = true
                    break
                end
            end
            if not hasLatched then return end
        end
        local isTypingInMenu = (_G._GTAMenuState and _G._GTAMenuState.isTyping == true)
        for i = 1, #KEY_BINDINGS do
            local b = KEY_BINDINGS[i]
            local isDown = inp.GetKey(b.code) or (inp.GetKeyDown and inp.GetKeyDown(b.code))
            if isDown and not prev[b.field] then
                prev[b.field] = true
                if b.isGtaMenu then
                    if _G.ToggleGTAMenu then pcall(_G.ToggleGTAMenu) end
                elseif isTypingInMenu then
                    -- Suppress function hotkeys while typing in State/Search input boxes
                elseif b.isFullLoad then
                    if _G.TriggerFullMapLoad then
                        pcall(_G.TriggerFullMapLoad, true)
                    end
                else
                    if b.isWarSmooth then
                        local cur = tostring(_G._MasterToggles.warSmooth or "auto")
                        _G._MasterToggles.warSmooth = (cur == "auto" or cur == "true") and "max" or (cur == "max" and "off" or "auto")
                        if _G._MasterTickBattleOptimizer then pcall(_G._MasterTickBattleOptimizer, true) end
                        pcall(_G.RefreshMasterOverlayUI)
                    elseif b.isWorldToggle and _G.ApplyToggleChangeImmediate then
                        _G._MasterToggles[b.field] = not _G._MasterToggles[b.field]
                        _G.ApplyToggleChangeImmediate()
                    else
                        _G._MasterToggles[b.field] = not _G._MasterToggles[b.field]
                        pcall(_G.RefreshMasterOverlayUI)
                    end
                    if _G._GTAMenuState and _G._GTAMenuState.open and _G.RefreshGTAMenuUI then
                        pcall(_G.RefreshGTAMenuUI)
                    end
                end
            elseif not isDown and prev[b.field] then
                prev[b.field] = false
            end
        end
    end

    local function pollHotkeys()
        if _G._masterHotkeyToken ~= hkToken then return end
        pcall(_pollHotkeysWork)
        if _G._GTAMenuTickInput then pcall(_G._GTAMenuTickInput) end
        tmManager:DelayInvoke(pollHotkeys, 0.05)
    end
    tmManager:DelayInvoke(pollHotkeys, 0.05)

    local hbToken = (_G._masterHeartbeatToken or 0) + 1
    _G._masterHeartbeatToken = hbToken
    local _hbApp = CS.UnityEngine.Application
    local _hbQs = CS.UnityEngine.QualitySettings
    local _hbTp = CS.UnityEngine.ThreadPriority
    local _hbLastScene = nil

    local function _hbWork()
        pcall(_G._MasterReconcileRightEventButtons)
        pcall(_G._MasterTickBattleOptimizer, false)
        pcall(_G.RefreshMasterOverlayUI)
        local curScene = SceneManager and SceneManager.CurrSceneID
        if curScene ~= _hbLastScene then
            _hbLastScene = curScene
            _G._MasterPerfDirty = true
            pcall(_G._MasterTickBattleOptimizer, true)
            pcall(_G._MasterReconcileRightEventButtons)
        end
        if _hbApp and _hbTp and _hbApp.backgroundLoadingPriority ~= _hbTp.High then
            _hbApp.backgroundLoadingPriority = _hbTp.High
        end

        -- Auto-detect World View session and flush dirty map cache when camera/stream is idle (never mid-battle!)
        local curMgr = DataCenter and DataCenter.WorldPointManager
        local isNowInWorld = (curMgr and curMgr.isInit == true)
        if isNowInWorld then
            if not curMgr._masterAppliedForThisWorldSession or curMgr:GetServerLod(6) > 1 then
                if _G.ApplyLastZWorldMaster then
                    local ok, res = pcall(_G.ApplyLastZWorldMaster)
                    _G._LastMasterStatus = tostring(ok) .. ": " .. tostring(res)
                end
            end
        elseif curMgr then
            curMgr._masterAppliedForThisWorldSession = false
        end
        local hbSid = ResolveCacheServerId(nil, curMgr)
        local inCombatNow = ((tonumber(_G._MasterCombatTier) or 0) >= 1)
        if (not inCombatNow) and hbSid > 0 and (_G._WorldCacheDirtyCount[hbSid] or 0) > 0 then
            local sweepBusy = (_G._FullMapLoadState and _G._FullMapLoadState.active == true)
            local camIdle = (not isNowInWorld) or ((os.clock() - (_G._LastCameraMoveClock or 0)) >= 3.5 and _G._MasterStreamActive ~= true)
            if (not sweepBusy) and camIdle and (os.time() - (_G._WorldCacheLastSaveTs[hbSid] or 0)) >= 35 then
                _G.SaveWorldCacheToDisk(hbSid, false)
            end
        end
    end

    local function _hbHeliWork()
        local nowSec = os.time()
        if (nowSec - (_G._MasterLastHelpAllTs or 0)) < 30 then
            return
        end
        local ahm = DataCenter and DataCenter.AllianceHelpDataManager
        if ahm and ahm.GetHelpNum and ahm:GetHelpNum() > 0 then
            _G._MasterLastHelpAllTs = nowSec
            ahm:OnHelpAll()
        end
    end

    -- Smooth incremental GC pacemaker (small gentle steps on healthy frames; prevents 460MB stop-the-world freezes)
    local gcToken = (_G._masterGcToken or 0) + 1
    _G._masterGcToken = gcToken
    local _gcTime = CS.UnityEngine.Time
    local function smoothGcTick()
        if _G._masterGcToken ~= gcToken then return end
        local dt = (_gcTime and _gcTime.deltaTime) or 0.016
        if dt < 0.022 then
            local stepKb = ((tonumber(_G._MasterCombatTier) or 0) >= 1) and 110 or 75
            pcall(collectgarbage, "step", stepKb)
        end
        tmManager:DelayInvoke(smoothGcTick, 0.35)
    end
    tmManager:DelayInvoke(smoothGcTick, 0.5)

    local function hb()
        if _G._masterHeartbeatToken ~= hbToken then return end
        pcall(_hbWork)
        pcall(_hbHeliWork)
        tmManager:DelayInvoke(hb, 1.5)
    end
    tmManager:DelayInvoke(hb, 0.05)

    -- Dynamic Spatial Viewport Streamer: 50x50 Spatial Bucketing with viewport-first concentric priority
    local streamToken = (_G._masterStreamToken or 0) + 1
    _G._masterStreamToken = streamToken
    local lastStreamCamX, lastStreamCamY = -9999, -9999
    local streamHasMoreWork = true
    local STREAM_MAX_RADIUS = 1000
    local _pendingBucketKeys = {}
    local _pendingBucketIdx = 1
    local _pendingBucketSeen = {}

    local function _enqueueStreamBucket(bKey)
        if not _pendingBucketSeen[bKey] and _G._MasterSpatialGrid and _G._MasterSpatialGrid[bKey] then
            _pendingBucketSeen[bKey] = true
            _pendingBucketKeys[#_pendingBucketKeys + 1] = bKey
        end
    end

    local function _sortPendingNearest(camBx, camBy)
        local n = #_pendingBucketKeys - _pendingBucketIdx + 1
        if n <= 1 then return end
        local items = {}
        for i = _pendingBucketIdx, #_pendingBucketKeys do
            local bk = _pendingBucketKeys[i]
            local bx = bk % 4096
            local by = math.floor(bk / 4096)
            local dx = bx - camBx
            local dy = by - camBy
            items[#items + 1] = { key = bk, d2 = dx * dx + dy * dy }
        end
        table.sort(items, function(a, b) return a.d2 < b.d2 end)
        for i = 1, #items do
            _pendingBucketKeys[_pendingBucketIdx + i - 1] = items[i].key
        end
    end

    local lastLodReconcile = -1
    local lastLodCamX, lastLodCamY = -9999, -9999
    local lastResLodReconcile = -1

    local function _reconcileMonsterAndResourceLods(curMgr, camX, camY, curLod, streamStart, camZoom, scaleDirty)
        local resNeedNow = (curLod ~= lastResLodReconcile)
            or (math.abs(camX - (_G._MasterLastResLodCamX or -9999)) >= 6)
            or (math.abs(camY - (_G._MasterLastResLodCamY or -9999)) >= 6)
        local pass = _G._MasterReconcilePass
        if not pass
            or pass.mgr ~= curMgr
            or pass.lod ~= curLod
            or math.abs(camX - pass.camX) >= 4
            or math.abs(camY - pass.camY) >= 4
            or (resNeedNow and not pass.resNeedUpdate)
            or (scaleDirty and not pass.scaleDirty)
        then
            local tok = (_G._MasterReconcileToken or 0) + 1
            _G._MasterReconcileToken = tok
            local evictKeys = {}
            local nearMap = _G._MasterNear3DMonsters
            if nearMap then
                for pIdx in pairs(nearMap) do
                    evictKeys[#evictKeys + 1] = pIdx
                end
            end
            local evictHqKeys = {}
            local nearHqMap = _G._MasterNear3DHQs
            if nearHqMap then
                for pIdx in pairs(nearHqMap) do
                    evictHqKeys[#evictHqKeys + 1] = pIdx
                end
            end
            local labelKeys = {}
            if curLod >= 5 and _G._MasterProxyMonsterLabels and next(_G._MasterProxyMonsterLabels) ~= nil then
                for pIdx in pairs(_G._MasterProxyMonsterLabels) do
                    labelKeys[#labelKeys + 1] = pIdx
                end
            end
            local restoreKeys = {}
            if curLod <= 4 and _G._MasterProxyMonsters and next(_G._MasterProxyMonsters) ~= nil then
                for pIdx, mObj in pairs(_G._MasterProxyMonsters) do
                    if mObj and mObj._isProxyMode and mObj._proxyLabelHandle == nil then
                        restoreKeys[#restoreKeys + 1] = pIdx
                    end
                end
            end
            local rescaleMonKeys, rescaleHqKeys, rescaleResKeys = {}, {}, {}
            if scaleDirty then
                if _G._MasterProxyMonsters then
                    for pIdx in pairs(_G._MasterProxyMonsters) do
                        rescaleMonKeys[#rescaleMonKeys + 1] = pIdx
                    end
                end
                if _G._MasterProxyHQs then
                    for pIdx in pairs(_G._MasterProxyHQs) do
                        rescaleHqKeys[#rescaleHqKeys + 1] = pIdx
                    end
                end
                if _G._MasterResInstancedObjs then
                    for pIdx in pairs(_G._MasterResInstancedObjs) do
                        rescaleResKeys[#rescaleResKeys + 1] = pIdx
                    end
                end
            end
            local buckets = {}
            local grid = _G._MasterSpatialGrid
            if grid and curMgr.allObj and curLod <= 2 then
                local scanRadius = 110
                local camBx = math.floor(camX / BUCKET_SIZE)
                local camBy = math.floor(camY / BUCKET_SIZE)
                local minBx = math.max(0, math.floor((camX - scanRadius) / BUCKET_SIZE))
                local maxBx = math.min(20, math.floor((camX + scanRadius) / BUCKET_SIZE))
                local minBy = math.max(0, math.floor((camY - scanRadius) / BUCKET_SIZE))
                local maxBy = math.min(20, math.floor((camY + scanRadius) / BUCKET_SIZE))
                local ordered = {}
                for bx = minBx, maxBx do
                    for by = minBy, maxBy do
                        local bKey = by * 4096 + bx
                        if grid[bKey] then
                            local dx = bx - camBx
                            local dy = by - camBy
                            ordered[#ordered + 1] = { key = bKey, d2 = dx * dx + dy * dy }
                        end
                    end
                end
                table.sort(ordered, function(a, b) return a.d2 < b.d2 end)
                for i = 1, #ordered do
                    buckets[i] = ordered[i].key
                end
            end
            pass = {
                mgr = curMgr,
                lod = curLod,
                camX = camX,
                camY = camY,
                camZoom = camZoom,
                scaleDirty = scaleDirty == true,
                token = tok,
                phase = "EVICT",
                resNeedUpdate = resNeedNow,
                evictKeys = evictKeys,
                evictIdx = 1,
                evictHqKeys = evictHqKeys,
                evictHqIdx = 1,
                labelKeys = labelKeys,
                labelIdx = 1,
                restoreKeys = restoreKeys,
                restoreIdx = 1,
                rescaleMonKeys = rescaleMonKeys,
                rescaleMonIdx = 1,
                rescaleHqKeys = rescaleHqKeys,
                rescaleHqIdx = 1,
                rescaleResKeys = rescaleResKeys,
                rescaleResIdx = 1,
                buckets = buckets,
                bucketIdx = 1,
                curBucketKeys = nil,
                itemIdx = 1,
            }
            _G._MasterReconcilePass = pass
        end

        if pass.phase == "EVICT" then
            local nearMap = _G._MasterNear3DMonsters
            local demoteOps = 0
            while pass.evictIdx <= #pass.evictKeys do
                local pIdx = pass.evictKeys[pass.evictIdx]
                pass.evictIdx = pass.evictIdx + 1
                local mObj = nearMap and nearMap[pIdx]
                if mObj and mObj._ApplyMonsterLodState then
                    local px = mObj._cachedTileX
                    local py = mObj._cachedTileY
                    if not px or not py then
                        px, py = FastIndexToXY(pIdx)
                        mObj._cachedTileX = px
                        mObj._cachedTileY = py
                    end
                    local dist = math.max(math.abs(px - pass.camX), math.abs(py - pass.camY))
                    if (pass.lod >= 3 or dist > MONSTER_EVICT_3D_RADIUS) and mObj.isInBattle ~= true then
                        local info = curMgr.GetPointInfo and curMgr:GetPointInfo(pIdx)
                        pcall(mObj._ApplyMonsterLodState, mObj, info)
                    end
                elseif nearMap then
                    nearMap[pIdx] = nil
                end
                demoteOps = demoteOps + 1
                if pass.evictIdx <= #pass.evictKeys and (demoteOps % 16 == 0) and (os.clock() - streamStart) >= 0.0025 then
                    _G._MasterLodDirty = true
                    return false
                end
            end
            local nearHqMap = _G._MasterNear3DHQs
            while pass.evictHqIdx <= #pass.evictHqKeys do
                local pIdx = pass.evictHqKeys[pass.evictHqIdx]
                pass.evictHqIdx = pass.evictHqIdx + 1
                local hqObj = nearHqMap and nearHqMap[pIdx]
                if hqObj and hqObj.LodChange then
                    local px = hqObj._cachedTileX
                    local py = hqObj._cachedTileY
                    if not px or not py then
                        px, py = FastIndexToXY(pIdx)
                        hqObj._cachedTileX = px
                        hqObj._cachedTileY = py
                    end
                    if pass.lod >= 3 or math.abs(px - pass.camX) > 115 or math.abs(py - pass.camY) > 115 then
                        pcall(hqObj.LodChange, hqObj, pass.lod)
                    end
                elseif nearHqMap then
                    nearHqMap[pIdx] = nil
                end
                demoteOps = demoteOps + 1
                if pass.evictHqIdx <= #pass.evictHqKeys and (demoteOps % 16 == 0) and (os.clock() - streamStart) >= 0.0025 then
                    _G._MasterLodDirty = true
                    return false
                end
            end
            pass.phase = "LABELS"
        end

        if pass.phase == "LABELS" then
            if pass.lod >= 5 and pass.labelKeys and pass.labelIdx <= #pass.labelKeys then
                local lblMap = _G._MasterProxyMonsterLabels
                local lr = curMgr.GetLabelRenderer and curMgr:GetLabelRenderer()
                local lblOps = 0
                while pass.labelIdx <= #pass.labelKeys do
                    local pIdx = pass.labelKeys[pass.labelIdx]
                    pass.labelIdx = pass.labelIdx + 1
                    local mObj = lblMap and lblMap[pIdx]
                    if mObj and mObj._proxyLabelHandle ~= nil then
                        if lr and lr.RemoveLabel then
                            pcall(lr.RemoveLabel, lr, mObj._proxyLabelHandle)
                        end
                        mObj._proxyLabelHandle = nil
                        mObj._proxyLabelLv = nil
                    end
                    if lblMap then
                        lblMap[pIdx] = nil
                    end
                    lblOps = lblOps + 1
                    if pass.labelIdx <= #pass.labelKeys and (lblOps % 16 == 0) and (os.clock() - streamStart) >= 0.0025 then
                        _G._MasterLodDirty = true
                        return false
                    end
                end
            end
            pass.phase = "SCAN"
        end

        if pass.phase == "SCAN" then
            local grid = _G._MasterSpatialGrid
            if pass.lod <= 2 and grid and curMgr.allObj then
                local ops = 0
                while pass.bucketIdx <= #pass.buckets do
                    local bKey = pass.buckets[pass.bucketIdx]
                    local bucket = grid[bKey]
                    if bucket then
                        if not pass.curBucketKeys then
                            local keys = {}
                            for k in pairs(bucket) do
                                keys[#keys + 1] = k
                            end
                            pass.curBucketKeys = keys
                            pass.itemIdx = 1
                        end
                        while pass.itemIdx <= #pass.curBucketKeys do
                            local k = pass.curBucketKeys[pass.itemIdx]
                            pass.itemIdx = pass.itemIdx + 1
                            local v = bucket[k]
                            local obj = curMgr.allObj[k]
                            if obj and obj._lastReconcileToken ~= pass.token then
                                obj._lastReconcileToken = pass.token
                                if obj._isProxyMode and obj._ApplyMonsterLodState then
                                    local px = obj._cachedTileX or (type(v) == "table" and v._px)
                                    local py = obj._cachedTileY or (type(v) == "table" and v._py)
                                    if not px or not py then
                                        px, py = FastIndexToXY(k)
                                    end
                                    if math.max(math.abs(px - pass.camX), math.abs(py - pass.camY)) <= MONSTER_NEAR_3D_RADIUS then
                                        local info = (type(v) == "table" and v.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(k))
                                        pcall(obj._ApplyMonsterLodState, obj, info)
                                    end
                                elseif obj._ApplyInstancedLodState then
                                    if (obj.lodLv or 0) ~= pass.lod or pass.resNeedUpdate then
                                        obj.lodLv = pass.lod
                                        local info = (type(v) == "table" and v.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(k))
                                        if info then pcall(obj._ApplyInstancedLodState, obj, info, false) end
                                    end
                                elseif obj.CreateMain and (obj._isProxyMode or not obj.instance) then
                                    local px = obj._cachedTileX or (type(v) == "table" and v._px)
                                    local py = obj._cachedTileY or (type(v) == "table" and v._py)
                                    if not px or not py then
                                        px, py = FastIndexToXY(k)
                                        obj._cachedTileX = px
                                        obj._cachedTileY = py
                                    end
                                    if math.abs(px - pass.camX) <= 110 and math.abs(py - pass.camY) <= 110 then
                                        if obj.LodChange and (obj._isProxyMode or (obj.lodLv or 0) ~= pass.lod) then
                                            pcall(obj.LodChange, obj, pass.lod)
                                        elseif obj.CreateMain then
                                            local info = (type(v) == "table" and v.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(k))
                                            if info then pcall(obj.CreateMain, obj, info) end
                                        end
                                    end
                                end
                                ops = ops + 1
                                local hasRemaining = (pass.itemIdx <= #pass.curBucketKeys) or (pass.bucketIdx < #pass.buckets)
                                if hasRemaining and (ops % 32 == 0) and (os.clock() - streamStart) >= 0.0025 then
                                    _G._MasterLodDirty = true
                                    return false
                                end
                            end
                        end
                    end
                    pass.curBucketKeys = nil
                    pass.itemIdx = 1
                    pass.bucketIdx = pass.bucketIdx + 1
                end
            end
            pass.phase = "RESTORE_LABELS"
        end

        if pass.phase == "RESTORE_LABELS" then
            if pass.lod <= 4 and pass.restoreKeys and pass.restoreIdx <= #pass.restoreKeys then
                local proxyMap = _G._MasterProxyMonsters
                local allObj = curMgr.allObj
                local toggles = _G._MasterToggles
                local restoreOps = 0
                while pass.restoreIdx <= #pass.restoreKeys do
                    local pIdx = pass.restoreKeys[pass.restoreIdx]
                    pass.restoreIdx = pass.restoreIdx + 1
                    local obj = proxyMap and proxyMap[pIdx]
                    if obj and obj._isProxyMode and obj._proxyLabelHandle == nil and obj._EnsureProxyVisual then
                        if allObj and allObj[pIdx] ~= obj then
                            if proxyMap then proxyMap[pIdx] = nil end
                        else
                            local vp = curMgr.allViewPoints and curMgr.allViewPoints[pIdx]
                            local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(pIdx))
                            local allowed = true
                            if toggles then
                                if toggles.masterEnabled == false then
                                    local px = obj._cachedTileX
                                    local py = obj._cachedTileY
                                    if not px or not py then
                                        px, py = FastIndexToXY(pIdx)
                                        obj._cachedTileX = px
                                        obj._cachedTileY = py
                                    end
                                    if math.max(math.abs(px - pass.camX), math.abs(py - pass.camY)) > 48 then
                                        allowed = false
                                    end
                                end
                                if allowed then
                                    local cat = GetMonsterCategory({ pointInfo = info, _parsedExtra = obj.monsterInfo })
                                    if (cat == "BOOMER" or cat == "BOSS") and toggles.showBoomers == false then
                                        allowed = false
                                    elseif cat == "ZOMBIE" and toggles.showZombies == false then
                                        allowed = false
                                    end
                                end
                            end
                            if allowed then
                                pcall(obj._EnsureProxyVisual, obj, info)
                            end
                        end
                    end
                    restoreOps = restoreOps + 1
                    if pass.restoreIdx <= #pass.restoreKeys and (restoreOps % 16 == 0) and (os.clock() - streamStart) >= 0.0025 then
                        _G._MasterLodDirty = true
                        return false
                    end
                end
            end
            pass.phase = "RESCALE"
        end

        if pass.phase == "RESCALE" and pass.scaleDirty then
            local allObj = curMgr.allObj
            local rescaleOps = 0
            local proxyHqs = _G._MasterProxyHQs
            while pass.rescaleHqIdx <= #pass.rescaleHqKeys do
                local pIdx = pass.rescaleHqKeys[pass.rescaleHqIdx]
                pass.rescaleHqIdx = pass.rescaleHqIdx + 1
                local hqObj = proxyHqs and proxyHqs[pIdx]
                if hqObj and hqObj._isProxyMode and hqObj._EnsureProxyVisual then
                    if allObj and allObj[pIdx] ~= hqObj then
                        if proxyHqs then proxyHqs[pIdx] = nil end
                    else
                        local vp = curMgr.allViewPoints and curMgr.allViewPoints[pIdx]
                        local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(pIdx))
                        pcall(hqObj._EnsureProxyVisual, hqObj, info, true)
                    end
                end
                rescaleOps = rescaleOps + 1
                if (rescaleOps % 64 == 0) and (os.clock() - streamStart) >= 0.006 then
                    _G._MasterLodDirty = true
                    return false
                end
            end
            local proxyMons = _G._MasterProxyMonsters
            while pass.rescaleMonIdx <= #pass.rescaleMonKeys do
                local pIdx = pass.rescaleMonKeys[pass.rescaleMonIdx]
                pass.rescaleMonIdx = pass.rescaleMonIdx + 1
                local mObj = proxyMons and proxyMons[pIdx]
                if mObj and mObj._isProxyMode and mObj._EnsureProxyVisual then
                    if allObj and allObj[pIdx] ~= mObj then
                        if proxyMons then proxyMons[pIdx] = nil end
                    else
                        local vp = curMgr.allViewPoints and curMgr.allViewPoints[pIdx]
                        local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(pIdx))
                        pcall(mObj._EnsureProxyVisual, mObj, info, true)
                    end
                end
                rescaleOps = rescaleOps + 1
                if (rescaleOps % 64 == 0) and (os.clock() - streamStart) >= 0.006 then
                    _G._MasterLodDirty = true
                    return false
                end
            end
            local resObjs = _G._MasterResInstancedObjs
            while pass.rescaleResIdx <= #pass.rescaleResKeys do
                local pIdx = pass.rescaleResKeys[pass.rescaleResIdx]
                pass.rescaleResIdx = pass.rescaleResIdx + 1
                local rObj = resObjs and resObjs[pIdx]
                if rObj and rObj.iconHandle ~= nil and rObj.RefreshInstancedFarIcon then
                    if allObj and allObj[pIdx] ~= rObj then
                        if resObjs then resObjs[pIdx] = nil end
                    else
                        local vp = curMgr.allViewPoints and curMgr.allViewPoints[pIdx]
                        local info = (vp and vp.pointInfo) or (curMgr.GetPointInfo and curMgr:GetPointInfo(pIdx))
                        if info then pcall(rObj.RefreshInstancedFarIcon, rObj, info, true) end
                    end
                end
                rescaleOps = rescaleOps + 1
                if (rescaleOps % 64 == 0) and (os.clock() - streamStart) >= 0.006 then
                    _G._MasterLodDirty = true
                    return false
                end
            end
            local fb = _G._MasterMonsterFallbackBatch
            local dynCfgs = _G._MasterDynamicIconConfigs
            if fb and fb.count > 0 and dynCfgs and dynCfgs.MONSTER and dynCfgs.MONSTER.scale then
                local newSc = dynCfgs.MONSTER.scale
                for _, ent in pairs(fb.entries) do
                    ent.scale = newSc
                end
                fb.dirty = true
            end
            _G._MasterLastScaleZoom = pass.camZoom
        end
        _G._MasterReconcilePass = nil
        return true
    end

    local function _streamWork()
        local curMgr = DataCenter and DataCenter.WorldPointManager
        local curWs = SceneManager and SceneManager.World
        if not (curMgr and curMgr.isInit == true) then
            streamHasMoreWork = true
            _G._MasterStreamActive = false
            return
        end
        -- Defer heavy background world-point streaming during high-intensity cross-state battles
        if (tonumber(_G._MasterCombatTier) or 0) >= 2 and (_G._MasterToggles == nil or (_G._MasterToggles.warSmooth ~= false and _G._MasterToggles.warSmooth ~= "off")) then
            _G._MasterStreamActive = false
            return
        end

        local streamStart = os.clock()
        _camTileCacheFrame = -1
        _camZoomCacheFrame = -1
        SyncSpatialGridIfReplaced(curMgr)
        if _G._MasterStreamReset then
            _G._MasterStreamReset = false
            _pendingBucketKeys = {}
            _pendingBucketIdx = 1
            _pendingBucketSeen = {}
            lastStreamCamX, lastStreamCamY = -9999, -9999
            lastLodReconcile = -1
            lastLodCamX, lastLodCamY = -9999, -9999
            lastResLodReconcile = -1
            _G._MasterLastResLodCamX = -9999
            _G._MasterLastResLodCamY = -9999
            _G._MasterLastScaleZoom = -9999
            _G._MasterReconcilePass = nil
            streamHasMoreWork = false
        end
        local camX, camY = GetActualCameraTilePos(curMgr, curWs)
        local curLod = (curMgr and curMgr.lodLv) or 1
        local camZoom, hasRealCam = GetCameraZoom(curWs, curMgr)
        local cfgChanged = false
        if hasRealCam and _G._MasterRefreshDynamicIconConfigs then
            cfgChanged = _G._MasterRefreshDynamicIconConfigs(camZoom, false) == true
        end
        local scaleDirty = hasRealCam and (cfgChanged or (math.abs(camZoom - (_G._MasterLastScaleZoom or -9999)) >= 120))
        local camBx = math.floor(camX / BUCKET_SIZE)
        local camBy = math.floor(camY / BUCKET_SIZE)
        local moved = (math.abs(camX - lastStreamCamX) >= 6 or math.abs(camY - lastStreamCamY) >= 6)
        if moved then
            _G._LastCameraMoveClock = streamStart
            if _G.RefreshCameraSectorNow then
                pcall(_G.RefreshCameraSectorNow, curMgr, false)
            end
        end
        local resMoved = (curLod ~= lastResLodReconcile)
            or (math.abs(camX - (_G._MasterLastResLodCamX or -9999)) >= 6)
            or (math.abs(camY - (_G._MasterLastResLodCamY or -9999)) >= 6)
        local lodChanged = (curLod ~= lastLodReconcile)
            or (_G._MasterLodDirty == true)
            or (math.abs(camX - lastLodCamX) >= 4 or math.abs(camY - lastLodCamY) >= 4)
            or resMoved
            or scaleDirty
        if lodChanged then
            _G._MasterLodDirty = false
            local lodDone = _reconcileMonsterAndResourceLods(curMgr, camX, camY, curLod, streamStart, camZoom, scaleDirty)
            if lodDone then
                lastLodReconcile = curLod
                lastLodCamX = camX
                lastLodCamY = camY
                if resMoved then
                    lastResLodReconcile = curLod
                    _G._MasterLastResLodCamX = camX
                    _G._MasterLastResLodCamY = camY
                end
            end
        end
        local forced = (_G._ForceStreamRescan == true)
        local dirtyBuckets = _G._MasterDirtyBuckets
        local hasDirty = (dirtyBuckets ~= nil and next(dirtyBuckets) ~= nil)
        local hasPending = (_pendingBucketIdx <= #_pendingBucketKeys)
        if not moved and not forced and not hasDirty and not hasPending then
            streamHasMoreWork = (_G._MasterLodDirty == true)
            _G._MasterStreamActive = streamHasMoreWork
            return
        end

        local needSort = false
        if forced then
            _pendingBucketKeys = {}
            _pendingBucketIdx = 1
            _pendingBucketSeen = {}
            _G._ForceStreamRescan = false
            if dirtyBuckets then
                for dk in pairs(dirtyBuckets) do dirtyBuckets[dk] = nil end
            end
            for bKey in pairs(_G._MasterSpatialGrid or {}) do
                _enqueueStreamBucket(bKey)
            end
            lastStreamCamX = camX
            lastStreamCamY = camY
            needSort = true
        else
            if moved then
                local minBx = math.max(0, math.floor((camX - STREAM_MAX_RADIUS) / BUCKET_SIZE))
                local maxBx = math.min(20, math.floor((camX + STREAM_MAX_RADIUS) / BUCKET_SIZE))
                local minBy = math.max(0, math.floor((camY - STREAM_MAX_RADIUS) / BUCKET_SIZE))
                local maxBy = math.min(20, math.floor((camY + STREAM_MAX_RADIUS) / BUCKET_SIZE))
                for bx = minBx, maxBx do
                    for by = minBy, maxBy do
                        _enqueueStreamBucket(by * 4096 + bx)
                    end
                end
                lastStreamCamX = camX
                lastStreamCamY = camY
                needSort = true
            end
            if hasDirty then
                for dk in pairs(dirtyBuckets) do
                    dirtyBuckets[dk] = nil
                    _enqueueStreamBucket(dk)
                end
                needSort = true
            end
        end

        if needSort then
            _sortPendingNearest(camBx, camBy)
        end

        local queuedThisTick = 0
        local hitCap = false
        local grid = _G._MasterSpatialGrid
        if grid and curMgr.AddToBuildList then
            while _pendingBucketIdx <= #_pendingBucketKeys do
                local bKey = _pendingBucketKeys[_pendingBucketIdx]
                local bx = bKey % 4096
                local by = math.floor(bKey / 4096)
                local isViewportCore = (math.abs(bx - camBx) <= 1 and math.abs(by - camBy) <= 1)
                local bucket = grid[bKey]
                if bucket then
                    for k, v in pairs(bucket) do
                        if type(v) == "table" and (v.mainIndex == nil or v.mainIndex == k) and (v.pointInfo ~= nil or v.desertInfo ~= nil) then
                            if not (curMgr.allObj and curMgr.allObj[k]) and not (curMgr.toBuildSet and curMgr.toBuildSet[k]) then
                                if _G.ShouldBuildPointNow(curMgr, k, v, camX, camY, false) then
                                    curMgr:AddToBuildList(k)
                                    queuedThisTick = queuedThisTick + 1
                                    if (not isViewportCore) and (queuedThisTick >= 400 or ((queuedThisTick % 16 == 0) and (os.clock() - streamStart) >= 0.0025)) then
                                        hitCap = true
                                        break
                                    end
                                end
                            end
                        end
                    end
                end
                if hitCap then
                    break
                end
                _pendingBucketSeen[bKey] = nil
                _pendingBucketIdx = _pendingBucketIdx + 1
            end
        end
        if _pendingBucketIdx > #_pendingBucketKeys then
            _pendingBucketKeys = {}
            _pendingBucketIdx = 1
            _pendingBucketSeen = {}
            streamHasMoreWork = (_G._MasterLodDirty == true)
        else
            streamHasMoreWork = true
        end
        _G._MasterStreamActive = streamHasMoreWork
    end

    local function runCameraStreamer()
        if _G._masterStreamToken ~= streamToken then return end
        pcall(_streamWork)
        tmManager:DelayInvoke(runCameraStreamer, streamHasMoreWork and 0.05 or 0.20)
    end
    tmManager:DelayInvoke(runCameraStreamer, 0.05)
end

-- R3 Safe Strictly Read-Only Pre-Loading (Staggered post-login warm-up, zero SFS/UI/Guide mutation)
_G._hzPreloadDone = _G._hzPreloadDone or {}
_G._WarmupState = _G._WarmupState or {
    started = false,
    done = false,
    role = "main",
    uid = "",
    tablesWarmed = 0,
    managersWarmed = 0,
    shadersStarted = false,
    assetsWarmed = 0,
    skippedReason = "",
    errors = {},
}

local function _checkPreloadReadiness()
    if not LuaEntry or LuaEntry.m_isStartGame ~= true or LuaEntry.isInitDB ~= true then
        return false, "not_started_or_db_uninit"
    end
    if not LuaEntry.Player then
        return false, "no_player"
    end
    local uid = tostring(LuaEntry.Player.uid or "")
    if uid == "" or uid == "0" or uid == "nil" then
        return false, "invalid_uid"
    end
    if not DataCenter or not LocalController or not LocalController.instance or not TimerManager then
        return false, "core_singletons_missing"
    end
    if not SceneManager or (SceneManager.CurrSceneID ~= 1 and SceneManager.CurrSceneID ~= 2) then
        return false, "unsupported_scene"
    end
    local um = UIManager and UIManager.GetInstance and UIManager:GetInstance()
    if not um or um.__cProjectStateReady ~= true then
        return false, "ui_not_ready"
    end
    if DataCenter.GuideManager and DataCenter.GuideManager.InGuide and DataCenter.GuideManager:InGuide() then
        return false, "in_guide"
    end
    if DataCenter.MemoryPolicyManager and DataCenter.MemoryPolicyManager._needReleaseCache == true then
        return false, "low_memory_policy"
    end
    return true, uid
end

local function _roleRank(r)
    if r == "main" or r == true then return 2 end
    if r == "farm" then return 1 end
    return 0
end

local function _warmXmlTable(lc, tblName, st)
    if not tblName or tblName == "" then return end
    local inMem = false
    if lc.HasTableInMem then
        local okMem, memVal = pcall(lc.HasTableInMem, lc, tblName)
        if not okMem then
            st.errors[#st.errors + 1] = tostring(tblName) .. ".HasTableInMem:" .. tostring(memVal)
            return
        end
        inMem = (memVal == true)
    end
    if not inMem and lc.isTableLoaded then
        local okLoaded, loadedVal = pcall(lc.isTableLoaded, lc, tblName)
        if not okLoaded then
            st.errors[#st.errors + 1] = tostring(tblName) .. ".isTableLoaded:" .. tostring(loadedVal)
            return
        end
        inMem = (loadedVal == true)
    end
    if not inMem and lc.getTable then
        local ok, res = pcall(lc.getTable, lc, tblName)
        if ok then
            local loadedNow = (res ~= nil)
            if not loadedNow and lc.HasTableInMem then
                local okAfter, afterVal = pcall(lc.HasTableInMem, lc, tblName)
                loadedNow = okAfter and (afterVal == true)
            end
            if not loadedNow and lc.isTableLoaded then
                local okAfterL, afterLVal = pcall(lc.isTableLoaded, lc, tblName)
                loadedNow = okAfterL and (afterLVal == true)
            end
            if loadedNow then
                st.tablesWarmed = (st.tablesWarmed or 0) + 1
            else
                st.errors[#st.errors + 1] = tostring(tblName) .. ":getTable_returned_nil"
            end
        else
            st.errors[#st.errors + 1] = tostring(tblName) .. ":" .. tostring(res)
        end
    end
end

local function _warmManagerMethod(mgr, methodName, st)
    if mgr and type(mgr[methodName]) == "function" then
        local ok, err = pcall(mgr[methodName], mgr)
        if ok then
            return true
        end
        st.errors[#st.errors + 1] = methodName .. ":" .. tostring(err)
    end
    return false
end

function _G.WarmReadOnlyEngineCaches(opts)
    opts = type(opts) == "table" and opts or {}
    local rawRole = opts.role or (_G._FarmEcoMode and "farm" or "main")
    local role = (tostring(rawRole):lower() == "farm") and "farm" or "main"
    local force = opts.force == true
    local st = _G._WarmupState
    st.errors = st.errors or {}

    local ready, uidOrReason = _checkPreloadReadiness()
    if not ready then
        st.skippedReason = uidOrReason
        return "SKIPPED:" .. tostring(uidOrReason)
    end
    local uid = uidOrReason

    local doneVal = _G._hzPreloadDone[uid]
    if _roleRank(doneVal) >= _roleRank(role) and not force then
        if st.started and st.uid ~= uid then
            _G._hzWarmupToken = (_G._hzWarmupToken or 0) + 1
            st.started = false
        end
        st.uid = uid
        st.role = (doneVal == true) and "main" or doneVal
        st.done = true
        st.skippedReason = "already_warmed"
        return "ALREADY_DONE"
    end
    if st.started and st.uid == uid and _roleRank(role) <= _roleRank(st.role) and not force then
        return "IN_PROGRESS"
    end

    local okLc, lc = pcall(LocalController.instance)
    if not okLc or not lc then
        st.skippedReason = "no_local_controller"
        return "SKIPPED:no_local_controller"
    end

    st.role = role
    st.uid = uid
    st.started = true
    st.done = false
    st.skippedReason = ""
    st.tablesWarmed = 0
    st.managersWarmed = 0
    st.shadersStarted = false
    st.assetsWarmed = 0
    st.errors = {}

    local tasks = {}
    local tn = (type(TableName) == "table" and TableName) or {}

    -- Tier 1 Core Tables (Main + Farm): string key lists prevent Lua nil-hole truncation
    local coreEnumKeys = {
        "GoodsTab", "Resource", "DailyQuest", "BuildingDes", "LevelUp",
        "ScienceNew", "APSScienceTab", "ArmsTab", "LwDispatchSetting",
        "LwDispatchTask", "NewHeroesLevelUp", "HeroMilitaryRank", "Equip",
        "EquipAttribute", "NewHeroesB", "Vip", "Affect_Num", "CollectResource",
    }
    local coreExtraKeys = {
        {"Building", "building"}, {"DetectEvent", "detect_event"},
        {"GatherResource", "aps_gather_resource"}, {"VipTemp", "vip_temp"},
        {"EffectNumDesc", "effect_num_des"}, {"NewHeroes", "aps_new_heroes"},
        {"SkillTab", "skill"},
    }
    for _, key in ipairs(coreEnumKeys) do
        local t = tn[key]
        if t ~= nil and t ~= "" then
            tasks[#tasks + 1] = function() _warmXmlTable(lc, t, st) end
        end
    end
    for _, pair in ipairs(coreExtraKeys) do
        local t = tn[pair[1]] or pair[2]
        if t ~= nil and t ~= "" then
            tasks[#tasks + 1] = function() _warmXmlTable(lc, t, st) end
        end
    end

    if role == "main" then
        -- Tier 1 Main-only UI/map tables
        local mainEnumKeys = {
            "Monster", "WorldCity", "CarCompon", "CarMicrochip",
            "CarMicrochipAttribute", "Decoration", "Government",
            "WorldLod", "TroopAction", "SidebarType",
        }
        local mainExtraKeys = {
            {"CarMicrochipGrading", "car_microchip_grading"},
            {"NationConf", "aps_country"},
        }
        for _, key in ipairs(mainEnumKeys) do
            local t = tn[key]
            if t ~= nil and t ~= "" then
                tasks[#tasks + 1] = function() _warmXmlTable(lc, t, st) end
            end
        end
        for _, pair in ipairs(mainExtraKeys) do
            local t = tn[pair[1]] or pair[2]
            if t ~= nil and t ~= "" then
                tasks[#tasks + 1] = function() _warmXmlTable(lc, t, st) end
            end
        end

        -- Tier 2 Read-Only DataCenter.*TemplateManager singletons (msgs=0, events=0)
        local tmSpecs = {
            { "ScienceTemplateManager", function(m)
                if not m.initFinish or (type(m.scienceTemplateDic) == "table" and not next(m.scienceTemplateDic)) then
                    local ok = _warmManagerMethod(m, "TryInitAllTab", st)
                    if _warmManagerMethod(m, "TryInitAllScience", st) then ok = true end
                    if not ok then ok = _warmManagerMethod(m, "InitAllTemplate", st) end
                    if ok then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "HeroTemplateManager", function(m)
                if type(m.templateIds) ~= "table" or #m.templateIds == 0 then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "HeroLevelUpTemplateManager", function(m)
                if m.isInit ~= true and (type(m.templateDic) ~= "table" or not next(m.templateDic)) then
                    if _warmManagerMethod(m, "TransAllTemplates", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "HeroEquipTemplateManager", function(m)
                if m.isInit ~= true and (type(m.allTemplate) ~= "table" or not next(m.allTemplate)) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "CarChipTemplateManager", function(m)
                local warmed = false
                if type(m.allCarChipTemplate) ~= "table" or not next(m.allCarChipTemplate) then
                    if _warmManagerMethod(m, "InitCarChipTemplate", st) then warmed = true end
                end
                if type(m.allCarChipAttributeTemplate) ~= "table" or not next(m.allCarChipAttributeTemplate) then
                    if _warmManagerMethod(m, "InitCarChipAttributeTemplate", st) then warmed = true end
                end
                if type(m.allCarChipGradingTemplate) ~= "table" or not next(m.allCarChipGradingTemplate) then
                    if _warmManagerMethod(m, "InitCarChipGradingTemplate", st) then warmed = true end
                end
                if type(m.allCarChipPromoteTemplate) ~= "table" or not next(m.allCarChipPromoteTemplate) then
                    if _warmManagerMethod(m, "InitCarChipPromoteTemplate", st) then warmed = true end
                end
                if warmed then st.managersWarmed = st.managersWarmed + 1 end
            end },
            { "ItemTemplateManager", function(m)
                if type(m.itemDic) ~= "table" or not next(m.itemDic) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "VIPTemplateManager", function(m)
                if type(m.vipDataIds) ~= "table" or #m.vipDataIds == 0 then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "DetectEventTemplateManager", function(m)
                if type(m.detectEventTemplateDic) ~= "table" or not next(m.detectEventTemplateDic) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "DecorationTemplateManager", function(m)
                if type(m.templateDic) ~= "table" or not next(m.templateDic) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "NationTemplateManager", function(m)
                if type(m.nationsDic) ~= "table" or not next(m.nationsDic) then
                    if _warmManagerMethod(m, "InitNationDic", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "GovernmentTemplateManager", function(m)
                if m.isInit ~= true and (type(m.templateDic) ~= "table" or not next(m.templateDic)) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "MailGroupTemplateManager", function(m)
                if type(m.templateDict) ~= "table" or not next(m.templateDict) then
                    if _warmManagerMethod(m, "InitTemplateDict", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "MailShowTemplateManager", function(m)
                if type(m.templateDict) ~= "table" or not next(m.templateDict) then
                    if _warmManagerMethod(m, "InitTemplateDict", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "TroopActionTemplateManager", function(m)
                if type(m.tempDict) ~= "table" or not next(m.tempDict) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "SUSidebarTemplateManager", function(m)
                if m.isInit ~= true and (type(m.allTemplate) ~= "table" or not next(m.allTemplate)) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
            { "SUSidebarTypeTemplateManager", function(m)
                if m.isInit ~= true and (type(m.allTemplate) ~= "table" or not next(m.allTemplate)) then
                    if _warmManagerMethod(m, "InitAllTemplate", st) then st.managersWarmed = st.managersWarmed + 1 end
                end
            end },
        }
        for i = 1, #tmSpecs do
            local spec = tmSpecs[i]
            tasks[#tasks + 1] = function()
                local mgrObj = DataCenter and DataCenter[spec[1]]
                if mgrObj then spec[2](mgrObj) end
            end
        end

        -- Tier 3 Strictly Read-Only Engine Caches, Shaders & Local Assets (Main only)
        tasks[#tasks + 1] = function()
            local okSem, errSem = pcall(function()
                local sem = DataCenter and DataCenter.ShaderEffectManager
                if sem and type(sem.Startup) == "function" and (type(sem.material) ~= "table" or not next(sem.material)) then
                    sem:Startup()
                end
            end)
            if not okSem then
                st.errors[#st.errors + 1] = "ShaderEffectManager.Startup:" .. tostring(errSem)
            end
        end

        tasks[#tasks + 1] = function()
            local okFind, smgr = pcall(function()
                local s = CS and CS.GameEntry and CS.GameEntry.Shader
                if s and not IsNull(s) then return s end
                local smCls = CS and CS.ShaderManager
                if not smCls then return nil end
                local okInst, inst = pcall(function() return smCls.Instance end)
                if okInst and inst and not IsNull(inst) then return inst end
                local okGet, g = pcall(function()
                    return smCls.GetInstance and smCls:GetInstance() or nil
                end)
                if okGet and g and not IsNull(g) then return g end
                return smCls
            end)
            if not okFind then
                st.errors[#st.errors + 1] = "ShaderManager.resolve:" .. tostring(smgr)
                return
            end
            if not smgr or IsNull(smgr) then return end
            local okInit, initDone = pcall(function()
                return smgr.IsInitDone and smgr:IsInitDone() == true
            end)
            if not okInit then
                st.errors[#st.errors + 1] = "ShaderManager.IsInitDone:" .. tostring(initDone)
                return
            end
            if not initDone then return end
            local okCheck, needWarm = pcall(function()
                return smgr.IsWarmUpDone and (not smgr:IsWarmUpDone())
                    and smgr.GetCurWarmUpQueueCount and (smgr:GetCurWarmUpQueueCount() > 0)
            end)
            if not okCheck then
                st.errors[#st.errors + 1] = "ShaderManager.check:" .. tostring(needWarm)
                return
            end
            if needWarm then
                local okStart, errStart = pcall(function()
                    if smgr.StartWarmupByFrame then
                        smgr:StartWarmupByFrame()
                        return true
                    end
                    return false
                end)
                if okStart and errStart == true then
                    st.shadersStarted = true
                elseif not okStart then
                    st.errors[#st.errors + 1] = "ShaderManager.StartWarmupByFrame:" .. tostring(errStart)
                end
            end
        end

        tasks[#tasks + 1] = function()
            local okRm, rm = pcall(function()
                local r = CS and CS.GameEntry and CS.GameEntry.Resource
                if r and not IsNull(r) then return r end
                local rmCls = CS and CS.ResourceManager
                if not rmCls then return nil end
                local okInst, inst = pcall(function() return rmCls.Instance end)
                if okInst and inst and not IsNull(inst) then return inst end
                local okGet, g = pcall(function()
                    return rmCls.GetInstance and rmCls:GetInstance() or nil
                end)
                if okGet and g and not IsNull(g) then return g end
                return rmCls
            end)
            if not okRm then
                st.errors[#st.errors + 1] = "ResourceManager.resolve:" .. tostring(rm)
                return
            end
            if not rm or IsNull(rm) then return end

            local okPt, pType = pcall(function()
                return CS and CS.ResourceManager and CS.ResourceManager.PreloadType and CS.ResourceManager.PreloadType.Cache
            end)
            if not okPt then
                st.errors[#st.errors + 1] = "ResourceManager.PreloadType:" .. tostring(pType)
                pType = nil
            end

            if pType ~= nil then
                local localIcons = {
                    "Assets/Main/Sprites/LodIcon/mine_lod_metal.png",
                    "Assets/Main/Sprites/LodIcon/mine_lod_wood.png",
                    "Assets/Main/Sprites/LodIcon/mine_lod_electricity.png",
                    "Assets/Main/Sprites/LodIcon/mine_lod_money.png",
                    "Assets/Main/Sprites/LodIcon/gold_select.png",
                }
                for _, path in ipairs(localIcons) do
                    local okPre, warmed = pcall(function()
                        if rm.IsAssetDownloaded and rm.HasAsset and rm.PreloadAsset
                            and rm:IsAssetDownloaded(path) == true and rm:HasAsset(path) == true then
                            rm:PreloadAsset(path, pType, nil)
                            return true
                        end
                        return false
                    end)
                    if okPre and warmed == true then
                        st.assetsWarmed = st.assetsWarmed + 1
                    elseif not okPre then
                        st.errors[#st.errors + 1] = tostring(path) .. ":" .. tostring(warmed)
                    end
                end
            end

            local okPtm, ptm = pcall(function()
                return CS and CS.GameEntry and CS.GameEntry.ParticleTemplate
            end)
            if not okPtm then
                st.errors[#st.errors + 1] = "ParticleTemplate.resolve:" .. tostring(ptm)
                return
            end
            if ptm and not IsNull(ptm) and type(_G._hzLocalParticlePaths) == "table" then
                for _, pPath in ipairs(_G._hzLocalParticlePaths) do
                    if type(pPath) == "string" and pPath ~= "" then
                        local okWarm, warmed = pcall(function()
                            if ptm.IsWarmed and ptm.Warm and rm.IsAssetDownloaded and rm.HasAsset
                                and rm:IsAssetDownloaded(pPath) == true and rm:HasAsset(pPath) == true
                                and not ptm:IsWarmed(pPath) then
                                ptm:Warm(pPath)
                                return true
                            end
                            return false
                        end)
                        if okWarm and warmed == true then
                            st.assetsWarmed = st.assetsWarmed + 1
                        elseif not okWarm then
                            st.errors[#st.errors + 1] = tostring(pPath) .. ":" .. tostring(warmed)
                        end
                    end
                end
            end
        end
    end

    local tm = TimerManager:GetInstance()
    local warmToken = (_G._hzWarmupToken or 0) + 1
    _G._hzWarmupToken = warmToken
    local idx = 1

    local function runSlice()
        if _G._hzWarmupToken ~= warmToken then return end
        local okReady, reason = _checkPreloadReadiness()
        if not okReady then
            st.started = false
            st.skippedReason = reason
            return
        end
        if reason ~= uid then
            st.started = false
            st.skippedReason = "uid_changed"
            return
        end
        local endIdx = math.min(#tasks, idx + 1)
        while idx <= endIdx do
            local fn = tasks[idx]
            idx = idx + 1
            if fn then
                local okTask, errTask = pcall(fn)
                if not okTask then
                    st.errors[#st.errors + 1] = "slice:" .. tostring(errTask)
                end
            end
        end
        if idx > #tasks then
            st.started = false
            st.done = true
            st.skippedReason = ""
            _G._hzPreloadDone[uid] = role
            return
        end
        tm:DelayInvoke(runSlice, 0.06)
    end

    tm:DelayInvoke(runSlice, 0.06)
    return "WARMUP_SCHEDULED:" .. tostring(#tasks)
end

-- Schedule execution on Unity's native main-thread tick (10ms) outside Frida's NativeFunction SEH frame
local _FORCE_FULL_LOAD = __FORCE_FULL_LOAD_FLAG__
TimerManager:GetInstance():DelayInvoke(function()
    if _FORCE_FULL_LOAD and _G.TriggerFullMapLoad then
        local ok, res = pcall(_G.TriggerFullMapLoad, true)
        _G._LastMasterStatus = tostring(ok) .. ": " .. tostring(res)
    else
        if _G.StartBackgroundWorldPreloader then pcall(_G.StartBackgroundWorldPreloader, false) end
        local ok, res = pcall(_G.ApplyLastZWorldMaster)
        _G._LastMasterStatus = tostring(ok) .. ": " .. tostring(res)
    end
end, 0.01)

-- Post-login automatic R3 read-only preload trigger (staggered retries if UI/login is still completing)
do
    local tmPre = TimerManager:GetInstance()
    local autoTries = 0
    local autoToken = (_G._hzAutoPreloadToken or 0) + 1
    _G._hzAutoPreloadToken = autoToken
    local function tryAutoPreload()
        if _G._hzAutoPreloadToken ~= autoToken then return end
        local ok, res = pcall(_G.WarmReadOnlyEngineCaches, { role = "main" })
        if ok and res == "ALREADY_DONE" then
            return
        end
        if not ok or res ~= "IN_PROGRESS" then
            autoTries = autoTries + 1
        end
        if autoTries < 15 then
            tmPre:DelayInvoke(tryAutoPreload, 2.5)
        end
    end
    tmPre:DelayInvoke(tryAutoPreload, 1.0)
end

_G._MasterAppliedForThisWorldSession = true
_G._MasterReady = true
_G._MasterPatchVersion = "v8.6"

return _FORCE_FULL_LOAD and "SUCCESS_FULL_MAP_LOAD_SCHEDULED_V8" or "SUCCESS_SCHEDULED_MAIN_THREAD_V8"
"""

PRELOAD_TRIGGER_LUA = r"""
if _G.WarmReadOnlyEngineCaches then
    return _G.WarmReadOnlyEngineCaches({ role = "__ROLE__" })
end
if _G._FarmEcoMode then
    return "SKIPPED:farm_eco_mode"
end
return "PRELOAD_HOOK_NOT_INSTALLED"
"""

def _build_frida_js(force_full_map_load=False):
    payload = MASTER_LUA_CODE.replace("__FORCE_FULL_LOAD_FLAG__", "true" if force_full_map_load else "false")
    return r"""
const mod = Process.getModuleByName('xlua.dll');
const nf = (name, ret, args) => new NativeFunction(mod.getExportByName(name), ret, args);
const top = nf('lua_gettop', 'int', ['pointer']);
const settop = nf('lua_settop', 'void', ['pointer', 'int']);
const loadstring = nf('luaL_loadstring', 'int', ['pointer', 'pointer']);
const pcall = nf('lua_pcall', 'int', ['pointer', 'int', 'int', 'int']);
const str = nf('lua_tolstring', 'pointer', ['pointer', 'int', 'pointer']);
const length = Memory.alloc(8);

function getString(L, index) {
    const p = str(L, index, length);
    const sz = Number(length.readU64());
    return sz === 0 ? '' : p.readUtf8String(sz);
}

const luaPayload = %s;

let done = false;
Interceptor.attach(mod.getExportByName('lua_pcallk'), {
    onEnter(args) {
        if (done) return;
        done = true;
        const L = args[0];
        const saved = top(L);
        try {
            const s = Memory.allocUtf8String(luaPayload);
            const loadErr = loadstring(L, s);
            if (loadErr === 0) {
                if (pcall(L, 0, 1, 0) === 0) {
                    const ret = getString(L, -1);
                    send({ type: 'result', data: ret });
                } else {
                    const err = getString(L, -1);
                    send({ type: 'error', data: err });
                }
            } else {
                const syntaxErr = getString(L, -1);
                send({ type: 'error', data: 'Syntax error: ' + syntaxErr });
            }
        } catch(e) {
            send({ type: 'error', data: e.toString() });
        } finally {
            settop(L, saved);
        }
    }
});
""" % json.dumps(payload)

FRIDA_JS = _build_frida_js(False)

_CLIENT_DISCOVERY_MOD = None

def _load_client_discovery():
    global _CLIENT_DISCOVERY_MOD
    if _CLIENT_DISCOVERY_MOD is not None:
        return _CLIENT_DISCOVERY_MOD
    disc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "client discovery.py")
    if os.path.exists(disc):
        spec = importlib.util.spec_from_file_location("client_discovery", disc)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _CLIENT_DISCOVERY_MOD = mod
            return mod
    return None

def _resolve_target(explicit_pid=None):
    if explicit_pid is not None:
        return int(explicit_pid)
    env_pid = os.environ.get("LASTZ_TARGET_PID", "").strip()
    if env_pid.isdigit():
        return int(env_pid)
    try:
        mod = _load_client_discovery()
        if mod is not None:
            resolved = mod.resolve_target_pid()
            if resolved:
                return resolved
    except Exception:
        pass
    return None


def resolve_runtime_cache_dir():
    env_data_dir = os.environ.get("HEINZ_DATA_DIR", "").strip()
    if env_data_dir:
        return os.path.abspath(os.path.join(env_data_dir, "cache"))
    return os.path.abspath(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "cache")
    )


def build_master_lua_payload(force_full_map_load=False, cache_dir=None):
    body = MASTER_LUA_CODE.replace("__FORCE_FULL_LOAD_FLAG__", "true" if force_full_map_load else "false")
    if cache_dir:
        norm_dir = str(cache_dir).replace("\\", "/").rstrip("/")
        if norm_dir:
            return f"_G._MasterCacheDirOverride = {json.dumps(norm_dir)}\n" + body
    return body


def main(pid=None, full_map_load=False):
    target_pid = _resolve_target(pid)
    if not target_pid:
        print("[-] No running Last Z client found")
        return False
    cache_dir = ""
    try:
        cache_dir = resolve_runtime_cache_dir()
        os.makedirs(cache_dir, exist_ok=True)
    except Exception:
        pass

    try:
        import psutil
        psutil.Process(target_pid).nice(psutil.HIGH_PRIORITY_CLASS)
    except Exception:
        pass

    cd = _load_client_discovery()
    if cd is None:
        print("[-] Could not load client discovery module")
        return False
    if hasattr(cd, "_xlua_loaded") and not cd._xlua_loaded(int(target_pid)):
        print("[-] Target client is still booting (xlua.dll not loaded)")
        return False

    payload = build_master_lua_payload(force_full_map_load=full_map_load, cache_dir=cache_dir)
    ok, res = cd.frida_eval_lua(int(target_pid), payload, timeout=10.0, retries=2)
    if ok:
        print(f"[+] Result: {res}")
        return True
    print(f"[-] Error: {res}")
    return False

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Apply hardware FPS and world map optimizations to a Last Z client.")
    parser.add_argument("--pid", type=int, default=None, help="Target process PID")
    parser.add_argument("--full-map-load", action="store_true", help="Force-trigger an immediate full 1000x1000 world map sweep & build")
    args = parser.parse_args()
    ok = main(pid=args.pid, full_map_load=args.full_map_load)
    sys.exit(0 if ok else 1)
