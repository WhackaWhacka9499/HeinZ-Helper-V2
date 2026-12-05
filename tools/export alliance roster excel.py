import json
import os
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

def build_roster_excel():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(base_dir, ".."))
    scratch_dir = r"data/cache"
    data_dir = os.environ.get("HEINZ_DATA_DIR", "").strip() or os.path.join(repo_root, "data")
    os.makedirs(data_dir, exist_ok=True)
    candidates = [
        os.path.join(data_dir, "json cache", "vs33_alliance_roster.json"),
        os.path.join(data_dir, "vs33_alliance_roster.json"),
        os.path.join(base_dir, "vs33_alliance_roster.json"),
        os.path.join(scratch_dir, "vs33_alliance_roster.json"),
    ]
    json_path = next((p for p in candidates if os.path.exists(p)), candidates[0])
    out_xlsx = os.path.join(data_dir, "vs33 alliance roster.xlsx")

    if not os.path.exists(json_path):
        print(f"[-] Roster JSON not found at {json_path}")
        return False

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Enrich Arena Power from live_arena_intel.json cache when available
    live_arena_map = {}
    for intel_p in (
        os.path.join(data_dir, "cache", "live_arena_intel.json"),
        os.path.join(data_dir, "json cache", "live_arena_intel.json"),
    ):
        if os.path.isfile(intel_p):
            try:
                ldata = json.load(open(intel_p, "r", encoding="utf-8"))
                for puid, prec in (ldata.get("players") or {}).items():
                    if isinstance(prec, dict):
                        u = str(prec.get("uid") or puid or "").strip()
                        if u:
                            cur = live_arena_map.setdefault(u, {"ap": 0, "cap": 0})
                            cur["ap"] = max(cur["ap"], int(prec.get("arena_power") or 0))
                            cur["cap"] = max(cur["cap"], int(prec.get("cross_arena_power") or 0))
            except Exception:
                pass

    alliance = data.get("alliance", {})
    members = data.get("members", [])
    members.sort(key=lambda m: m.get("power") or 0, reverse=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    abbr = str(alliance.get('abbr', 'VS33')).replace('[', '').replace(']', '')
    ws.title = f"{abbr} Alliance Roster"
    ws.views.sheetView[0].showGridLines = True

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    border_side = Side(border_style="thin", color="D9D9D9")
    thin_border = Border(left=border_side, right=border_side, top=border_side, bottom=border_side)
    center_align = Alignment(horizontal="center", vertical="center")
    right_align = Alignment(horizontal="right", vertical="center")
    left_align = Alignment(horizontal="left", vertical="center")

    cols = ["#", "Rank", "HQ Level", "Player Name", "Total Power", "Arena Power", "Arena Source", "Kills", "Online", "Server", "Player UID"]
    ws.append(cols)

    for col_idx in range(1, len(cols) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = header_fill
        c.alignment = center_align

    for idx, m in enumerate(members, start=1):
        rank_str = f"R{m.get('rank')}" if m.get('rank') else "R?"
        hq = int(m.get("mainCityLv") or 0) or None
        name = str(m.get("name", ""))
        power = int(m.get("power") or 0)
        uid = str(m.get("uid", ""))
        lm = live_arena_map.get(uid) or {}
        arena_exact = max(int(m.get("arenaPower") or 0), int(lm.get("ap") or 0))
        cross_ap = int(lm.get("cap") or 0)
        if arena_exact > 0:
            arena_disp, arena_src = arena_exact, "Live Arena"
        elif cross_ap > 0:
            arena_disp, arena_src = int(round(cross_ap / 3.0)), "3v3/3 Est."
        elif power > 0:
            arena_disp, arena_src = int(round(power * 0.45)), "~45% Power Est."
        else:
            arena_disp, arena_src = None, ""
        kills = int(m.get("armyKill") or 0)
        online = "Online" if m.get("online") else "Offline"
        server_raw = m.get("curServerId", "")
        server = int(server_raw) if str(server_raw).isdigit() else str(server_raw or "")

        row_vals = [idx, rank_str, hq, name, power if power > 0 else None, arena_disp, arena_src, kills, online, server, uid]
        ws.append(row_vals)

        cur_row = idx + 1
        for col_idx in range(1, len(row_vals) + 1):
            cell = ws.cell(row=cur_row, column=col_idx)
            cell.border = thin_border
            if col_idx in (1, 2, 3, 7, 9, 10):
                cell.alignment = center_align
                if col_idx in (1, 3, 10) and isinstance(cell.value, int):
                    cell.number_format = "#,##0" if col_idx == 1 else "0"
            elif col_idx in (5, 6, 8):
                cell.alignment = right_align
                if isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0"
            else:
                cell.alignment = left_align

    ws.freeze_panes = "A2"
    if members:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{len(members) + 1}"

    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    wb.save(out_xlsx)
    print(f"[+] Successfully exported {len(members)} alliance members to:")
    print(f"    {out_xlsx}")
    return True

if __name__ == "__main__":
    build_roster_excel()
