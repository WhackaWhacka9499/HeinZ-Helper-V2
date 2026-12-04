"""Live Last Z Chat Bridge (In-Game ChatManager2 <-> HeinZ Helper UI <-> CommunityZ Relay).

Strictly read/send through the live authenticated ChatService WebSocket inside Survival.exe
(Enhanced Mode only). Zero game credentials or session tokens ever leave the local PC.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import importlib.util
import io
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
VALID_CATEGORIES = ("alliance", "country", "lang", "r4r5", "cross", "group", "dm")
DEFAULT_RELAY_CHANNELS = ["alliance", "dm", "group"]
MAX_MESSAGE_CHARS = 500
MIN_SEND_INTERVAL_SEC = 1.5

_SEND_LOCK = threading.Lock()
_LAST_SEND_BY_PID: dict[int, float] = {}
_CD_MODULE: Any = None


def _get_data_cache_dir() -> Path:
    base = os.environ.get("HEINZ_DATA_DIR", "").strip()
    if base:
        p = Path(base) / "data" / "json cache"
    else:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            p = Path(local_app) / "HeinZ" / "data" / "json cache"
        else:
            p = REPO_ROOT / "data" / "json cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _config_path() -> Path:
    return _get_data_cache_dir() / "chat bridge config.json"


def load_chat_bridge_config() -> dict[str, Any]:
    cfg = {
        "enabled": False,
        "channels": list(DEFAULT_RELAY_CHANNELS),
        "poll_interval_sec": 2.5,
        "allow_web_send": True,
    }
    p = _config_path()
    try:
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg["enabled"] = bool(raw.get("enabled", False))
                ch = raw.get("channels")
                if isinstance(ch, list):
                    clean = [str(x).strip().lower() for x in ch if str(x).strip().lower() in VALID_CATEGORIES]
                    cfg["channels"] = clean or list(DEFAULT_RELAY_CHANNELS)
                try:
                    pi = float(raw.get("poll_interval_sec", 2.5))
                    cfg["poll_interval_sec"] = max(1.5, min(15.0, pi))
                except Exception:
                    pass
                cfg["allow_web_send"] = bool(raw.get("allow_web_send", True))
    except Exception:
        pass
    return cfg


def save_chat_bridge_config(
    *,
    enabled: bool | None = None,
    channels: list[str] | None = None,
    poll_interval_sec: float | None = None,
    allow_web_send: bool | None = None,
) -> dict[str, Any]:
    cfg = load_chat_bridge_config()
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    if channels is not None:
        clean = [str(x).strip().lower() for x in channels if str(x).strip().lower() in VALID_CATEGORIES]
        cfg["channels"] = clean
    if poll_interval_sec is not None:
        try:
            cfg["poll_interval_sec"] = max(1.5, min(15.0, float(poll_interval_sec)))
        except Exception:
            pass
    if allow_web_send is not None:
        cfg["allow_web_send"] = bool(allow_web_send)
    p = _config_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(cfg, indent=2) + "\n").encode("utf-8"))
    tmp.replace(p)
    return cfg


def _load_client_discovery() -> Any:
    global _CD_MODULE
    if _CD_MODULE is not None:
        return _CD_MODULE
    cd_path = Path(__file__).resolve().parent / "client discovery.py"
    spec = importlib.util.spec_from_file_location("heinz_chat_bridge_cd", str(cd_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load client discovery module from {cd_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _CD_MODULE = mod
    return mod


def sanitize_outbound_message(text: str) -> tuple[bool, str]:
    if not isinstance(text, str):
        return False, "Message must be a text string."
    # Strip ASCII control characters except single spaces and newlines collapsed to spaces
    cleaned = re.sub(r"[\r\n\t]+", " ", text)
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", cleaned).strip()
    if not cleaned:
        return False, "Message cannot be empty."
    if len(cleaned) > MAX_MESSAGE_CHARS:
        return False, f"Message exceeds {MAX_MESSAGE_CHARS} characters."
    return True, cleaned


_SPRITE_TAG_RE = re.compile(r'<sprite(?:\s+name)?\s*=\s*"?([0-9a-fA-F\-]{4,32})"?\s*/?>', re.IGNORECASE)
_TMP_TAG_RE = re.compile(r"</?(?:color|link|u|b|i|size|sprite|mark|align|indent|line-height|alpha|cspace|mspace|noparse|pos|space|voffset|width)(?:=[^>]*)?>", re.IGNORECASE)
_STICKER_RE = re.compile(r"<e:(\d+)(?:;(\d+))?/?>")
_COORD_TEXT_RE = re.compile(r"(?:State\s*(\d+)\s*)?X\s*:\s*(\d+)\s+Y\s*:\s*(\d+)", re.IGNORECASE)
_TRUCK_QUALITY_NAMES = {1: "D", 2: "C", 3: "B", 4: "A", 5: "S"}
_SHELTER_EMOJI_NAMES: dict[int, str] = {
    1: "You're in trouble",
    2: "Taunt",
    3: "Wink",
    4: "Joy Dice",
    5: "Give Gifts",
    6: "Angelina",
    7: "Like",
    101: "Wink",
    102: "Cheers",
    103: "Pathetic",
    104: "Oh My Love",
    105: "Bloom Boom",
    106: "Trick or Treat",
    107: "Merry Xmas",
    116: "Grimace",
    117: "Pyroclaw",
    118: "Goal",
    119: "Overjoyed",
    120: "Only You",
    121: "Clap",
    122: "Curious Glance",
    123: "Trickster",
}


def _decode_sprite_emoji(match: re.Match[str]) -> str:
    raw = match.group(1).strip()
    try:
        chars = [chr(int(part, 16)) for part in raw.split("-") if part]
        return "".join(chars)
    except Exception:
        return ""


def strip_unity_rich_tags(text: str) -> str:
    if not isinstance(text, str) or not text:
        return ""
    out = _SPRITE_TAG_RE.sub(_decode_sprite_emoji, text)
    out = _TMP_TAG_RE.sub("", out)
    return out.strip()


def _parse_chat_image_info(image_info: str, base_url: str) -> dict[str, Any] | None:
    raw = str(image_info or "").strip()
    if not raw or "|" not in raw:
        return None
    parts = raw.split("|")
    if len(parts) < 4:
        return None
    uri = parts[0].strip().lstrip("/")
    ext = parts[3].strip().lower() or "jpg"
    if not uri or ext not in ("jpg", "jpeg", "png", "webp", "gif"):
        ext = "jpg"
    base = str(base_url or "https://lm-s3.omnilojoapps.com/chat/").strip()
    if not base.startswith("https://"):
        base = "https://lm-s3.omnilojoapps.com/chat/"
    if not base.endswith("/"):
        base += "/"
    try:
        w = int(parts[1]) if len(parts) > 1 else 0
        h = int(parts[2]) if len(parts) > 2 else 0
    except Exception:
        w, h = 0, 0
    return {
        "url": f"{base}{uri}.{ext}",
        "thumbUrl": f"{base}{uri}_small.{ext}",
        "width": w,
        "height": h,
    }


def _format_power_short(val: Any) -> str:
    try:
        n = float(val)
    except Exception:
        return ""
    if n <= 0:
        return ""
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(int(n))


def enrich_chat_message(m: dict[str, Any]) -> dict[str, Any]:
    """Decode Unity TMP tags, stickers, recalled status, and attachmentId rich cards."""
    if not isinstance(m, dict):
        return m
    post = int(m.get("post") or 0)
    revert = int(m.get("revert") or 0)
    raw_msg = str(m.get("msg") or "")
    raw_display = str(m.get("displayMsg") or "")
    raw_trans = str(m.get("translatedMsg") or "")
    att_raw = str(m.get("attachmentId") or "").strip()
    image_info = str(m.get("imageInfo") or "").strip()
    img_base_url = str(m.get("imgBaseUrl") or "").strip()
    resolved_emoji = str(m.get("resolvedEmoji") or "").strip()

    sticker: dict[str, Any] | None = None
    sm = _STICKER_RE.search(raw_msg)
    if sm:
        eid = int(sm.group(1))
        eparam = int(sm.group(2)) if sm.group(2) else 0
        if eid in _SHELTER_EMOJI_NAMES:
            sname = _SHELTER_EMOJI_NAMES[eid]
            label = f"{sname} (Roll {eparam})" if (eid == 4 and eparam > 0) else sname
            sticker = {
                "id": eid,
                "param": eparam,
                "iconKey": f"chat_emoji_{eid}",
                "webIcon": f"/game-assets/icons/chat-emoji-{eid}.webp",
                "name": label,
            }
        elif resolved_emoji:
            raw_msg = _STICKER_RE.sub(resolved_emoji, raw_msg)
        else:
            raw_msg = _STICKER_RE.sub(f"[Sticker #{eid}]", raw_msg)

    chat_image = _parse_chat_image_info(image_info, img_base_url) if (post == 335 or image_info) else None

    clean_raw = strip_unity_rich_tags(raw_msg)
    clean_display = strip_unity_rich_tags(raw_display)
    clean_trans = strip_unity_rich_tags(raw_trans)

    att: dict[str, Any] = {}
    if att_raw.startswith("{") and att_raw.endswith("}"):
        try:
            parsed = json.loads(att_raw)
            if isinstance(parsed, dict):
                att = parsed
        except Exception:
            att = {}

    is_recalled = (revert > 0) or (post == 631)
    if is_recalled:
        visible_text = clean_display or f"{m.get('senderName') or 'Player'} recalled a message."
    elif sticker is not None:
        visible_text = sticker["name"]
    elif chat_image is not None:
        visible_text = "Shared Photo"
    elif clean_display and (clean_raw in ("", "?") or post != 0 or clean_raw.startswith("|")):
        visible_text = clean_display
    else:
        visible_text = clean_raw or clean_display

    coords: dict[str, int] | None = None
    try:
        ax = att.get("x")
        ay = att.get("y")
        asid = att.get("sid") or att.get("serverId") or att.get("server") or 0
        if ax is not None and ay is not None and (int(ax) > 0 or int(ay) > 0):
            coords = {"state": int(asid or 0), "x": int(ax), "y": int(ay)}
    except Exception:
        coords = None
    if coords is None:
        cm = _COORD_TEXT_RE.search(visible_text)
        if cm:
            coords = {
                "state": int(cm.group(1) or 0),
                "x": int(cm.group(2)),
                "y": int(cm.group(3)),
            }

    rich_card: dict[str, Any] | None = None
    if is_recalled:
        rich_card = {"kind": "recalled", "badge": "RECALLED", "iconKey": "", "title": visible_text, "subtitle": ""}
    elif sticker is not None or chat_image is not None:
        rich_card = None
    elif post == 604 or "trainUuid" in att or "truckCfgId" in att:
        q = int(att.get("quality") or 0)
        q_lbl = _TRUCK_QUALITY_NAMES.get(q, f"Q{q}" if q else "")
        pow_str = _format_power_short(att.get("power"))
        sub_parts = []
        if q_lbl:
            sub_parts.append(f"Tier {q_lbl}")
        if pow_str:
            sub_parts.append(f"Power {pow_str}")
        if coords:
            st_lbl = f"S{coords['state']} " if coords["state"] else ""
            sub_parts.append(f"{st_lbl}({coords['x']}, {coords['y']})")
        rich_card = {
            "kind": "truck",
            "badge": "TRUCK",
            "iconKey": "truck",
            "title": visible_text or "Shared Trade Truck",
            "subtitle": " | ".join(sub_parts),
        }
    elif post == 630 or "dispatchTaskId" in att or "dispatchTaskUuid" in att:
        lv = int(att.get("dispatchTaskLevel") or 0)
        sub_parts = []
        if lv > 0:
            sub_parts.append(f"Lv.{lv} Supplies")
        if coords:
            st_lbl = f"S{coords['state']} " if coords["state"] else ""
            sub_parts.append(f"{st_lbl}({coords['x']}, {coords['y']})")
        rich_card = {
            "kind": "bounty",
            "badge": "BOUNTY / SUPPLIES",
            "iconKey": "bounty",
            "title": visible_text or "Shared Supplies Task",
            "subtitle": " | ".join(sub_parts),
        }
    elif post == 13 or "sharePointType" in att or "cityLevel" in att:
        clv = int(att.get("cityLevel") or 0)
        sub_parts = []
        if clv > 0:
            sub_parts.append(f"HQ Lv.{clv}")
        if att.get("abbr"):
            sub_parts.append(f"[{att['abbr']}]")
        if coords:
            st_lbl = f"S{coords['state']} " if coords["state"] else ""
            sub_parts.append(f"{st_lbl}({coords['x']}, {coords['y']})")
        rich_card = {
            "kind": "location",
            "badge": "HQ LOCATION" if clv > 0 else "LOCATION",
            "iconKey": "hq" if clv > 0 else "teleport",
            "title": visible_text or "Shared Location",
            "subtitle": " | ".join(sub_parts),
        }
    elif post == 56:
        rdata = att.get("data") if isinstance(att.get("data"), dict) else {}
        left = str(rdata.get("leftName") or "").strip()
        target = str(rdata.get("targetName") or "").strip()
        sub_parts = []
        if left and target:
            sub_parts.append(f"{left} vs {target}")
        elif left or target:
            sub_parts.append(left or target)
        rally_info = m.get("rallyStatus") if isinstance(m.get("rallyStatus"), dict) else None
        rally_uuid = str(att.get("uuid") or (rally_info.get("uuid") if rally_info else "") or "").strip()
        rally_open = bool(rally_info and rally_info.get("open"))
        if rally_info and rally_open:
            rmem = int(rally_info.get("members") or 0)
            rmax = int(rally_info.get("max") or 0)
            sub_parts.append(f"Open ({rmem}/{rmax})" if rmax > 0 else "Open")
        elif rally_uuid:
            sub_parts.append("Ended")
        rich_card = {
            "kind": "rally",
            "badge": "RALLY OPEN" if rally_open else "RALLY",
            "iconKey": "alliance_team",
            "title": visible_text or "Shared Rally Invitation",
            "subtitle": " | ".join(sub_parts),
            "rallyUuid": rally_uuid,
            "rallyOpen": rally_open,
        }
    elif post == 330 or "mailType" in att:
        rich_card = {
            "kind": "report",
            "badge": "SCOUT / REPORT",
            "iconKey": "radar",
            "title": visible_text or "Shared Report",
            "subtitle": "",
        }
    elif post == 614 or "monsterId" in att:
        sid = int(att.get("serverId") or att.get("server") or 0)
        rich_card = {
            "kind": "monster",
            "badge": "BOSS / MONSTER",
            "iconKey": "boomer",
            "title": visible_text or f"Shared Boss #{att.get('monsterId', '')}",
            "subtitle": f"State #{sid}" if sid else "",
        }
    elif post in (501, 502, 619, 635):
        vlow = visible_text.lower()
        r_icon = "diamonds" if "diamond" in vlow else ("alliance_gift" if "rose" in vlow or "gift" in vlow else "chest")
        rich_card = {
            "kind": "reward",
            "badge": "REWARD / GIFT",
            "iconKey": r_icon,
            "title": visible_text or "Shared Reward",
            "subtitle": "",
        }
    elif post == 623 or (post != 0 and visible_text and (raw_msg in ("", "?") or att)):
        sub = ""
        if coords:
            st_lbl = f"S{coords['state']} " if coords["state"] else ""
            sub = f"{st_lbl}({coords['x']}, {coords['y']})"
        rich_card = {
            "kind": "event",
            "badge": "SHARED",
            "iconKey": "alliance_duel",
            "title": visible_text,
            "subtitle": sub,
        }

    m["msg"] = visible_text
    if clean_trans and clean_trans != visible_text:
        m["translatedMsg"] = clean_trans
    else:
        m["translatedMsg"] = ""
    m["coords"] = coords
    m["richCard"] = rich_card
    m["sticker"] = sticker
    m["image"] = chat_image
    if is_recalled:
        m["canRevert"] = False
    m.pop("displayMsg", None)
    m.pop("attachmentId", None)
    m.pop("imageInfo", None)
    m.pop("imgBaseUrl", None)
    m.pop("resolvedEmoji", None)
    return m


def _enrich_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(snap, dict) or not snap.get("ok"):
        return snap
    rooms = snap.get("rooms")
    if isinstance(rooms, list):
        for r in rooms:
            if isinstance(r, dict):
                prev = strip_unity_rich_tags(str(r.get("lastPreview") or ""))
                r["lastPreview"] = prev
    msgs_by_room = snap.get("messages")
    if isinstance(msgs_by_room, dict):
        for rid, lst in msgs_by_room.items():
            if isinstance(lst, list):
                msgs_by_room[rid] = [enrich_chat_message(item) if isinstance(item, dict) else item for item in lst]
    return snap


def _lua_quote(s: str) -> str:
    escaped = (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


_LUA_JSON_HELPER = r"""
local function _j_esc(s)
    s = tostring(s)
    s = s:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('\n', '\\n'):gsub('\r', '\\r'):gsub('\t', '\\t')
    s = s:gsub('[%z\1-\31]', function(c) return string.format('\\u%04x', c:byte()) end)
    return '"' .. s .. '"'
