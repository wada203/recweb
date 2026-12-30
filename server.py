"""RecWeb: LAN web app for Sony BDZ recorder control. Stdlib only.

Run:  python3 server.py [config.json]
Serves the SPA on bind_ip:http_port from config.json (default 0.0.0.0:8100)
and proxies recorder APIs.
"""
import json
import os
import re
import sys
import threading
import traceback
import urllib.parse
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from recorder import (JST, DATA, Recorder, RecorderError, NotRegistered,  # noqa: E402
                      REMOTE_KEYS, QUALITIES, CONDITIONS, WAVE_BY_TYPE)

CONFIG_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

try:
    REC = Recorder.load(CONFIG_PATH)
except RecorderError as e:
    sys.exit(f"RecWeb: {e.desc}")
except (OSError, json.JSONDecodeError) as e:
    sys.exit(f"RecWeb: 設定ファイルの読み込みに失敗: {e}")

# ---------- small JSON stores ----------


def _store(name):
    os.makedirs(DATA, exist_ok=True)
    return os.path.join(DATA, name)


def load_store(name, default):
    path = _store(name)
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            pass
    return default


def save_store(name, value):
    path = _store(name)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---------- helpers ----------


def parse_start(s):
    """'2026-12-30T07:30:00+0900' -> datetime JST (None on failure)."""
    try:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=JST)
    except (ValueError, TypeError):
        return None


def schedule_view(s):
    st = parse_start(s.get("scheduledStartDateTime", ""))
    dur = int(s.get("scheduledDuration", "0") or 0)
    ch = s.get("channel") or {}
    bt = ch.get("broadcastingType")
    creator = s.get("reservationCreatorID", "")
    return {
        "id": s.get("_id", ""),
        "title": s.get("title", ""),
        "start": s.get("scheduledStartDateTime", ""),
        "startSort": st.isoformat() if st else "",
        "duration": dur,
        "condition": s.get("scheduledConditionID", ""),
        "wave": WAVE_BY_TYPE.get(int(bt) if bt and bt.isdigit() else -1, bt),
        "serviceId": ch.get("serviceId", ""),
        "quality": s.get("desiredQualityMode", ""),
        "destination": s.get("recordDestinationID", "HDD"),
        "creator": {"1100": "おまかせ・まる録", "2200": "アプリ", "2100": "本体"}.get(creator, creator),
        "recording": s.get("recordingFlag", "0") == "1",
        "protected": s.get("mediaRemainAlertID", "") not in ("", "0"),
        "size": s.get("recordSize", ""),
        "conflictId": s.get("conflictID", "0"),
        "raw": s,
    }


def title_view(t):
    st = parse_start(t.get("scheduledStartDateTime", ""))
    ch = t.get("channel") or {}
    bt = ch.get("broadcastingType")
    lpt = t.get("lastPlaybackTime") or {}
    return {
        "id": t.get("_id", ""),
        "title": t.get("title", ""),
        "start": t.get("scheduledStartDateTime", ""),
        "startSort": st.isoformat() if st else "",
        "duration": int(t.get("scheduledDuration", "0") or 0),
        "size": int(t.get("recordSize", "0") or 0),          # MB
        "wave": WAVE_BY_TYPE.get(int(bt) if bt and bt.isdigit() else -1, bt),
        "serviceId": ch.get("serviceId", ""),
        "protected": t.get("titleProtectFlag", "0") == "1",
        "isNew": t.get("titleNewFlag", "0") == "1",
        "recording": t.get("recordingFlag", "0") == "1",
        "destination": t.get("recordDestinationID", "HDD"),
        "lastPlayback": lpt.get("value", ""),
        "watched": t.get("titleNewFlag", "0") != "1" and bool(lpt.get("value")),
        "creator": t.get("reservationCreatorID", ""),
    }


GROUP_PATTERNS = [
    re.compile(r"\s*[#＃]\s*\d+(\s*[-–—〜~～]\s*\d+)?\s*$"),
    re.compile(r"\s*第\d+話\s*$"),
    re.compile(r"\s*第\d+\s*[-–—〜~～]\s*\d+話\s*$"),
    re.compile(r"\s*[（(]\d+[)）]\s*$"),
    re.compile(r"\s*\d+/\d+\s*$"),
    re.compile(r"\s*(前編|後編|最終回|最終話|完)\s*$"),
]

