import glob
import importlib.util
import json
import os
import sys
import time

if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

LUA_REQUEST = r"""
if not SFSNetwork or not MsgDefines then
    return "[-] SFSNetwork or MsgDefines not found"
end

if MsgDefines.AllianceCompeteRankList then
    pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceCompeteRankList, 0) end)
    pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceCompeteRankList, 1) end)
    pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceCompeteRankList, 2) end)
    pcall(function() SFSNetwork.SendMessage(MsgDefines.AllianceCompeteRankList, 3) end)
end
if MsgDefines.GetArenaInfo then
    pcall(function() SFSNetwork.SendMessage(MsgDefines.GetArenaInfo) end)
end
if MsgDefines.GetCrossArenaInfo then
    pcall(function() SFSNetwork.SendMessage(MsgDefines.GetCrossArenaInfo) end)
end
if MsgDefines.AlArenaPower then
    pcall(function() SFSNetwork.SendMessage(MsgDefines.AlArenaPower) end)
end

return "[+] Sent VS Duel + Arena ranking requests"
"""

LUA_EXTRACT = r"""
local dc = DataCenter
local acm = dc and dc.AllianceCompeteDataManager
if not acm then return "{}" end

local function safe_call(fn, fallback)
    local ok, res = pcall(fn)
    if ok and res ~= nil then return res end
    return fallback
end

local function serializeVal(v, depth)
    depth = depth or 0
    if depth > 6 then return "null" end
    local t = type(v)
    if t == "number" then
        if v ~= v or v == math.huge or v == -math.huge then return "0" end
        return tostring(v)
    elseif t == "boolean" then
        return tostring(v)
    elseif t == "string" then
        local s = v:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('\n', '\\n'):gsub('\r', '\\r'):gsub('\t', '\\t')
        return '"' .. s .. '"'
    elseif t == "table" then
        local isArr = true
        local maxI = 0
        local count = 0
        for k, _ in pairs(v) do
            count = count + 1
            if type(k) ~= "number" or k <= 0 or math.floor(k) ~= k then
                isArr = false
            elseif k > maxI then
                maxI = k
            end
        end
        if count == 0 then return "[]" end
        if isArr and maxI == count then
            local items = {}
            for i = 1, count do
                table.insert(items, serializeVal(v[i], depth + 1))
            end
            return "[" .. table.concat(items, ",") .. "]"
        else
            local entries = {}
            for k, val in pairs(v) do
                if type(val) ~= "function" and type(val) ~= "userdata" then
                    table.insert(entries, string.format('"%s":%s', tostring(k), serializeVal(val, depth + 1)))
                end
            end
            return "{" .. table.concat(entries, ",") .. "}"
        end
    else
        return "null"
    end
end

-- Extract all history days robustly (handles GetRankList(3), rankMap, historyRankList, or per-day rank indices)
local histData = safe_call(function() return acm:GetRankList(3) end, nil)
if (not histData) or (type(histData) == "table" and next(histData) == nil) then
    histData = acm.historyRankList or acm.historyRank or acm.dayRankMap or {}
end

-- Build live player metadata lookup from Alliance members + Local Arena + Cross Arena
local playerMeta = {}
local function ensureMeta(uid)
    local u = tostring(uid or "")
    if u == "" or u == "0" then return nil end
    if not playerMeta[u] then
        playerMeta[u] = { uid = u, power = 0, arenaPower = 0, crossArenaPower = 0, hqLevel = 0, allianceRank = 0, kills = 0, name = "", abbr = "" }
    end
    return playerMeta[u]
end

pcall(function()
    local am = dc.AllianceDataManager or dc.AllianceManager
    if type(am) == "table" then
        for k, tbl in pairs(am) do
            if type(tbl) == "table" and tostring(k):lower():find("member") then
                for _, m in pairs(tbl) do
                    if type(m) == "table" and m.uid then
                        local rec = ensureMeta(m.uid)
                        if rec then
                            local pw = tonumber(m.power or 0) or 0
                            local ap = tonumber(m.arenaPower or 0) or 0
                            local hq = tonumber(m.mainCityLv or m.cityLevel or m.hqLevel or m.level or 0) or 0
                            local rk = tonumber(m.rank or 0) or 0
                            local kl = tonumber(m.armyKill or m.kill or 0) or 0
                            if pw > rec.power then rec.power = pw end
                            if ap > rec.arenaPower then rec.arenaPower = ap end
                            if hq > rec.hqLevel then rec.hqLevel = hq end
                            if rk > rec.allianceRank then rec.allianceRank = rk end
                            if kl > rec.kills then rec.kills = kl end
                            if m.name and tostring(m.name) ~= "" then rec.name = tostring(m.name) end
                        end
                    end
                end
            end
        end
    end
end)

local function ingestArena(mgr, isCross)
    if type(mgr) ~= "table" then return end
    for _, lk in ipairs({ "rankList", "challengeList", "opponents", "targetList" }) do
        local tbl = mgr[lk]
        if type(tbl) == "table" then
            for _, row in pairs(tbl) do
                if type(row) == "table" and row.uid then
                    local rec = ensureMeta(row.uid)
                    if rec then
                        local pw = tonumber(row.power or 0) or 0
                        if isCross then
                            if pw > rec.crossArenaPower then rec.crossArenaPower = pw end
                        else
                            if pw > rec.arenaPower then rec.arenaPower = pw end
                        end
                        if row.name and tostring(row.name) ~= "" and rec.name == "" then rec.name = tostring(row.name) end
                        if row.abbr and tostring(row.abbr) ~= "" then rec.abbr = tostring(row.abbr) end
                    end
                end
            end
        end
    end
end
pcall(ingestArena, dc.ArenaManager, false)
pcall(ingestArena, dc.CrossArenaManager, true)

local data = {
    isOpen = safe_call(function() return acm:CheckIfAllianceCompeteOpen() end, false),
    isInCompete = safe_call(function() return acm:CheckIfIsInCompete() end, false),
    fightServerId = safe_call(function() return acm:GetFightServerId() end, 0),
    fightAllianceId = safe_call(function() return acm:GetFightAllianceId() end, ""),
    rushDataDay = safe_call(function() return acm:GetRushDataDay() end, 0),
    dayRank = safe_call(function() return acm:GetRankList(0) end, {}) or {},
    weekRank = safe_call(function() return acm:GetRankList(1) end, {}) or {},
    extraRank = safe_call(function() return acm:GetRankList(2) end, {}) or {},
    historyRank = histData or {},
    playerMeta = playerMeta,
}

return serializeVal(data, 0)
"""