end
local function _j_enc(v, depth)
    depth = depth or 0
    if depth > 5 then return '"<max>"' end
    local t = type(v)
    if v == nil then return "null" end
    if t == "boolean" then return v and "true" or "false" end
    if t == "number" then
        if v ~= v or v == math.huge or v == -math.huge then return "0" end
        return tostring(v)
    end
    if t == "string" then return _j_esc(v) end
    if t ~= "table" then return _j_esc("<" .. t .. ">") end
    local is_arr = true
    local n = 0
    for k, _ in pairs(v) do
        n = n + 1
        if type(k) ~= "number" or k ~= n then is_arr = false; break end
    end
    local parts = {}
    if is_arr and n > 0 then
        for i = 1, n do parts[i] = _j_enc(v[i], depth + 1) end
        return "[" .. table.concat(parts, ",") .. "]"
    else
        for k, val in pairs(v) do
            parts[#parts + 1] = _j_esc(tostring(k)) .. ":" .. _j_enc(val, depth + 1)
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
end
"""


def build_snapshot_lua(
    room_ids_for_msgs: list[str] | None = None,
    max_rooms: int = 35,
    max_msgs_per_room: int = 60,
    allowed_categories: list[str] | None = None,
) -> str:
    want_rooms_lua = "{}"
    if room_ids_for_msgs:
        entries = [f"[{_lua_quote(str(r))}] = true" for r in room_ids_for_msgs if str(r).strip()]
        if entries:
            want_rooms_lua = "{" + ", ".join(entries) + "}"

    want_cats_lua = "nil"
    if allowed_categories is not None:
        entries = [f"[{_lua_quote(str(c).strip().lower())}] = true" for c in allowed_categories if str(c).strip()]
        want_cats_lua = "{" + ", ".join(entries) + "}"

    return (
        _LUA_JSON_HELPER
        + f"""
local WANT_ROOMS = {want_rooms_lua}
local WANT_CATS = {want_cats_lua}
local MAX_ROOMS = {int(max(1, min(100, max_rooms)))}
local MAX_MSGS = {int(max(1, min(150, max_msgs_per_room)))}

local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
if not cm or not cm.Room then
    return _j_enc({{ ok = false, error = "ChatManager2 not ready" }})
end

local rm = cm.Room
local um = cm.User
local chatImgBase = ""
if type(cm.GetChatImgUrl) == "function" then
    local ok_iu, iu = pcall(function() return cm:GetChatImgUrl() end)
    if ok_iu and type(iu) == "string" then chatImgBase = iu end
end
local emojiNames = rawget(_G, "ChatEmojiNames")
local ownedEmojis = {{}}
do
    for _, fid in ipairs({{1, 2, 3, 4, 5, 6, 7}}) do ownedEmojis[tostring(fid)] = true end
    local ok_oe, oe = pcall(function()
        return DataCenter and DataCenter.MarchEmojiDataManager and DataCenter.MarchEmojiDataManager.ownEmojiData
    end)
    if ok_oe and type(oe) == "table" then
        for ek, _ in pairs(oe) do ownedEmojis[tostring(ek)] = true end
    end
end
local ownedEmojiList = {{}}
for ek, _ in pairs(ownedEmojis) do
    local n = tonumber(ek)
    if n then ownedEmojiList[#ownedEmojiList + 1] = n end
end
table.sort(ownedEmojiList)
local myUid = tostring(cm.cur_gameuid or "")
if myUid == "" and rawget(_G, "ChatInterface") and ChatInterface.getPlayerUid then
    local ok_u, u = pcall(function() return ChatInterface.getPlayerUid() end)
    if ok_u and u then myUid = tostring(u) end
end

local myName = ""
local myAlliance = ""
local myServer = 0
if um and um.getChatUserInfo and myUid ~= "" then
    local ok_mu, mu = pcall(function() return um:getChatUserInfo(myUid) end)
    if ok_mu and type(mu) == "table" then
        myName = tostring(mu.userName or "")
        myAlliance = tostring(mu.allianceSimpleName or "")
        myServer = tonumber(mu.serverId) or 0
    end
end

local function lookup_user(uid)
    if not um or not um.getChatUserInfo or not uid or uid == "" then return nil end
    local ok_u, info = pcall(function() return um:getChatUserInfo(tostring(uid)) end)
    if ok_u and type(info) == "table" then return info end
    return nil
end

local function classify_room(rid, rd)
    if rid == rm.allianceRoomId or rd.group == "alliance" then return "alliance" end
    if rid == rm.r4r5RoomId then return "r4r5" end
    if rid == rm.countryRoomId or rd.group == "country" then return "country" end
    if rid == rm.langRoomId or rd._isLangRoom or tostring(rid):sub(1, 12) == "custom_lang_" then
        return "lang"
    end
    if rid == rm.crossServerRoomId or rid == rm.svsRoomId or rid == rm.seasonRoomId
       or rd._isCross or rd._isSeasonRoom
       or rd._isStrongestKingdomRoom or rd._isVolcanoRoom or rd._isVolcanoCampRoom then
        return "cross"
    end
    local rname = type(rd.name) == "string" and rd.name or ""
    if tostring(rid):sub(1, 11) == "custom_vip_" then
        return "group"
    end
    if rname:sub(1, 8) == "PRIVATE_" or tostring(rid):match("^custom_%d+_%d+_v2$") then
        return "dm"
    end
    if rname ~= "" then
        return "group"
    end
    if rd._isPrivateChat then
        return "dm"
    end
    return "group"
end

local function resolve_other_uid(rid, rd)
    local rname = tostring(rd.name or "")
    local a, b = rname:match("^PRIVATE_(%d+)_to_(%d+)$")
    if a and b then
        if a == myUid then return b end
        return a
    end
    local c, d = tostring(rid):match("^custom_(%d+)_(%d+)_v2$")
    if c and d then
        if c == myUid then return d end
        return c
    end
    if type(rd.memberList) == "table" then
        for _, m in pairs(rd.memberList) do
            local muid = type(m) == "table" and tostring(m.uid or "") or tostring(m)
            if muid ~= "" and muid ~= myUid and muid:match("^%d+$") then
                return muid
            end
        end
    end
    return ""
end

local function resolve_room_title(rid, rd, cat, otherUid)
    if cat == "alliance" then
        return myAlliance ~= "" and ("[" .. myAlliance .. "] Alliance Chat") or "Alliance Chat"
    elseif cat == "country" then
        local srv = tostring(rid):match("country_(%d+)") or (myServer > 0 and tostring(myServer) or "")
        return srv ~= "" and ("State #" .. srv .. " Chat") or "State Chat"
    elseif cat == "r4r5" then
        return "R4/R5 Leadership"
    elseif cat == "lang" then
        local lc, lsrv = tostring(rid):match("custom_lang_([%a%-]+)_(%d+)")
        if lc and lsrv then
            local lname = (lc:lower() == "en") and "English" or lc:upper()
            return lname .. " #" .. lsrv .. " Chat"
        end
        return "Language Chat"
    elseif cat == "cross" then
        if rid == rm.svsRoomId then return "SvS Chat" end
        if rid == rm.seasonRoomId or rd._isSeasonRoom then return "Season Chat" end
        return (rd.name and rd.name ~= "" and tostring(rd.name)) or "Cross-Server Chat"
    elseif cat == "dm" then
        if otherUid ~= "" then
            local ui = lookup_user(otherUid)
            if ui and ui.userName and ui.userName ~= "" then
                local tag = (ui.allianceSimpleName and ui.allianceSimpleName ~= "") and ("[" .. tostring(ui.allianceSimpleName) .. "] ") or ""
                return tag .. tostring(ui.userName)
            end
            return "DM #" .. otherUid
        end
        return "Private DM"
    else
        local nm = tostring(rd.name or "")
        if nm ~= "" and nm:sub(1, 8) ~= "PRIVATE_" then return nm end
        return "Group " .. tostring(rid)
    end
end

local function serialize_msg(m, rid)
    local suid = tostring(m.senderUid or "")
    local ui = lookup_user(suid)
    local sname = tostring(m.senderName or "")
    local sally = ""
    local shq = 0
    local ssrv = 0
    if ui then
        if sname == "" then sname = tostring(ui.userName or "") end
        sally = tostring(ui.allianceSimpleName or "")
        shq = tonumber(ui.mainBuildingLevel) or 0
        ssrv = tonumber(ui.serverId) or 0
    end
    local rawMsg = tostring(m.msg or "")
    local hzOrig = m._hzOrigMsg and tostring(m._hzOrigMsg) or ""
    local origText = (hzOrig ~= "") and hzOrig or rawMsg
    local transText = ""
    if hzOrig ~= "" and rawMsg ~= "" and hzOrig ~= rawMsg then
        transText = rawMsg
    elseif type(m.translateMsg) == "string" and m.translateMsg ~= "" then
        transText = m.translateMsg
    elseif type(m.translateMsgEx) == "string" and m.translateMsgEx ~= "" then
        transText = m.translateMsgEx
    elseif type(m.translateMsgGoogle) == "string" and m.translateMsgGoogle ~= "" then
        transText = m.translateMsgGoogle
    end
    local displayMsg = ""
    if type(m.getMessageWithExtra) == "function" then
        local ok_ex, ex_txt = pcall(function() return m:getMessageWithExtra() end)
        if ok_ex and type(ex_txt) == "string" then
            displayMsg = ex_txt
        end
    end
    local canRevert = false
    if myUid ~= "" and suid == myUid and (tonumber(m.revert) or 0) == 0 and (tonumber(m.seqId) or 0) > 0 then
        if type(m.CanShowRevert) == "function" then
            local ok_rv, rv = pcall(function() return m:CanShowRevert() end)
            if ok_rv then canRevert = (rv == true) end
        else
            canRevert = true
        end
    end
    local imageInfo = ""
    if type(m.extra) == "table" and type(m.extra.imageInfo) == "string" then
        imageInfo = m.extra.imageInfo
    end
    local resolvedEmoji = ""
    local eIdStr = origText:match("<e:(%d+)/?>")
    if eIdStr and type(emojiNames) == "table" then
        local ev = emojiNames[tonumber(eIdStr)]
        if type(ev) == "string" then resolvedEmoji = ev end
    end
    local rallyStatus = nil
    if (tonumber(m.post) or 0) == 56 then
        local attStr = tostring(m.attachmentId or "")
        local ruuid = attStr:match('"uuid"%s*:%s*"?([%w_%-]+)"?')
        if ruuid and ruuid ~= "" then
            local ok_w, war = pcall(function()
                local wm = DataCenter and DataCenter.AllianceWarDataManager
                if wm and wm.GetAllianceWarDataByUuid then
                    return wm:GetAllianceWarDataByUuid(ruuid) or wm:GetAllianceWarDataByUuid(tonumber(ruuid))
                end
                return nil
            end)
            if ok_w and type(war) == "table" then
                local mcnt = 0
                if type(war.memberList) == "table" then
                    for _ in pairs(war.memberList) do mcnt = mcnt + 1 end
                end
                rallyStatus = {{
                    uuid = tostring(war.uuid or ruuid),
                    open = true,
                    members = mcnt,
                    max = tonumber(war.assemblyMarchMax) or 0,
                    targetPoint = tonumber(war.targetPointId or war.targetPos or war.targetPoint or war.pointId) or 0,
                    serverId = tonumber(war.server or war.serverId) or 0,
                }}
            else
                rallyStatus = {{ uuid = ruuid, open = false, members = 0, max = 0 }}
            end
        end
    end
    return {{
        roomId = tostring(rid),
        seqId = tonumber(m.seqId) or 0,
        serverTime = tonumber(m.serverTime) or 0,
        sendLocalTime = tonumber(m.sendLocalTime) or 0,
        senderUid = suid,
        senderName = sname,
        senderAlliance = sally,
        senderHq = shq,
        senderServer = ssrv,
        isSelf = (myUid ~= "" and suid == myUid),
        msg = origText,
        displayMsg = displayMsg,
        translatedMsg = transText,
        attachmentId = tostring(m.attachmentId or ""),
        imageInfo = imageInfo,
        imgBaseUrl = chatImgBase,
        resolvedEmoji = resolvedEmoji,
        rallyStatus = rallyStatus,
        post = tonumber(m.post) or 0,
        group = tostring(m.group or ""),
        revert = tonumber(m.revert) or 0,
        canRevert = canRevert,
        isAt = m.isAt == true,
    }}
end

local seen = {{}}
local ordered = {{}}
local function push_rid(rid)
    if not rid or rid == "" or seen[rid] then return end
    local rd = rm.roomDatas and rm.roomDatas[rid]
    if type(rd) ~= "table" then return end
    seen[rid] = true
    ordered[#ordered + 1] = {{ rid = rid, rd = rd }}
end

-- Priority pinned system channels first
push_rid(rm.allianceRoomId)
push_rid(rm.r4r5RoomId)
push_rid(rm.countryRoomId)
push_rid(rm.crossServerRoomId)
push_rid(rm.svsRoomId)
push_rid(rm.seasonRoomId)
push_rid(rm.langRoomId)

local ok_sr, srooms = pcall(function() return rm:GetSortRoomDatas() end)
if ok_sr and type(srooms) == "table" then
    for i = 1, #srooms do
        local r = srooms[i]
        if type(r) == "table" and r.roomId then push_rid(tostring(r.roomId)) end
        if #ordered >= MAX_ROOMS then break end
    end
end
local ok_pr, prooms = pcall(function() return rm:GetSortPrivateRoomDatas() end)
if ok_pr and type(prooms) == "table" then
    for i = 1, #prooms do
        local r = prooms[i]
        if type(r) == "table" and r.roomId then push_rid(tostring(r.roomId)) end
        if #ordered >= MAX_ROOMS then break end
    end
end

-- Always include explicitly requested rooms if present
for wrid, _ in pairs(WANT_ROOMS) do
    push_rid(wrid)
end

local rooms_out = {{}}
local messages_by_room = {{}}

for i = 1, #ordered do
    local rid = ordered[i].rid
    local rd = ordered[i].rd
    local cat = classify_room(rid, rd)
    local include_room = (WANT_CATS == nil) or (WANT_CATS[cat] == true) or (WANT_ROOMS[rid] == true)
    if include_room then
        local otherUid = (cat == "dm") and resolve_other_uid(rid, rd) or ""
        local title = resolve_room_title(rid, rd, cat, otherUid)
        local msgs = type(rd.msgs) == "table" and rd.msgs or {{}}
        local mcount = #msgs
        local lastMsg = (mcount > 0) and msgs[mcount] or rd._cachedLastChatData
        local preview = ""
        local lastSender = ""
        if type(lastMsg) == "table" then
            local ptxt = tostring(lastMsg.msg or "")
            if (ptxt == "" or ptxt == "?" or (tonumber(lastMsg.post) or 0) ~= 0) and type(lastMsg.getMessageWithExtra) == "function" then
                local ok_p, ex_p = pcall(function() return lastMsg:getMessageWithExtra() end)
                if ok_p and type(ex_p) == "string" and ex_p ~= "" then
                    ptxt = ex_p
                end
            end
            preview = ptxt
            lastSender = tostring(lastMsg.senderName or "")
        end
        rooms_out[#rooms_out + 1] = {{
            roomId = rid,
            group = tostring(rd.group or ""),
            category = cat,
            displayName = title,
            otherUid = otherUid,
            isPrivate = rd._isPrivateChat == true,
            isPin = tonumber(rd.isPin) or 0,
            msgCount = mcount,
            lastSeqId = tonumber(rd.lastSeqId) or 0,
            lastMsgTime = tonumber(rd.lastMsgTime) or 0,
            lastSender = lastSender,
            lastPreview = preview,
        }}
        local want_msgs = (WANT_ROOMS[rid] == true) or (WANT_ROOMS["*"] == true)
        if want_msgs then
            local arr = {{}}
            local start_idx = math.max(1, mcount - MAX_MSGS + 1)
            for j = start_idx, mcount do
                local m = msgs[j]
                if type(m) == "table" then
                    arr[#arr + 1] = serialize_msg(m, rid)
                end
            end
            messages_by_room[rid] = arr
        end
    end
end

return _j_enc({{
    ok = true,
    connected = (tonumber(cm.status) == 3),
    status = tonumber(cm.status) or 0,
    playerUid = myUid,
    playerName = myName,
    allianceTag = myAlliance,
    serverId = myServer,
    ownedEmojis = ownedEmojiList,
    specialRooms = {{
        alliance = tostring(rm.allianceRoomId or ""),
        country = tostring(rm.countryRoomId or ""),
        lang = tostring(rm.langRoomId or ""),
        r4r5 = tostring(rm.r4r5RoomId or ""),
        cross = tostring(rm.crossServerRoomId or ""),
    }},
    rooms = rooms_out,
    messages = messages_by_room,
}})
"""
    )


def build_send_lua(room_id: str, text: str, to_uid: str | None = None, post_type: int = 0) -> str:
    rid_q = _lua_quote(room_id)
    msg_q = _lua_quote(text)
    touid_lua = _lua_quote(to_uid) if to_uid else "nil"
    pt_val = int(post_type or 0)
    return (
        _LUA_JSON_HELPER
        + f"""
local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
if not cm or not cm.Room or not cm.SendChatMsg then
    return _j_enc({{ ok = false, error = "ChatManager2 not ready" }})
end
if tonumber(cm.status) ~= 3 then
    return _j_enc({{ ok = false, error = "In-game chat WebSocket is not connected (status=" .. tostring(cm.status) .. ")" }})
end
local rid = {rid_q}
local toUid = {touid_lua}
local rd = (rid ~= "" and cm.Room.roomDatas) and cm.Room.roomDatas[rid] or nil
if not rd and (not toUid or toUid == "") then
    return _j_enc({{ ok = false, error = "Room not found in ChatManager2: " .. rid }})
end
local ok_send, err_send = pcall(function()
    cm:SendChatMsg({{
        roomId = rid,
        msg = {msg_q},
        postType = {pt_val},
        toUid = toUid,
    }})
end)
if not ok_send then
    return _j_enc({{ ok = false, error = "SendChatMsg error: " .. tostring(err_send) }})
end
return _j_enc({{
    ok = true,
    roomId = rid,
    postType = {pt_val},
    lastSeqId = rd and (tonumber(rd.lastSeqId) or 0) or 0,
}})
"""
    )


def build_send_image_lua(room_id: str, cache_key: str, width: int, height: int) -> str:
    rid_q = _lua_quote(room_id)
    uri_q = _lua_quote(cache_key)
    w_i = max(1, int(width or 512))
    h_i = max(1, int(height or 512))
    return (
        _LUA_JSON_HELPER
        + f"""
local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
if not cm or not cm.Room or not cm.OnChatImgPickEnd then
    return _j_enc({{ ok = false, error = "ChatManager2 image uploader not ready" }})
end
if tonumber(cm.status) ~= 3 then
    return _j_enc({{ ok = false, error = "In-game chat WebSocket is not connected (status=" .. tostring(cm.status) .. ")" }})
end
local rid = {rid_q}
local rd = cm.Room.roomDatas and cm.Room.roomDatas[rid]
if not rd then
    return _j_enc({{ ok = false, error = "Room not found in ChatManager2: " .. rid }})
end
local ok_img, err_img = pcall(function()
    cm:OnChatImgPickEnd(
        {{ roomId = rid }},
        {{ uri = {uri_q}, width = {w_i}, height = {h_i} }}
    )
end)
if not ok_img then
    return _j_enc({{ ok = false, error = "Image upload trigger failed: " .. tostring(err_img) }})
end
return _j_enc({{ ok = true, roomId = rid, uri = {uri_q}, width = {w_i}, height = {h_i} }})
"""
    )


def build_card_action_lua(
    room_id: str,
    seq_id: int,
    action: str,
    x: int = 0,
    y: int = 0,
    state_id: int = 0,
    rally_uuid: str = "",
) -> str:
    rid_q = _lua_quote(room_id)
    act_q = _lua_quote(action)
    ruuid_q = _lua_quote(rally_uuid)
    seq_n = int(seq_id or 0)
    tx = int(x or 0)
    ty = int(y or 0)
    tsrv = int(state_id or 0)
    return (
        _LUA_JSON_HELPER
        + f"""
local action = {act_q}
local rid = {rid_q}
local seq = {seq_n}
local tx, ty, tsrv = {tx}, {ty}, {tsrv}
local ruuid = {ruuid_q}

local function find_msg()
    local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
    local rd = cm and cm.Room and cm.Room.roomDatas and cm.Room.roomDatas[rid]
    if not rd or type(rd.msgs) ~= "table" then return nil end
    for i = #rd.msgs, 1, -1 do
        local m = rd.msgs[i]
        if m and (tonumber(m.seqId) or 0) == seq then return m end
    end
    return nil
end

local function jump_to_tile(x, y, srv)
    if x <= 0 and y <= 0 then return false, "No coordinates available" end
    if SceneManager and SceneManager.IsInWorld and not SceneManager:IsInWorld() then
        local inPve = (LWBattleManager and LWBattleManager.isInBattle) or false
        if not inPve and type(SceneManager.ChangeToWorld) == "function" then
            pcall(SceneManager.ChangeToWorld)
        end
    end
    local worldType = ForceChangeScene and ForceChangeScene.World or nil
    local wp = nil
    local ptIdx = 0
    if SceneUtils then
        if type(SceneUtils.TileXYToIndex) == "function" then
            local okI, idx = pcall(SceneUtils.TileXYToIndex, x, y, worldType)
            if okI and tonumber(idx) and tonumber(idx) > 0 then ptIdx = tonumber(idx) end
        end
        if type(SceneUtils.TileXYToWorld) == "function" then
            local okW, v = pcall(SceneUtils.TileXYToWorld, x, y, worldType)
            if okW and v ~= nil then wp = v end
        end
        if not wp and ptIdx > 0 and type(SceneUtils.TileIndexToWorld) == "function" then
            local okW, v = pcall(SceneUtils.TileIndexToWorld, ptIdx, worldType)
            if okW and v ~= nil then wp = v end
        end
    end
    if not wp and TileCoordWorld and type(TileCoordWorld.TileXYToWorld) == "function" then
        local okW, v = pcall(TileCoordWorld.TileXYToWorld, x, y)
        if okW and v ~= nil then wp = v end
    end
    if ptIdx <= 0 and TileCoordWorld and type(TileCoordWorld.TileXYToIndex) == "function" then
        local okI, idx = pcall(TileCoordWorld.TileXYToIndex, x, y)
        if okI and tonumber(idx) and tonumber(idx) > 0 then ptIdx = tonumber(idx) end
    end
    local targetSid = (srv > 0) and srv or nil
    if GoToUtil and type(GoToUtil.GotoWorldPos) == "function" and wp ~= nil then
        local okG = pcall(GoToUtil.GotoWorldPos, wp, true, nil, nil, targetSid)
        if okG then return true, "Snapped camera to (" .. x .. ", " .. y .. ")", ptIdx end
    end
    return false, "World camera jump unavailable", ptIdx
end

if action == "snap" then
    local m = find_msg()
    local post = m and (tonumber(m.post) or 0) or 0
    if m and (post == 604 or post == 630 or post == 13) and rawget(_G, "ChatMessageHelper") and type(ChatMessageHelper.executeChatData) == "function" then
        local ok_ex, err_ex = pcall(function() ChatMessageHelper.executeChatData(m) end)
        if ok_ex then
            return _j_enc({{ ok = true, action = "snap", method = "executeChatData", message = "Snapped camera in-game." }})
        end
    end
    local ok_j, jmsg = jump_to_tile(tx, ty, tsrv)
    return _j_enc({{ ok = ok_j, action = "snap", method = "GotoWorldPos", message = jmsg, error = ok_j and "" or jmsg }})

elseif action == "reinforce" then
    local ok_j, jmsg, ptIdx = jump_to_tile(tx, ty, tsrv)
    local mu = rawget(_G, "MarchUtil")
    local opened = false
    if ptIdx and ptIdx > 0 and mu and type(mu.OnAssistanceOtherCity) == "function" then
        local srvArg = (tsrv > 0) and tsrv or ((LuaEntry and LuaEntry.Player and LuaEntry.Player.GetCurServerId and LuaEntry.Player:GetCurServerId()) or 0)
        local ok_a = pcall(function() mu.OnAssistanceOtherCity(ptIdx, srvArg) end)
        if ok_a then opened = true end
    end
    if opened then
        return _j_enc({{ ok = true, action = "reinforce", message = "Opened Reinforce HQ dialog at (" .. tx .. ", " .. ty .. ")." }})
    elseif ok_j then
        return _j_enc({{ ok = true, action = "reinforce", message = "Snapped camera to HQ (" .. tx .. ", " .. ty .. ") - tap HQ to reinforce." }})
    else
        return _j_enc({{ ok = false, action = "reinforce", error = jmsg or "Could not locate HQ tile." }})
    end

elseif action == "join_rally" then
    local wm = DataCenter and DataCenter.AllianceWarDataManager
    if not wm or not wm.GetAllianceWarDataByUuid then
        return _j_enc({{ ok = false, action = "join_rally", error = "AllianceWarDataManager not ready." }})
    end
    local war = nil
    if ruuid ~= "" then
        war = wm:GetAllianceWarDataByUuid(ruuid) or wm:GetAllianceWarDataByUuid(tonumber(ruuid))
    end
    if type(war) ~= "table" then
        return _j_enc({{ ok = false, action = "join_rally", error = "Rally is no longer open or has already departed." }})
    end
    local mcnt = 0
    if type(war.memberList) == "table" then
        for _ in pairs(war.memberList) do mcnt = mcnt + 1 end
    end
    local rmax = tonumber(war.assemblyMarchMax) or 0
    if rmax > 0 and mcnt >= rmax then
        return _j_enc({{ ok = false, action = "join_rally", error = "Rally is already full (" .. mcnt .. "/" .. rmax .. ")." }})
    end
    -- Pick first free squad not in march
    local afm = DataCenter and DataCenter.ArmyFormationDataManager
    local inMarch = {{}}
    if afm and afm.GetInMarchArmyFormationUuids then
        local im = afm:GetInMarchArmyFormationUuids()
        if type(im) == "table" then
            for k, v in pairs(im) do inMarch[tostring(v)] = true; inMarch[tostring(k)] = true end
        end
    end
    local chosen = nil
    if afm and afm.GetArmyFormationList then
        for _, f in ipairs(afm:GetArmyFormationList() or {{}}) do
            if f and f.uuid and not inMarch[tostring(f.uuid)] then
                chosen = f
                break
            end
        end
    end
    if not chosen then
        return _j_enc({{ ok = false, action = "join_rally", error = "No free squad available to join rally." }})
    end
    local targetPt = tonumber(war.targetPointId or war.targetPos or war.targetPoint or war.pointId) or 0
    local joinType = (MarchTargetType and MarchTargetType.JOIN_RALLY) or 6
    local srvId = tonumber(war.server or war.serverId or tsrv) or 0
    local mu = rawget(_G, "MarchUtil")
    if mu and mu.SendCreateMarchMessage and targetPt > 0 and war.uuid then
        local okM, errM = pcall(function()
            mu.SendCreateMarchMessage(tonumber(chosen.uuid) or chosen.uuid, joinType, targetPt, war.uuid, 0, true, true, srvId)
        end)
        if okM then
            return _j_enc({{ ok = true, action = "join_rally", message = "Dispatched squad to join rally!" }})
        end
        return _j_enc({{ ok = false, action = "join_rally", error = "Rally join failed: " .. tostring(errM) }})
    elseif wm.JoinRally then
        local okJ, errJ = pcall(function() wm:JoinRally(war.uuid) end)
        if okJ then
            return _j_enc({{ ok = true, action = "join_rally", message = "Joined rally in-game!" }})
        end
        return _j_enc({{ ok = false, action = "join_rally", error = "Rally join failed: " .. tostring(errJ) }})
    end
    return _j_enc({{ ok = false, action = "join_rally", error = "Rally join dispatch unavailable." }})
end

return _j_enc({{ ok = false, error = "Unknown card action: " .. tostring(action) }})
"""
    )


def build_revert_lua(room_id: str, seq_id: int) -> str:
    rid_q = _lua_quote(room_id)
    seq_n = int(seq_id)
    return (
        _LUA_JSON_HELPER
        + f"""
local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
if not cm or not cm.Net or not cm.Net.SendMessage then
    return _j_enc({{ ok = false, error = "ChatManager2.Net not ready" }})
end
if tonumber(cm.status) ~= 3 then
    return _j_enc({{ ok = false, error = "In-game chat WebSocket is not connected (status=" .. tostring(cm.status) .. ")" }})
end
local cmd = rawget(_G, "ChatMsgDefines") and ChatMsgDefines.ChatRevert or "chat.revert"
local rid = {rid_q}
local seq = {seq_n}
local ok_r, err_r = pcall(function()
    cm.Net:SendMessage(cmd, {{
        roomId = rid,
        msgSeq = seq,
    }})
end)
if not ok_r then
    return _j_enc({{ ok = false, error = "ChatRevert failed: " .. tostring(err_r) }})
end
return _j_enc({{ ok = true, roomId = rid, seqId = seq }})
"""
    )


def build_history_lua(room_id: str, before_sec: int = 0) -> str:
    rid_q = _lua_quote(room_id)
    bsec = int(max(0, before_sec))
    return (
        _LUA_JSON_HELPER
        + f"""
local cm = rawget(_G, "ChatManager2") and ChatManager2.Instance or nil
if not cm or not cm.Ctrl or not cm.Ctrl.ChatRoomRequestHistoryMsg then
    return _j_enc({{ ok = false, error = "ChatManager2.Ctrl not ready" }})
end
local rid = {rid_q}
local endSec = {bsec}
if endSec <= 0 then
    local rd = cm.Room and cm.Room.roomDatas and cm.Room.roomDatas[rid]
    if rd and type(rd.firstMsgTime) == "number" and rd.firstMsgTime > 0 then
        endSec = math.floor(rd.firstMsgTime / 1000)
    else
        endSec = os.time()
    end
end
local ok_h, err_h = pcall(function()
    cm.Ctrl:ChatRoomRequestHistoryMsg(rid, endSec)
end)
if not ok_h then
    return _j_enc({{ ok = false, error = "History request failed: " .. tostring(err_h) }})
end
return _j_enc({{ ok = true, roomId = rid, endTimeSec = endSec }})
"""
    )


def fetch_live_chat_snapshot(
    pid: int,
    *,
    room_ids_for_msgs: list[str] | None = None,
    max_rooms: int = 35,
    max_msgs_per_room: int = 60,
    allowed_categories: list[str] | None = None,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    lua = build_snapshot_lua(
        room_ids_for_msgs=room_ids_for_msgs,
        max_rooms=max_rooms,
        max_msgs_per_room=max_msgs_per_room,
        allowed_categories=allowed_categories,
    )
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed["pid"] = int(pid)
            return _enrich_snapshot(parsed)
        return {"ok": False, "error": "Unexpected chat snapshot payload."}
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from ChatManager2: {exc}"}


def revert_chat_message(
    pid: int,
    room_id: str,
    seq_id: int,
    *,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    rid = str(room_id or "").strip()
    try:
        seq = int(seq_id)
    except Exception:
        seq = 0
    if not rid:
        return {"ok": False, "error": "roomId is required."}
    if seq <= 0:
        return {"ok": False, "error": "Valid seqId is required to delete a message."}
    lua = build_revert_lua(rid, seq)
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        return json.loads(raw)
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from ChatRevert: {exc}"}


def request_chat_history(
    pid: int,
    room_id: str,
    before_sec: int = 0,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    rid = str(room_id or "").strip()
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    if not rid:
        return {"ok": False, "error": "roomId is required."}
    lua = build_history_lua(rid, before_sec=before_sec)
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        return json.loads(raw)
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from ChatRoomRequestHistoryMsg: {exc}"}


def send_chat_message(
    pid: int,
    room_id: str,
    text: str,
    *,
    to_uid: str | None = None,
    min_interval_sec: float = MIN_SEND_INTERVAL_SEC,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    rid = str(room_id or "").strip()
    tuid = str(to_uid or "").strip() or None
    if not rid and not tuid:
        return {"ok": False, "error": "roomId or toUid is required."}
    valid, cleaned_or_err = sanitize_outbound_message(text)
    if not valid:
        return {"ok": False, "error": cleaned_or_err}

    now = time.monotonic()
    with _SEND_LOCK:
        prev = _LAST_SEND_BY_PID.get(int(pid), 0.0)
        delta = now - prev
        if prev > 0.0 and delta < min_interval_sec:
            wait_s = round(min_interval_sec - delta, 2)
            return {
                "ok": False,
                "code": "RATE_LIMITED",
                "error": f"Rate limited to protect your account. Wait {wait_s}s before sending again.",
                "retryAfterSec": wait_s,
            }
        _LAST_SEND_BY_PID[int(pid)] = now

    lua = build_send_lua(rid, cleaned_or_err, to_uid=tuid)
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        res = json.loads(raw)
        if isinstance(res, dict):
            res["sentText"] = cleaned_or_err
        return res
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from SendChatMsg: {exc}"}


def send_chat_sticker(
    pid: int,
    room_id: str,
    emoji_id: int,
    *,
    param: int = 0,
    min_interval_sec: float = MIN_SEND_INTERVAL_SEC,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    rid = str(room_id or "").strip()
    if not rid:
        return {"ok": False, "error": "roomId is required."}
    try:
        eid = int(emoji_id)
    except Exception:
        return {"ok": False, "error": "Invalid emojiId."}
    if eid not in _SHELTER_EMOJI_NAMES:
        return {"ok": False, "error": f"Unsupported Last Z sticker ID: {eid}"}

    eparam = int(param or 0)
    if eid == 4 and eparam <= 0:
        eparam = random.randint(1, 6)
    expr = f"<e:{eid};{eparam}/>" if eparam > 0 else f"<e:{eid}/>"

    now = time.monotonic()
    with _SEND_LOCK:
        prev = _LAST_SEND_BY_PID.get(int(pid), 0.0)
        delta = now - prev
        if prev > 0.0 and delta < min_interval_sec:
            wait_s = round(min_interval_sec - delta, 2)
            return {
                "ok": False,
                "code": "RATE_LIMITED",
                "error": f"Rate limited. Wait {wait_s}s before sending another sticker.",
                "retryAfterSec": wait_s,
            }
        _LAST_SEND_BY_PID[int(pid)] = now

    lua = build_send_lua(rid, expr, post_type=334)
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        res = json.loads(raw)
        if isinstance(res, dict):
            res["emojiId"] = eid
            res["param"] = eparam
            res["expr"] = expr
        return res
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from SendChatMsg(sticker): {exc}"}


def _resolve_local_chat_img_root() -> Path:
    user_prof = os.environ.get("USERPROFILE", "").strip()
    if user_prof:
        return Path(user_prof) / "AppData" / "LocalLow" / "ReadyGo" / "LastZ" / "LocalChatImg"
    return _get_data_cache_dir() / "LocalChatImg"


def stage_chat_image_for_upload(
    raw_bytes: bytes,
    local_chat_img_root: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Save full + _small JPEG into Last Z's LocalChatImg/YYYYMMDD/<md5>.jpg for UploadImageManager."""
    if not raw_bytes:
        return False, {"error": "Image data is empty."}
    if len(raw_bytes) > 6 * 1024 * 1024:
        return False, {"error": "Image exceeds 6 MB maximum size."}

    width, height = 512, 512
    full_jpg: bytes
    small_jpg: bytes
    try:
        from PIL import Image as PilImage

        with PilImage.open(io.BytesIO(raw_bytes)) as im:
            im = im.convert("RGB")
            im.thumbnail((1024, 1024), PilImage.Resampling.LANCZOS)
            width, height = im.size
            buf_full = io.BytesIO()
            im.save(buf_full, format="JPEG", quality=86, optimize=True)
            full_jpg = buf_full.getvalue()

            im_small = im.copy()
            im_small.thumbnail((512, 512), PilImage.Resampling.LANCZOS)
            buf_small = io.BytesIO()
            im_small.save(buf_small, format="JPEG", quality=82, optimize=True)
            small_jpg = buf_small.getvalue()
    except ImportError:
        # Fallback when Pillow is not bundled inside frozen HeinZ.exe: accept raw JPEG directly
        if not (raw_bytes[:2] == b"\xff\xd8"):
            return False, {"error": "Please select a JPEG (.jpg) image (or convert PNG to JPG)."}
        full_jpg = raw_bytes
        small_jpg = raw_bytes
    except Exception as exc:
        return False, {"error": f"Unsupported or corrupt image file: {exc}"}

    day_str = datetime.datetime.now().strftime("%Y%m%d")
    digest = hashlib.md5(full_jpg).hexdigest()
    root = local_chat_img_root or _resolve_local_chat_img_root()
    day_dir = root / day_str
    day_dir.mkdir(parents=True, exist_ok=True)
    full_path = day_dir / f"{digest}.jpg"
    small_path = day_dir / f"{digest}_small.jpg"
    full_path.write_bytes(full_jpg)
    small_path.write_bytes(small_jpg)
    cache_key = f"{day_str}/{digest}.jpg"
    return True, {
        "cacheKey": cache_key,
        "fullPath": str(full_path),
        "width": int(width),
        "height": int(height),
        "bytes": len(full_jpg),
    }


def send_chat_image_base64(
    pid: int,
    room_id: str,
    image_b64: str,
    *,
    min_interval_sec: float = MIN_SEND_INTERVAL_SEC,
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
    local_chat_img_root: Path | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    rid = str(room_id or "").strip()
    if not rid:
        return {"ok": False, "error": "roomId is required."}
    raw_s = str(image_b64 or "").strip()
    if "," in raw_s and raw_s.lower().startswith("data:image/"):
        raw_s = raw_s.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(raw_s, validate=True)
    except Exception:
        return {"ok": False, "error": "Invalid base64 image payload."}

    now = time.monotonic()
    with _SEND_LOCK:
        prev = _LAST_SEND_BY_PID.get(int(pid), 0.0)
        delta = now - prev
        if prev > 0.0 and delta < min_interval_sec:
            wait_s = round(min_interval_sec - delta, 2)
            return {"ok": False, "code": "RATE_LIMITED", "error": f"Wait {wait_s}s before sending another image."}
        _LAST_SEND_BY_PID[int(pid)] = now

    ok_st, st = stage_chat_image_for_upload(raw_bytes, local_chat_img_root=local_chat_img_root)
    if not ok_st:
        return {"ok": False, "error": str(st.get("error") or "Image staging failed.")}

    lua = build_send_image_lua(rid, st["cacheKey"], st["width"], st["height"])
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        res = json.loads(raw)
        if isinstance(res, dict):
            res["cacheKey"] = st["cacheKey"]
            res["width"] = st["width"]
            res["height"] = st["height"]
        return res
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from image upload: {exc}"}


def trigger_chat_card_action(
    pid: int,
    room_id: str,
    seq_id: int,
    action: str,
    *,
    x: int = 0,
    y: int = 0,
    state_id: int = 0,
    rally_uuid: str = "",
    eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    if not pid or int(pid) <= 0:
        return {"ok": False, "error": "No live game client PID selected."}
    act = str(action or "").strip().lower()
    if act not in ("snap", "reinforce", "join_rally"):
        return {"ok": False, "error": f"Unsupported card action: {act}"}
    lua = build_card_action_lua(
        str(room_id or "").strip(),
        int(seq_id or 0),
        act,
        x=int(x or 0),
        y=int(y or 0),
        state_id=int(state_id or 0),
        rally_uuid=str(rally_uuid or "").strip(),
    )
    fn = eval_fn or _load_client_discovery().frida_eval_lua
    ok, raw = fn(int(pid), lua)
    if not ok:
        return {"ok": False, "error": str(raw or "Frida Lua evaluation failed.")}
    try:
        return json.loads(raw)
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON from card action: {exc}"}


class ChatBridgeRelay:
    """Opt-in background relay bridging live in-game chats to CommunityZ."""

    def __init__(
        self,
        *,
        get_target_pid: Callable[[], int | None],
        is_enhanced_active: Callable[[], bool],
        get_bearer_token: Callable[[], str | None],
        api_request: Callable[..., dict[str, Any]],
        eval_fn: Callable[[int, str], tuple[bool, str]] | None = None,
        log_fn: Callable[[str, str], None] | None = None,
    ) -> None:
        self._get_target_pid = get_target_pid
        self._is_enhanced_active = is_enhanced_active
        self._get_bearer_token = get_bearer_token
        self._api_request = api_request
        self._eval_fn = eval_fn
        self._log = log_fn or (lambda _lvl, _msg: None)

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_digest: str = ""
        self._last_push_ts: float = 0.0
        self._room_cat_map: dict[str, str] = {}
        self._state: dict[str, Any] = {
            "running": False,
            "connected": False,
            "last_push_at": 0,
            "last_error": "",
            "bridged_rooms": 0,
            "relayed_outbox_count": 0,
            "player_name": "",
            "server_id": 0,
        }

    def get_status(self) -> dict[str, Any]:
        cfg = load_chat_bridge_config()
        has_token = bool(self._get_bearer_token())
        with self._lock:
            st = dict(self._state)
        st["config"] = cfg
        st["has_communityz_token"] = has_token
        st["enhanced_active"] = bool(self._is_enhanced_active())
        return st

    def configure(
        self,
        *,
        enabled: bool | None = None,
        channels: list[str] | None = None,
        poll_interval_sec: float | None = None,
        allow_web_send: bool | None = None,
    ) -> dict[str, Any]:
        cfg = save_chat_bridge_config(
            enabled=enabled,
            channels=channels,
            poll_interval_sec=poll_interval_sec,
            allow_web_send=allow_web_send,
        )
        with self._lock:
            self._last_digest = ""
        if cfg["enabled"]:
            self.start()
        else:
            self.stop()
        return self.get_status()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._state["running"] = True
            self._state["last_error"] = ""
            t = threading.Thread(target=self._run_loop, name="HeinZ-ChatBridgeRelay", daemon=True)
            self._thread = t
            t.start()

    def stop(self) -> None:
        self._stop_evt.set()
        with self._lock:
            self._state["running"] = False
            self._state["connected"] = False

    def run_once(self) -> dict[str, Any]:
        cfg = load_chat_bridge_config()
        if not cfg.get("enabled"):
            return {"ok": False, "skipped": "disabled"}
        if not self._is_enhanced_active():
            with self._lock:
                self._state["connected"] = False
                self._state["last_error"] = "Enhanced Mode inactive."
            return {"ok": False, "skipped": "enhanced_inactive"}
        token = self._get_bearer_token()
        if not token:
            with self._lock:
                self._state["connected"] = False
                self._state["last_error"] = "Sign in to CommunityZ to enable Web Chat Bridge."
            return {"ok": False, "skipped": "no_token"}
        pid = self._get_target_pid()
        if not pid:
            with self._lock:
                self._state["connected"] = False
                self._state["last_error"] = "No live Last Z client detected."
            return {"ok": False, "skipped": "no_client"}

        channels = list(cfg.get("channels") or [])
        if not channels:
            with self._lock:
                self._state["connected"] = False
                self._state["last_error"] = "No channels selected for Web Chat Bridge."
            return {"ok": False, "skipped": "no_channels"}

        snap = fetch_live_chat_snapshot(
            pid,
            room_ids_for_msgs=["*"],
            max_rooms=25,
            max_msgs_per_room=50,
            allowed_categories=channels,
            eval_fn=self._eval_fn,
        )
        if not snap.get("ok"):
            err = str(snap.get("error") or "Chat snapshot failed")
            with self._lock:
                self._state["connected"] = False
                self._state["last_error"] = err
            return {"ok": False, "error": err}

        rooms = snap.get("rooms") or []
        messages = snap.get("messages") or {}
        cat_map = {str(r.get("roomId") or ""): str(r.get("category") or "") for r in rooms if isinstance(r, dict)}
        with self._lock:
            self._room_cat_map = cat_map

        digest_parts = [
            f"{r.get('roomId')}:{r.get('lastSeqId')}:{r.get('msgCount')}"
            for r in rooms
            if isinstance(r, dict)
        ]
        digest = "|".join(digest_parts)
        now_s = time.monotonic()
        should_push = (digest != self._last_digest) or ((now_s - self._last_push_ts) >= 12.0)

        if should_push:
            payload = {
                "playerUid": str(snap.get("playerUid") or ""),
                "playerName": str(snap.get("playerName") or ""),
                "allianceTag": str(snap.get("allianceTag") or ""),
                "serverId": int(snap.get("serverId") or 0),
                "ownedEmojis": list(snap.get("ownedEmojis") or [1, 2, 3, 4, 5, 6, 7]),
                "specialRooms": snap.get("specialRooms") if isinstance(snap.get("specialRooms"), dict) else {},
                "channels": channels,
                "allowWebSend": bool(cfg.get("allow_web_send", True)),
                "rooms": rooms,
                "messages": messages,
            }
            push_res = self._api_request(
                "POST",
                "/api/chat-bridge/push",
                body=payload,
                bearer_token=token,
                timeout=8.0,
            )
            if not push_res.get("ok"):
                err = str(push_res.get("error") or "CommunityZ relay push failed")
                with self._lock:
                    self._state["connected"] = False
                    self._state["last_error"] = err
                return {"ok": False, "error": err}
            self._last_digest = digest
            self._last_push_ts = now_s
            with self._lock:
                self._state["connected"] = True
                self._state["last_error"] = ""
                self._state["last_push_at"] = int(time.time() * 1000)
                self._state["bridged_rooms"] = len(rooms)
                self._state["player_name"] = str(snap.get("playerName") or "")
                self._state["server_id"] = int(snap.get("serverId") or 0)

        # Pull and deliver outbound web-composed messages
        pull_res = self._api_request(
            "POST",
            "/api/chat-bridge/pull-outbox",
            body={},
            bearer_token=token,
            timeout=6.0,
        )
        delivered = 0
        if pull_res.get("ok"):
            items = pull_res.get("items") or []
            acks: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                oid = str(item.get("id") or "")
                action = str(item.get("action") or "send").strip().lower()
                rid = str(item.get("roomId") or "").strip()
                txt = str(item.get("text") or "")
                seq_val = int(item.get("seqId") or 0)
                if not oid:
                    continue
                if not cfg.get("allow_web_send", True):
                    acks.append({"id": oid, "status": "failed", "error": "Web actions are disabled on desktop."})
                    continue
                rcat = cat_map.get(rid, "")
                if rcat not in channels:
                    acks.append(
                        {
                            "id": oid,
                            "status": "failed",
                            "error": f"Room channel ({rcat or 'unknown'}) is not opted into Web Chat Bridge.",
                        }
                    )
                    continue
                if action == "revert":
                    sres = revert_chat_message(pid, rid, seq_val, eval_fn=self._eval_fn)
                elif action == "sticker":
                    sres = send_chat_sticker(
                        pid,
                        rid,
                        int(item.get("emojiId") or 0),
                        param=int(item.get("param") or 0),
                        eval_fn=self._eval_fn,
                    )
                elif action == "image":
                    sres = send_chat_image_base64(
                        pid,
                        rid,
                        str(item.get("imageBase64") or ""),
                        eval_fn=self._eval_fn,
                    )
                elif action == "card_action":
                    sres = trigger_chat_card_action(
                        pid,
                        rid,
                        seq_val,
                        str(item.get("cardAction") or "snap"),
                        x=int(item.get("x") or 0),
                        y=int(item.get("y") or 0),
                        state_id=int(item.get("stateId") or 0),
                        rally_uuid=str(item.get("rallyUuid") or ""),
                        eval_fn=self._eval_fn,
                    )
                else:
                    sres = send_chat_message(pid, rid, txt, eval_fn=self._eval_fn)
                if sres.get("ok"):
                    delivered += 1
                    acks.append({"id": oid, "status": "sent", "error": ""})
                    self._last_digest = ""
                else:
                    acks.append(
                        {
                            "id": oid,
                            "status": "failed",
                            "error": str(sres.get("error") or "In-game send failed"),
                        }
                    )
            if acks:
                self._api_request(
                    "POST",
                    "/api/chat-bridge/ack",
                    body={"acks": acks},
                    bearer_token=token,
                    timeout=6.0,
                )
                with self._lock:
                    self._state["relayed_outbox_count"] = int(self._state.get("relayed_outbox_count", 0)) + delivered

        return {"ok": True, "bridged_rooms": len(rooms), "delivered": delivered}

    def _run_loop(self) -> None:
        self._log("INFO", "[Chat Bridge] CommunityZ Web Chat Relay started.")
        while not self._stop_evt.is_set():
            cfg = load_chat_bridge_config()
            if not cfg.get("enabled"):
                break
            try:
                self.run_once()
            except Exception as exc:
                with self._lock:
                    self._state["connected"] = False
                    self._state["last_error"] = str(exc)
            interval = float(cfg.get("poll_interval_sec") or 2.5)
            self._stop_evt.wait(max(1.5, min(15.0, interval)))
        with self._lock:
            self._state["running"] = False
            self._state["connected"] = False
        self._log("INFO", "[Chat Bridge] CommunityZ Web Chat Relay stopped.")