# Minimum prefix lengths for base-name cuts. Short prefixes like 「アニメ」 are
# block markers and 「劇団」-style fragments are not program names, so they
# don't get cut; a prefix that starts with an opening bracket is never a name.
MARKER_CUT_MIN = 3
SPACE_CUT_MIN = 4
HALF_CUT_MIN = 5


def _valid_base(prefix, minlen):
    p = prefix.strip("　 \t")
    if len(p) < minlen:
        return None
    if p[0] in "『「（([｛{":
        return None
    return p


def group_key(title):
    """Derive the series/program base name the way the recorder groups titles.

    The device groups recordings by series metadata that is not exposed over the
    LAN API, so approximate it from title formatting:
      1. strip trailing episode markers (第N話, #N-M, (N), 前編, ...)
      2. cut at the episode separator that appears first:
         ▼  → always cuts there (new-format titles, e.g. ブラタモリ　地点▼...)
         「 → cuts there, unless a full-width space comes earlier (then the
              space wins: 英雄たちの選択　…実録「…」 → 英雄たちの選択)
         ▽  → cuts there (keeps ▽-format titles separate)
         full-width space / half-width space → cut if prefix looks like a
              program name (length thresholds); half-width also tries the
              second token so multi-word names survive (真・侍伝 YAIBA)
    """
    t = title.strip()
    for pat in GROUP_PATTERNS:
        t2 = pat.sub("", t).strip()
        if t2:
            t = t2
    i_dn, i_br, i_tri = t.find("▼"), t.find("「"), t.find("▽")
    i_fw, i_hw = t.find("　"), t.find(" ")
    base = None
    if i_dn >= 0:
        base = _valid_base(t[:i_dn], MARKER_CUT_MIN)
    elif i_br >= 0 and 0 <= i_fw < i_br:
        base = _valid_base(t[:i_fw], SPACE_CUT_MIN)
    elif i_br >= 0:
        base = _valid_base(t[:i_br], MARKER_CUT_MIN)
    elif i_tri >= 0:
        base = _valid_base(t[:i_tri], MARKER_CUT_MIN)
    elif i_fw >= 0:
        base = _valid_base(t[:i_fw], SPACE_CUT_MIN)
    elif i_hw >= 0:
        parts = t.split(" ", 2)
        base = _valid_base(parts[0], HALF_CUT_MIN)
        if base is None and len(parts) == 3:
            base = _valid_base(parts[0] + " " + parts[1], HALF_CUT_MIN)
    if base:
        return base
    return t or title


# ---------- API ----------