def _load_client_discovery():
    cd_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "client discovery.py")
    if os.path.exists(cd_path):
        spec = importlib.util.spec_from_file_location("client_discovery", cd_path)
        if spec and spec.loader:
            cd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cd)
            return cd
    return None


def _load_disk_player_meta(data_dir: str) -> dict[str, dict]:
    """Load fallback Power / Arena Power / HQ Level metadata from local roster & live_arena_intel caches."""
    meta: dict[str, dict] = {}

    def _merge(uid: str, **vals):
        u = str(uid or "").strip()
        if not u or u == "0":
            return
        rec = meta.setdefault(u, {"power": 0, "arenaPower": 0, "crossArenaPower": 0, "hqLevel": 0, "allianceRank": 0, "kills": 0})
        for k, v in vals.items():
            iv = int(v or 0)
            if iv > int(rec.get(k) or 0):
                rec[k] = iv

    intel_path = os.path.join(data_dir, "json cache", "live_arena_intel.json")
    if os.path.isfile(intel_path):
        try:
            ldata = json.load(open(intel_path, "r", encoding="utf-8"))
            for puid, prec in (ldata.get("players") or {}).items():
                if isinstance(prec, dict):
                    _merge(
                        prec.get("uid") or puid,
                        power=prec.get("total_power"),
                        arenaPower=prec.get("arena_power"),
                        crossArenaPower=prec.get("cross_arena_power"),
                    )
        except Exception:
            pass

    pattern = os.path.join(data_dir, "json cache", "bracket data", "state_*", "top10_alliance_rosters.json")
    for rp in sorted(glob.glob(pattern)):
        try:
            rosters = json.load(open(rp, "r", encoding="utf-8"))
            if not isinstance(rosters, list):
                continue
            for al in rosters:
                for m in (al.get("members") or []) if isinstance(al, dict) else []:
                    if isinstance(m, dict) and m.get("uid"):
                        _merge(
                            m.get("uid"),
                            power=m.get("power"),
                            arenaPower=m.get("arenaPower"),
                            hqLevel=m.get("mainCityLv") or m.get("cityLevel") or m.get("level"),
                            allianceRank=m.get("rank"),
                            kills=m.get("armyKill") or m.get("kill"),
                        )
        except Exception:
            continue
    return meta


