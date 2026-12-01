import argparse
import importlib.util
import os
import sys

tools_dir = os.path.dirname(os.path.abspath(__file__))
if tools_dir not in sys.path:
    sys.path.insert(0, tools_dir)

spec = importlib.util.spec_from_file_location("cd", os.path.join(tools_dir, "client discovery.py"))
cd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cd)


def build_jump_lua(x: int, y: int, srv_id: int = 0) -> str:
    """Build XLua payload for jumping the in-game world camera safely across same or cross-server targets."""
    return f"""
    local tx = {int(x)}
    local ty = {int(y)}
    local srv = {int(srv_id)}
    local targetSid = (srv > 0) and srv or nil

    if SceneManager and SceneManager.IsInWorld and not SceneManager:IsInWorld() then
        local inPve = (LWBattleManager and LWBattleManager.isInBattle) or false
        if not inPve and type(SceneManager.ChangeToWorld) == "function" then
            pcall(SceneManager.ChangeToWorld)
        end
    end

    local worldType = ForceChangeScene and ForceChangeScene.World or nil
    local worldPos = nil

    local function _is_valid_world_pos(v)
        if v == nil then return false end
        local okV, vx, vy, vz = pcall(function() return v.x, v.y, v.z end)
        if not okV then return false end
        vx = tonumber(vx) or 0
        vz = tonumber(vz) or 0
        return (vx ~= 0 or vz ~= 0)
    end

    -- 1. Official Last Z tile-to-3D-world converters (X-Z ground plane, NOT raw (tx, ty, 0) which slams camera to map edge)
    if SceneUtils then
        if not worldPos and type(SceneUtils.TileXYToWorld) == "function" then
            local okW, wp = pcall(SceneUtils.TileXYToWorld, tx, ty, worldType)
            if okW and _is_valid_world_pos(wp) then worldPos = wp end
        end
        if not worldPos and type(SceneUtils.TileXYToIndex) == "function" and type(SceneUtils.TileIndexToWorld) == "function" then
            local okI, idx = pcall(SceneUtils.TileXYToIndex, tx, ty, worldType)
            if okI and tonumber(idx) and tonumber(idx) > 0 then
                local okW, wp = pcall(SceneUtils.TileIndexToWorld, idx, worldType)
                if okW and _is_valid_world_pos(wp) then worldPos = wp end
            end
        end
    end
    if not worldPos and TileCoordWorld then
        if type(TileCoordWorld.TileXYToWorld) == "function" then
            local okW, wp = pcall(TileCoordWorld.TileXYToWorld, tx, ty)
            if okW and _is_valid_world_pos(wp) then worldPos = wp end
        end
        if not worldPos and type(TileCoordWorld.TileXYToIndex) == "function" and type(TileCoordWorld.TileIndexToWorld) == "function" then
            local okI, idx = pcall(TileCoordWorld.TileXYToIndex, tx, ty)
            if okI and tonumber(idx) and tonumber(idx) > 0 then
                local okW, wp = pcall(TileCoordWorld.TileIndexToWorld, idx)
                if okW and _is_valid_world_pos(wp) then worldPos = wp end
            end
        end
    end
    if not worldPos then
        local w0 = SceneManager and SceneManager.World
        if w0 and type(w0.TileXYToWorld) == "function" then
            local okW, wp = pcall(function() return w0:TileXYToWorld(tx, ty) end)
            if okW and _is_valid_world_pos(wp) then worldPos = wp end
        end
    end

    local pos = worldPos
    if not pos then
        if Vector3 and type(Vector3.New) == "function" then
            pos = Vector3.New(tx, ty, 0)
        elseif CS and CS.UnityEngine and CS.UnityEngine.Vector3 then
            pos = CS.UnityEngine.Vector3(tx, ty, 0)
        elseif Vector2 and type(Vector2.New) == "function" then
            pos = Vector2.New(tx, ty)
        elseif CS and CS.UnityEngine and CS.UnityEngine.Vector2 then
            pos = CS.UnityEngine.Vector2(tx, ty)
        elseif UnityEngine and UnityEngine.Vector2 and type(UnityEngine.Vector2.New) == "function" then
            pos = UnityEngine.Vector2.New(tx, ty)
        else
            pos = {{ x = tx, y = ty, z = 0 }}
        end
    end

    local jumped = false
    if GoToUtil and type(GoToUtil.GotoWorldPos) == "function" then
        local okG = pcall(GoToUtil.GotoWorldPos, pos, true, nil, nil, targetSid)
        if okG then
            jumped = true
        end
    end

    local wpm = DataCenter and DataCenter.WorldPointManager
    local showSid = 0
    if wpm then
        if type(wpm.GetShowServerId) == "function" then
            local okS, s = pcall(wpm.GetShowServerId, wpm)
            if okS and tonumber(s) and tonumber(s) > 0 then
                showSid = tonumber(s)
            end
        end
        if showSid <= 0 then
            showSid = tonumber(wpm.aoiServerId or 0) or 0
        end
    end

    if not jumped and (targetSid == nil or showSid <= 0 or showSid == targetSid) then
        local w = SceneManager and SceneManager.World
        local lookTarget = worldPos or (w and w.TileXYToWorld and pcall(function() return w:TileXYToWorld(tx, ty) end) and w:TileXYToWorld(tx, ty)) or nil
        if w and lookTarget then
            if type(w.AutoLookat) == "function" then
                local okA = pcall(function() w:AutoLookat(lookTarget) end)
                if okA then jumped = true end
            end
            if not jumped and type(w.Lookat) == "function" then
                local okL = pcall(function() w:Lookat(lookTarget) end)
                if okL then jumped = true end
            end
        end
    end

    if wpm and type(wpm.DoSendViewRequest) == "function" then
        local postShowSid = 0
        if type(wpm.GetShowServerId) == "function" then
            local okS2, s2 = pcall(wpm.GetShowServerId, wpm)
            if okS2 and tonumber(s2) and tonumber(s2) > 0 then
                postShowSid = tonumber(s2)
            end
        end
        if postShowSid <= 0 then
            postShowSid = tonumber(wpm.aoiServerId or 0) or 0
        end
        -- Never inject foreign-server points onto a different shown server.
        if targetSid == nil or postShowSid <= 0 or postShowSid == targetSid then
            local reqSid = targetSid or (postShowSid > 0 and postShowSid or nil)
            pcall(function() wpm:DoSendViewRequest(tx, ty, 1, reqSid) end)
        end
    end

    return jumped and string.format("JUMP_OK: %d, %d (Server %d)", tx, ty, srv) or "JUMP_FAILED"
    """


def jump_camera(x: int, y: int, srv_id: int = 0, pid: int = None):
    target_pid = pid or cd.resolve_target_pid()
    if not target_pid:
        print("[-] Target game client not found")
        return False

    lua = build_jump_lua(x, y, srv_id)
    ok, res = cd.frida_eval_lua(target_pid, lua, timeout=6.0)
    print(res if ok else f"[-] Lua error: {res}")
    return ok and "JUMP_OK" in str(res)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("x", type=int)
    parser.add_argument("y", type=int)
    parser.add_argument("--server", type=int, default=0)
    parser.add_argument("--pid", type=int, default=None)
    args = parser.parse_args()
    jump_camera(args.x, args.y, args.server, args.pid)