def api_status():
    schedules = REC.schedule_list()
    titles_raw = REC.title_list()
    media = REC.media_info("HDD")
    m = dict(re.findall(r"<(\w+)>([^<]*)</\1>", media))
    disk = {"totalMB": int(m.get("total", 0) or 0), "remainMB": int(m.get("remain", 0) or 0),
            "name": m.get("name", "")}
    disk["usedMB"] = max(disk["totalMB"] - disk["remainMB"], 0)
    disk["freePct"] = round(disk["remainMB"] * 100.0 / disk["totalMB"], 1) if disk["totalMB"] else None
    views = [schedule_view(s) for s in schedules]
    tviews = [title_view(t) for t in titles_raw]
    # 表示対象は「本体が重複状態と判定しているもの」だけ（conflictID が非ゼロのマーク）。
    # 本体は同時に録画可能な番組数までの時間重複（2番組まで等）を正常と扱うため、
    # 単なる時間の重なりでは作らない。相手表示もマーク付き的同士の間のみ。
    def _marked(s):
        try:
            return int(s.get("conflictID") or 0) > 0
        except (TypeError, ValueError):
            return False

    def _span(s):
        try:
            start = datetime.fromisoformat(s.get("scheduledStartDateTime", ""))
        except ValueError:
            return None
        try:
            dur = int(float(s.get("scheduledDuration") or 0))
        except ValueError:
            dur = 0
        return (start, start + timedelta(seconds=dur))

    marked = [s for s in schedules if _marked(s)]
    mspans = [(s, _span(s)) for s in marked]
    conflicts = []
    for s, sp in mspans:
        partners = []
        if sp:
            for o, op in mspans:
                if o is s or not op:
                    continue
                if sp[0] < op[1] and op[0] < sp[1]:  # time overlap
                    partners.append({"id": o.get("_id"), "title": o.get("title", ""),
                                     "start": o.get("scheduledStartDateTime", "")})
        conflicts.append({"id": s.get("_id"), "title": s.get("title", ""),
                          "start": s.get("scheduledStartDateTime", ""),
                          "partners": partners})
    play = REC.play_status()
    pm = dict(re.findall(r"<(\w+)>([^<]*)</\1>", play))
    facts = REC.facts() or {}
    notices = []
    rec_now = [s for s in schedules if s.get("recordingFlag") == "1"]
    for s in rec_now:
        notices.append({"kind": "recording", "text": f"録画中: {s.get('title', '')}"})
    unwatched = [t for t in tviews if t["isNew"]]
    if unwatched:
        notices.append({"kind": "info", "text": f"未視聴の録画が {len(unwatched)} 件あります"})
    if disk["freePct"] is not None and disk["freePct"] < 10:
        notices.append({"kind": "warn", "text": f"空き容量が少なくなっています（残り {disk['freePct']}%）"})
    if conflicts:
        notices.append({"kind": "warn", "text": f"重複している予約が {len(conflicts)} 件あります"})
    return {
        "device": {"name": REC.friendly(), "host": REC.host, "firmware": facts.get("firmware", ""),
                   "mac": facts.get("mac", "")},
        "power": {"powerstatus": pm.get("powerstatus", ""), "playstatus": pm.get("playstatus", "")},
        "disk": disk,
        "schedules": views,
        "conflicts": conflicts,
        "notices": notices,
        "titleCount": len(tviews),
    }


def spec_to_elements(spec):
    start = spec["start"]  # ISO with +09:00
    if not re.search(r"\+09:00$", start):
        raise RecorderError(402, "開始時刻は +09:00 形式で指定してください")
    return REC.build_elements(
        title=spec.get("title") or "手動予約",
        start_iso=start,
        duration_sec=int(spec.get("durationSec") or 0),
        condition=spec.get("condition") or "1",
        wave=spec.get("wave") or "TRD",
        service_id=spec.get("serviceId"),
        quality=int(spec.get("quality") or 250),
        destination=spec.get("destination") or "HDD",
        event_id=spec.get("eventId"),
    )


def api_check_conflicts(spec):
    elements = spec_to_elements(spec)
    conf = REC.conflict_list(elements)
    return {"conflicts": [schedule_view(c) for c in conf]}


def api_create(spec, force=False):
    elements = spec_to_elements(spec)
    if not force:
        conf = REC.conflict_list(elements)
        if conf:
            return {"status": 409,
                    "body": {"needConfirm": True, "conflicts": [schedule_view(c) for c in conf]}}
    rid = REC.create_reservation(elements)
    return {"status": 200, "body": {"created": rid}}


def api_delete_schedules(ids):
    results = []
    latest = {s.get("_id"): s for s in REC.schedule_list()}
    for sid in ids:
        s = latest.get(sid)
        try:
            if s is None:
                raise RecorderError(804, "予約が見つかりません（削除済みの可能性）")
            if s.get("reservationCreatorID") == "1100":
                rid = REC.delete_reservation_by_match(
                    (s.get("channel") or {}).get("serviceId", ""),
                    s.get("scheduledStartDateTime", "")[:16])
                results.append({"id": sid, "ok": True, "deletedId": rid})
            else:
                REC.delete_reservation(sid)
                results.append({"id": sid, "ok": True})
        except RecorderError as e:
            results.append({"id": sid, "ok": False, "error": f"{e.code}: {e.desc}"})
    return {"results": results}


def api_delete_titles(ids):
    results = []
    for tid in ids:
        try:
            REC.delete_title(tid)
            results.append({"id": tid, "ok": True})
        except RecorderError as e:
            print(f"[titles/delete] id={tid} code={e.code} device={e.desc}", flush=True)
            msg = {877: "保護中のため削除できません", 820: "タイトルが見つかりません"}.get(e.code, str(e))
            results.append({"id": tid, "ok": False, "error": msg})
    return {"results": results}