def _normalize_rank_rows(raw) -> list[dict]:
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        # Lua table with numeric string keys
        items = []
        for k, v in raw.items():
            if isinstance(v, dict):
                items.append((str(k), v))
        items.sort(key=lambda pair: int(pair[0]) if pair[0].isdigit() else 999999)
        return [v for _, v in items]
    return []


def _extract_history_days(hist) -> list[tuple[str, list[dict]]]:
    days: list[tuple[str, list[dict]]] = []
    if isinstance(hist, dict):
        for k in sorted(hist.keys(), key=lambda x: int(x) if str(x).isdigit() else 999):
            rows = _normalize_rank_rows(hist.get(k))
            if rows:
                days.append((str(k), rows))
    elif isinstance(hist, list):
        for idx, item in enumerate(hist, start=1):
            rows = _normalize_rank_rows(item)
            if rows:
                days.append((str(idx), rows))
    return days


def main():
    cd = _load_client_discovery()
    target_pid = cd.resolve_target_pid() if (cd and hasattr(cd, "resolve_target_pid")) else None
    if not target_pid:
        print("[-] No running Last Z client found (set LASTZ_TARGET_PID or pass --pid)")
        return

    print(f"[+] Requesting latest VS Duel + Arena ranking packets (PID {target_pid})...")
    ok_req, req_msg = cd.frida_eval_lua(int(target_pid), LUA_REQUEST, timeout=8.0, retries=1)
    if not ok_req:
        print(f"[-] Request failed: {req_msg}")
        return

    time.sleep(2.0)

    print("[+] Extracting VS Duel + Arena Power data from memory...")
    ok_ext, raw_json = cd.frida_eval_lua(int(target_pid), LUA_EXTRACT, timeout=12.0, retries=1)
    if not ok_ext:
        print(f"[-] Extraction failed: {raw_json}")
        return

    data = json.loads(raw_json or "{}")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(base_dir, ".."))
    data_dir = os.environ.get("HEINZ_DATA_DIR", "").strip() or os.path.join(repo_root, "data")
    cache_dir = os.path.join(data_dir, "json cache")
    os.makedirs(cache_dir, exist_ok=True)

    # Merge live playerMeta with disk roster & live_arena_intel fallback
    merged_meta = _load_disk_player_meta(data_dir)
    for uid, mrec in (data.get("playerMeta") or {}).items():
        if not isinstance(mrec, dict):
            continue
        u = str(mrec.get("uid") or uid or "").strip()
        if not u:
            continue
        dst = merged_meta.setdefault(u, {"power": 0, "arenaPower": 0, "crossArenaPower": 0, "hqLevel": 0, "allianceRank": 0, "kills": 0})
        for k in ("power", "arenaPower", "crossArenaPower", "hqLevel", "allianceRank", "kills"):
            iv = int(mrec.get(k) or 0)
            if iv > int(dst.get(k) or 0):
                dst[k] = iv
    data["playerMetaMerged"] = merged_meta

    json_path = os.path.join(cache_dir, "vs_duel_rankings.json")
    tmp_json_path = f"{json_path}.{os.getpid()}.tmp"
    with open(tmp_json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_json_path, json_path)
    print(f"[+] Saved raw JSON to: {json_path}")

    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    border_side = Side(border_style="thin", color="D9D9D9")
    thin_border = Border(left=border_side, right=border_side, top=border_side, bottom=border_side)
    center_align = Alignment(horizontal="center", vertical="center")
    right_align = Alignment(horizontal="right", vertical="center")
    left_align = Alignment(horizontal="left", vertical="center")

    def _meta_for_row(r: dict) -> dict:
        uid = str(r.get("uid", "") or "").strip()
        m = merged_meta.get(uid) or {}
        power = int(r.get("power") or m.get("power") or 0)
        arena = int(r.get("arenaPower") or m.get("arenaPower") or 0)
        cross_arena = int(r.get("crossArenaPower") or m.get("crossArenaPower") or 0)
        hq = int(r.get("mainCityLv") or r.get("hqLevel") or m.get("hqLevel") or 0)
        al_rank = int(r.get("allianceRank") or m.get("allianceRank") or 0)
        kills = int(r.get("armyKill") or m.get("kills") or 0)
        return {
            "power": power,
            "arena": arena,
            "cross_arena": cross_arena,
            "hq": hq,
            "al_rank": al_rank,
            "kills": kills,
        }

    def populate_sheet(ws, title, rows):
        ws.views.sheetView[0].showGridLines = True
        ws.title = title[:31]

        headers = [
            "Rank",
            "Player Name",
            "Alliance Tag",
            "HQ Level",
            "Total Power",
            "Arena Power",
            "Cross Arena Power",
            "Score",
            "Score (Formatted)",
            "UID",
            "Alliance ID",
        ]
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center_align

        for r_idx, r in enumerate(rows, start=1):
            name = str(r.get("name", "Unknown"))
            abbr = str(r.get("abbr", r.get("alName", "")))
            score = int(r.get("score", 0) or 0)
            uid = str(r.get("uid", ""))
            aid = str(r.get("aid", ""))
            score_fmt = f"{score:,}"
            m = _meta_for_row(r)

            row_data = [
                r_idx,
                name,
                abbr,
                m["hq"] if m["hq"] > 0 else "",
                m["power"] if m["power"] > 0 else "",
                m["arena"] if m["arena"] > 0 else "",
                m["cross_arena"] if m["cross_arena"] > 0 else "",
                score,
                score_fmt,
                uid,
                aid,
            ]
            ws.append(row_data)

            curr_row = r_idx + 1
            for col_idx in range(1, len(row_data) + 1):
                c = ws.cell(row=curr_row, column=col_idx)
                c.border = thin_border
                if col_idx in (1, 3, 4):
                    c.alignment = center_align
                elif col_idx in (5, 6, 7, 8, 9):
                    c.alignment = right_align
                    if col_idx in (5, 6, 7, 8) and isinstance(c.value, int):
                        c.number_format = "#,##0"
                else:
                    c.alignment = left_align

        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    day_rows = _normalize_rank_rows(data.get("dayRank"))
    week_rows = _normalize_rank_rows(data.get("weekRank"))
    hist_days = _extract_history_days(data.get("historyRank"))

    # Master combined Summary & Daily Breakdown sheet
    summary_by_uid: dict[str, dict] = {}
    def _touch(r: dict):
        uid = str(r.get("uid", "") or "").strip() or str(r.get("name", "Unknown"))
        rec = summary_by_uid.setdefault(uid, {
            "uid": str(r.get("uid", "") or ""),
            "name": str(r.get("name", "Unknown")),
            "abbr": str(r.get("abbr", r.get("alName", ""))),
            "aid": str(r.get("aid", "")),
            "today": 0,
            "week": 0,
            "days": {},
            "meta": _meta_for_row(r),
        })
        if r.get("name"):
            rec["name"] = str(r.get("name"))
        if r.get("abbr") or r.get("alName"):
            rec["abbr"] = str(r.get("abbr", r.get("alName", "")))
        return rec

    for r in week_rows:
        _touch(r)["week"] = int(r.get("score", 0) or 0)
    for r in day_rows:
        _touch(r)["today"] = int(r.get("score", 0) or 0)
    for dk, drows in hist_days:
        for r in drows:
            _touch(r)["days"][dk] = int(r.get("score", 0) or 0)

    ws_sum = wb.create_sheet(title="Summary & Arena Power")
    ws_sum.views.sheetView[0].showGridLines = True
    day_keys = [dk for dk, _ in hist_days]
    sum_headers = [
        "Rank",
        "Player Name",
        "Alliance Tag",
        "HQ Level",
        "Alliance Rank",
        "Total Power",
        "Arena Power",
        "Cross Arena Power",
        "Today Score",
        "Weekly Total",
        *[f"Day {dk}" for dk in day_keys],
        "UID",
    ]
    ws_sum.append(sum_headers)
    for ci in range(1, len(sum_headers) + 1):
        c = ws_sum.cell(row=1, column=ci)
        c.font = header_font
        c.fill = header_fill
        c.alignment = center_align

    ranked_sum = sorted(summary_by_uid.values(), key=lambda x: (-x["week"], -x["today"], -x["meta"]["arena"]))
    for r_idx, rec in enumerate(ranked_sum, start=1):
        m = rec["meta"]
        rk_str = f"R{m['al_rank']}" if m["al_rank"] > 0 else ""
        row_data = [
            r_idx,
            rec["name"],
            rec["abbr"],
            m["hq"] if m["hq"] > 0 else "",
            rk_str,
            m["power"] if m["power"] > 0 else "",
            m["arena"] if m["arena"] > 0 else "",
            m["cross_arena"] if m["cross_arena"] > 0 else "",
            rec["today"],
            rec["week"],
            *[rec["days"].get(dk, 0) for dk in day_keys],
            rec["uid"],
        ]
        ws_sum.append(row_data)
        curr_row = r_idx + 1
        for ci in range(1, len(row_data) + 1):
            c = ws_sum.cell(row=curr_row, column=ci)
            c.border = thin_border
            if ci in (1, 3, 4, 5):
                c.alignment = center_align
            elif 6 <= ci <= (10 + len(day_keys)):
                c.alignment = right_align
                if isinstance(c.value, int):
                    c.number_format = "#,##0"
            else:
                c.alignment = left_align
    for col in ws_sum.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws_sum.column_dimensions[get_column_letter(col[0].column)].width = max(max_len + 4, 12)

    ws_day = wb.create_sheet(title="Today's Duel Rankings")
    populate_sheet(ws_day, "Today's Duel Rankings", day_rows)

    ws_week = wb.create_sheet(title="Weekly Duel Totals")
    populate_sheet(ws_week, "Weekly Duel Totals", week_rows)

    for day_k, day_list in hist_days:
        ws_h = wb.create_sheet(title=f"Day {day_k} History")
        populate_sheet(ws_h, f"Day {day_k} History", day_list)

    excel_path = os.path.join(data_dir, "vs duel rankings.xlsx")
    wb.save(excel_path)
    arena_matched = sum(1 for rec in ranked_sum if rec["meta"]["arena"] > 0 or rec["meta"]["cross_arena"] > 0)
    print(f"[+] Successfully exported {len(day_rows)} daily rows, {len(week_rows)} weekly rows, {len(hist_days)} history day(s), and {arena_matched} Arena Power matches to:")
    print(f"    {excel_path}")

    print("\n--- TOP 10 TODAY'S DUEL RANKINGS ---")
    for i, r in enumerate(day_rows[:10], 1):
        m = _meta_for_row(r)
        ap_s = f"{m['arena']:,}" if m["arena"] > 0 else "--"
        print(f"#{i:2d} | {r.get('name')} [{r.get('abbr', '')}] | Score: {int(r.get('score', 0) or 0):,} | Arena Power: {ap_s} | UID: {r.get('uid')}")


if __name__ == "__main__":
    main()