def api_update_title(body):
    tid = body["id"]
    elements = REC.build_title_update(
        tid,
        title=body.get("title"),
        protected=body.get("protected"),
        is_new=body.get("isNew"),
        marking=body.get("marking"),
    )
    REC.update_title(elements)
    return {"ok": True}


def api_play(title_id):
    """録画タイトルを本体のHDMI出力で再生する（常に先頭から）。
    本体がスタンバイ／オフの場合は自動的に電源ONしてから再生する。"""
    if not title_id:
        raise RecorderError(402, "タイトルが指定されていません")
    woken = False
    if REC.power_status() != "PowerOn":
        if not REC.wake_up():
            raise RecorderError(880, "電源ON待機がタイムアウトしました。「電源ON」ボタンで起動后再試行してください")
        woken = True
    try:
        REC.play_title(title_id)
    except RecorderError as e:
        if e.code == 820:
            raise RecorderError(820, "タイトルが見つかりません（削除済みの可能性）") from None
        raise
    info = REC.play_info()
    return {"played": title_id, "woken": woken, "playstatus": info.get("playstatus", "")}


def api_remote_key(key):
    """リモコンキーを送信する（実機検証済みキーのみ受け付ける）。
    再生中の停止・一時停止・早送り・巻き戻し等に使用。Stopped状態で
    PLAY を送ると、最後に再生した録画を続きの位置から再開する。"""
    k = (key or "").strip().upper()
    if k not in REMOTE_KEYS:
        raise RecorderError(402, f"キーを解釈できません: {key!r}（有効なキー: {', '.join(REMOTE_KEYS)}）")
    p = REC.power_status()
    if p != "PowerOn":
        raise RecorderError(880, f"本体の電源状態が「{p or '到達不可'}」のため送信できません。先に電源ONしてください")
    REC.input_remote_key(k)
    info = REC.play_info()
    return {"key": k, "playstatus": info.get("playstatus", "")}


def api_prefrec_create(body):
    elements = REC.build_prefrec_elements(
        keyword=body.get("keyword", ""),
        quality=int(body.get("quality") or 250),
        destination=body.get("destination") or "HDD",
        time_scope=body.get("timeScope") or "ALL",
        broadcast_scope=body.get("broadcastScope") or "ALL",
    )
    sid = REC.prefrec_create(elements)
    created = load_store("created_prefrec.json", [])
    if sid and sid not in created:
        created.append(sid)
        save_store("created_prefrec.json", created)
    return {"created": sid}


def api_prefrec_update(body):
    sid = body.get("id")
    created = load_store("created_prefrec.json", [])
    if sid not in created:
        raise RecorderError(403, "本体で作られた条件は編集できません（本体の画面で編集してください）")
    cur = None
    for o in REC.prefrec_list():
        if o.get("_id") == sid:
            cur = o
            break
    if cur is None:
        raise RecorderError(892, "条件が見つかりません（本体側で変更された可能性）")
    elements = REC.build_prefrec_elements(
        keyword=body.get("keyword") or (cur.get("searchSetting") or {}).get("keyword", ""),
        quality=int(body.get("quality") or int(cur.get("desiredQualityMode", "250") or 250)),
        destination=body.get("destination") or cur.get("recordDestinationID", "HDD"),
        time_scope=body.get("timeScope") or "ALL",
        broadcast_scope=body.get("broadcastScope") or "ALL",
        setting_id=sid,
    )
    new_sid = REC.prefrec_update(elements, sid)
    created.remove(sid)
    if new_sid:
        created.append(new_sid)
    save_store("created_prefrec.json", created)
    return {"ok": True, "newId": new_sid}


def api_prefrec_delete(sid):
    try:
        REC.prefrec_delete(sid)
    except RecorderError as e:
        if e.code == 892:
            return {"ok": True, "note": "条件は既に存在しませんでした"}
        raise
    created = load_store("created_prefrec.json", [])
    if sid in created:
        created.remove(sid)
        save_store("created_prefrec.json", created)
    return {"ok": True}


def api_keywords_add(q):
    kws = load_store("keywords.json", [])
    q = q.strip()
    if q and q not in [k["q"] for k in kws]:
        kws.insert(0, {"q": q, "ts": datetime.now(JST).isoformat()})
        kws = kws[:50]
        save_store("keywords.json", kws)
    return {"keywords": kws}


def api_keywords_delete(q):
    kws = [k for k in load_store("keywords.json", []) if k["q"] != q]
    save_store("keywords.json", kws)
    return {"keywords": kws}


# ---------- HTTP handler ----------


class Handler(BaseHTTPRequestHandler):
    server_version = "RecWeb/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # クライアントが応答受領前に切断（リロード／閉鎖等）— サーバーエラーではない

    def _json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        try:
            self._route("GET")
        except NotRegistered:
            self._send(403, {"error": "recorder-not-registered",
                             "message": "レコーダーのクライアント登録が必要です。本体［設定］＞［通信設定］＞［ホームサーバー設定］＞［未登録機器一覧］から登録してください。"})
        except RecorderError as e:
            self._send(502, {"error": "recorder-error", "code": e.code, "message": e.desc})
        except Exception:
            traceback.print_exc()
            self._send(500, {"error": "internal"})

    def do_POST(self):
        try:
            self._route("POST")
        except NotRegistered:
            self._send(403, {"error": "recorder-not-registered",
                             "message": "レコーダーのクライアント登録が必要です。"})
        except RecorderError as e:
            self._send(502, {"error": "recorder-error", "code": e.code, "message": e.desc})
        except Exception:
            traceback.print_exc()
            self._send(500, {"error": "internal"})

    def _route(self, method):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        q = lambda k, d="": (qs.get(k, [d])[0])  # noqa: E731

        if method == "GET" and path == "/api/status":
            return self._send(200, api_status())
        if method == "GET" and path == "/api/schedules":
            schedules = REC.schedule_list()
            views = [schedule_view(s) for s in schedules]
            conflicts = [v for v in views if v.get("conflictId") not in ("", "0", None)]
            return self._send(200, {"schedules": views, "conflicts": conflicts})
        if method == "GET" and path.startswith("/api/schedule/"):
            sid = urllib.parse.unquote(path.rsplit("/", 1)[-1])
            for s in REC.schedule_list():
                if s.get("_id") == sid:
                    return self._send(200, {"info": s})
            return self._send(404, {"error": "予約が見つかりません（削除された可能性）"})
        if method == "POST" and path == "/api/schedules/delete":
            body = self._json_body()
            return self._send(200, api_delete_schedules(body.get("ids", [])))
        if method == "POST" and path == "/api/reservations/check":
            body = self._json_body()
            return self._send(200, api_check_conflicts(body.get("spec", body)))
        if method == "POST" and path == "/api/reservations":
            body = self._json_body()
            r = api_create(body.get("spec", body), force=bool(body.get("force")))
            return self._send(r["status"], r["body"])
        if method == "GET" and path == "/api/channels":
            wave = q("wave", "TRD")
            return self._send(200, {"channels": REC.live_channels(wave), "wave": wave})
        if method == "GET" and path == "/api/epg/services":
            wave = q("wave", "TRD")
            svcs = REC.epg_services(wave, refresh=q("refresh") == "1")
            out = [{"serviceId": sid, "name": v["name"], "programCount": len(v["programs"])}
                   for sid, v in sorted(svcs.items())]
            return self._send(200, {"services": out, "wave": wave})
        if method == "GET" and path == "/api/epg/days":
            wave = q("wave", "TRD")
            svcs = REC.epg_services(wave)
            days = set()
            for v in svcs.values():
                for pr in v["programs"]:
                    days.add(pr["start"][:10])
            return self._send(200, {"days": sorted(days)})
        if method == "GET" and path == "/api/epg/programs":
            wave = q("wave", "TRD")
            sid = int(q("service"), 0)
            date = q("date")
            svcs = REC.epg_services(wave)
            svc = svcs.get(sid)
            if svc is None:
                return self._send(404, {"error": "unknown service"})
            progs = [p for p in svc["programs"] if p["start"][:10] == date and not p["ref"]]
            return self._send(200, {"serviceName": svc["name"], "programs": progs})
        if method == "GET" and path == "/api/epg/search":
            kw = q("q")
            if not kw.strip():
                return self._send(400, {"error": "q required"})
            hits = REC.epg_search(kw, limit=int(q("limit", "100")))
            api_keywords_add(kw)
            return self._send(200, {"results": hits, "keywords": load_store("keywords.json", [])})
        if method == "GET" and path == "/api/keywords":
            return self._send(200, {"keywords": load_store("keywords.json", [])})
        if method == "POST" and path == "/api/keywords":
            return self._send(200, api_keywords_add(self._json_body().get("q", "")))
        if method == "POST" and path == "/api/keywords/delete":
            return self._send(200, api_keywords_delete(self._json_body().get("q", "")))
        if method == "GET" and path == "/api/prefrec":
            rules = []
            created = load_store("created_prefrec.json", [])
            for o in REC.prefrec_list():
                ss = o.get("searchSetting") or {}
                rules.append({
                    "id": o.get("_id", ""),
                    "name": ss.get("name", "") or o.get("name", ""),
                    "keyword": ss.get("keyword", ""),
                    "timeScope": ss.get("timeScope", ""),
                    "broadcastScope": ss.get("broadcastTypeScope", ""),
                    "quality": o.get("desiredQualityMode", ""),
                    "qualityAdvanced": o.get("desiredQualityModeForAdvanced", ""),
                    "destination": o.get("recordDestinationID", "HDD"),
                    "editable": o.get("_id", "") in created,
                })
            return self._send(200, {"rules": rules})
        if method == "POST" and path == "/api/prefrec":
            return self._send(200, api_prefrec_create(self._json_body()))
        if method == "POST" and path == "/api/prefrec/update":
            return self._send(200, api_prefrec_update(self._json_body()))
        if method == "POST" and path == "/api/prefrec/delete":
            return self._send(200, api_prefrec_delete(self._json_body().get("id", "")))
        if method == "GET" and path == "/api/titles":
            tvs = [title_view(t) for t in REC.title_list()]
            for t in tvs:
                t["group"] = group_key(t["title"])
            return self._send(200, {"titles": tvs})
        if method == "POST" and path == "/api/titles/delete":
            return self._send(200, api_delete_titles(self._json_body().get("ids", [])))
        if method == "POST" and path == "/api/titles/update":
            return self._send(200, api_update_title(self._json_body()))
        if method == "POST" and path == "/api/play":
            return self._send(200, api_play(self._json_body().get("id", "")))
        if method == "POST" and path == "/api/remote_key":
            return self._send(200, api_remote_key(self._json_body().get("key", "")))
        if method == "GET" and path == "/api/config":
            return self._send(200, {"qualities": QUALITIES, "conditions": CONDITIONS,
                                    "clientName": REC.client})
        if method == "POST" and path == "/api/wake":
            online = REC.wake_up()
            return self._send(200, {"online": online, "mac": REC.wol_mac or ""})
        if method == "GET":
            return self._serve_static(path)
        self._send(404, {"error": "not found"})

    def _serve_static(self, path):
        if path == "/":
            path = "/index.html"
        fname = os.path.normpath(path).lstrip("/\\")
        full = os.path.join(STATIC, fname)
        if not os.path.abspath(full).startswith(os.path.abspath(STATIC)) or not os.path.isfile(full):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        ctype = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
                 "css": "text/css; charset=utf-8", "json": "application/json",
                 "svg": "image/svg+xml", "png": "image/png", "ico": "image/x-icon"}.get(
                     fname.rsplit(".", 1)[-1], "application/octet-stream")
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)


def main():
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    port = cfg.get("http_port", 8100)
    bind_ip = cfg.get("bind_ip", "0.0.0.0")
    httpd = ThreadingHTTPServer((bind_ip, port), Handler)
    print(f"RecWeb listening on {bind_ip}:{port} (recorder {REC.host})", flush=True)
    threading.Thread(target=REC.description, daemon=True).start()
    httpd.serve_forever()


if __name__ == "__main__":
    main()