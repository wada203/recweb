"""BDZ recorder device client: SOAP control, EPG decode, Wake-on-LAN.

Standard library only. All device requests are serialized with a lock
(the recorder answers 503 to parallel requests).
"""
import html
import json
import os
import random
import re
import socket
import struct
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

XSRS_TYPE = "urn:schemas-xsrs-org:service:X_ScheduledRecording:2"
PVR_TYPE = "urn:schemas-s-bras-org:service:X_PvrControl:1"
CDS_TYPE = "urn:schemas-upnp-org:service:ContentDirectory:1"
XSRS_NS = "urn:schemas-xsrs-org:metadata-1-0/x_srs/"

# broadcastingType: terrestrial=2, BS=3, 110degCS=4, BS4K=23, CS4K=24
WAVE_BY_TYPE = {2: "TRD", 3: "BS", 4: "CS", 23: "ADVBSD", 24: "ADVCS"}
TYPE_BY_WAVE = {"TRD": 2, "BS": 3, "CS": 4, "ADVBSD": 23, "ADVCS": 24}

# 実機検証済み（BDZ-ZW1700, fw 34.008）のリモコンキー。本体はキー名を厳格検証
# するため（未対応キーはエラー803）、検証済みのキーのみ送信する。Webサーバーと
# MCPサーバーの共通定義。FFは連打で加速（PLAYで正常速度に戻る）、REPLAYは少し
# 戻る（約-10秒）、FRは早戻し（約12倍速）、SKIPは約15〜17秒前進、BACKは停止。
# Stopped状態でPLAYを送ると、最後に再生した録画をresumePointから再開する
# （続きから再生。TitleIDは不要で「最後に再生したタイトル」専用）。
REMOTE_KEYS = ("PLAY", "PAUSE", "PLAY_STOP", "FF", "REPLAY", "FR", "SKIP", "NEXT", "PREV", "BACK")

QUALITIES = [
    (100, "DR"), (210, "XR"), (220, "XSR"), (230, "SR"),
    (240, "LSR"), (250, "LR"), (260, "ER"), (270, "EER"),
]

CONDITIONS = [("1", "単発"), ("d", "毎日"), ("w1", "毎週月"), ("w2", "毎週火"), ("w3", "毎週水"),
              ("w4", "毎週木"), ("w5", "毎週金"), ("w6", "毎週土"), ("w7", "毎週日")]

EPG_FILES = {"TRD": "EPG_TRDEPG_FILE.dat", "BS": "EPG_BSEPG_FILE.dat", "CS": "EPG_CSEPG_FILE.dat"}
EPG_TTL = 30 * 60  # seconds


class RecorderError(Exception):
    def __init__(self, code, desc):
        self.code, self.desc = code, desc
        super().__init__(f"{code}: {desc}")


class NotRegistered(RecorderError):
    def __init__(self):
        super().__init__(403, "クライアント機器が未登録です。本体の［設定］＞［通信設定］＞［ホームサーバー設定］＞［未登録機器一覧］で登録してください。")


def _be16(b, i): return (b[i] << 8) | b[i + 1]


def _be32(b, i): return struct.unpack_from(">I", b, i)[0]


_PUA = re.compile(r"[\ue000-\uf8ff]")

def _clean(b):
    s = b.decode("utf-8", "replace").replace("\x00", "")
    return _PUA.sub("", s).strip()


def discover_host(timeout=6.0):
    """SSDPでLAN内のBDZレコーダーを探し、IPアドレスを返す（見つからなければNone）。

    239.255.255.250:1900 へ M-SEARCH（ST: MediaServer:1）を送り、応答の
    description.xml を取得して本体を判定する（BDZ/Sonyレコーダーのサービス型
    schemas-xsrs-org / schemas-s-bras-org、または機種名にBDZを含む）。
    同一セグメント上の機器だけが対象。
    """
    msg = ("\r\n".join([
        "M-SEARCH * HTTP/1.1",
        "Host: 239.255.255.250:1900",
        'Man: "ssdp:discover"',
        "St: urn:schemas-upnp-org:device:MediaServer:1",
        "MX: 3", "", "",
    ])).encode("ascii")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return None
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(1.0)
    seen = set()
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            m = re.search(r"LOCATION:\s*(\S+)", data.decode("utf-8", "replace"), re.IGNORECASE)
            if not m:
                continue
            loc = m.group(1)
            ip = addr[0]
            if ip in seen:
                continue
            seen.add(ip)
            try:
                with urllib.request.urlopen(loc, timeout=2) as r:
                    text = r.read(200000).decode("utf-8", "replace")
            except OSError:  # HTTPError等もここに来る（URLErrorはOSErrorのサブクラス）
                continue
            if ("schemas-xsrs-org" in text or "schemas-s-bras-org" in text
                    or "BDZ" in text):
                return ip
    finally:
        sock.close()
    return None


class Recorder:
    def __init__(self, host, client_name="RecWeb", wol_mac=None):
        self.host = host
        self.port = 64220
        self.epg_port = 60151
        self.client = f'av=5.0; mn="{client_name}";'
        self.lock = threading.RLock()         # serialize every device request (reentrant: facts() wraps call())
        self.wol_mac = wol_mac                # cached; filled from X_GetPrivateIp / UDN
        self._desc = None
        self._facts = None
        self._epg = {}                        # wave -> {"loaded": ts, "services": {sid: {...}}}

    # ---------- low level ----------

    def _http(self, url, data=None, headers=None, timeout=10):
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        req.add_header("X-AV-Client-Info", self.client)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()

    def _wol(self):
        if not self.wol_mac:
            return False
        mac = bytes.fromhex(self.wol_mac.replace(":", "").replace("-", ""))
        pkt = b"\xff" * 6 + mac * 16
        # 送信先: 制限ブロードキャスト＋設定hostから導出した/24サブネットのブロードキャスト
        targets = ["255.255.255.255"]
        parts = self.host.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            sub = ".".join(parts[:3]) + ".255"
            if sub not in targets:
                targets.append(sub)
        for target in targets:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(pkt, (target, 9))
                s.close()
            except OSError:
                pass
        return True

    def power_status(self):
        """powerstatus 文字列。本体到達不可なら '' 。"""
        try:
            return self.play_info().get("powerstatus", "")
        except (OSError, RecorderError):
            return ""

    def wake_up(self, wait_sec=120):
        """本体を電源ONし、powerstatus が PowerOn になるまで待機する。

        ネットワークスタンバイ中（PowerInternalOn、SOAP到達可）は
        X_PowerControl(Operation=on) で直接電源を入れる（WoLは不要）。
        完全オフ（到達不可）のときだけ Wake-on-LAN のマジックパケットを送る。
        """
        deadline = time.time() + wait_sec
        status = self.power_status()
        if status:
            if status != "PowerOn":
                try:
                    self.call("/X_PvrControl", PVR_TYPE, "X_PowerControl", [("Operation", "on")])
                except RecorderError as e:
                    if e.code != 803:  # 803: すでに電源ON
                        raise
        elif not self.wol_mac:
            raise RecorderError(0, "MAC住所が未設定のためWake-on-LANできません（config.jsonのmac設定か、オンライン時に本体へMAC取得を依頼してください）")
        # PowerOn になるまで待機（起動遷移中は powerstatus=PowerTransingOn）。
        # power_status は高速パス（失敗時に WoL を送らない）になったため、
        # 到達不可のときはここで明示的に WoL を送り・再送する。
        if not status:
            self._wol()
        while time.time() < deadline:
            s = self.power_status()
            if s == "PowerOn":
                self._facts = None  # refetch on next status
                return True
            if not s:  # まだ到達不可 → WoL 再送
                self._wol()
            time.sleep(5)
        return False

    def _soap_raw(self, control, stype, action, args, timeout=10):
        inner = "".join(f"<{k}>{html.escape(str(v), quote=False)}</{k}>" for k, v in args)
        body = ('<?xml version="1.0" encoding="utf-8"?>'
                '<s:Envelope s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/" '
                'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                f'<u:{action} xmlns:u="{stype}">{inner}</u:{action}></s:Body></s:Envelope>').encode()
        url = f"http://{self.host}:{self.port}{control}"
        try:
            return self._http(url, body, {"Content-Type": 'text/xml; charset="utf-8"',
                                          "Accept-Language": "ja",
                                          "SOAPACTION": f'"{stype}#{action}"'}, timeout)
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def call(self, control, stype, action, args, timeout=10, fast=False):
        """One logical call, retried with WoL when the device is asleep/offline.

        fast=True (read-only status queries): 2 attempts x 3s timeout, no WoL,
        no backoff sleep — gives up in ~6s when the device is unreachable instead
        of ~41s. Write operations keep the full retry+WoL behavior.

        Returns dict of response output arguments (Result kept as raw text)."""
        attempts, tout = (2, 3) if fast else (3, timeout)
        last = None
        for attempt in range(attempts):
            with self.lock:
                try:
                    status, raw = self._soap_raw(control, stype, action, args, tout)
                except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
                    last = e
                    if not fast:
                        self._wol()
                        time.sleep(8 if attempt == 0 else 3)
                    continue
            if status == 403:
                raise NotRegistered()
            text = raw.decode("utf-8", "replace")
            if status != 200:
                m = re.search(r"<errorCode>(\d+)</errorCode>.*?<errorDescription>([^<]*)</errorDescription>", text, re.S)
                if m:
                    raise RecorderError(int(m.group(1)), m.group(2))
                last = RecorderError(status, text[:200])
                if not fast:
                    time.sleep(random.uniform(0.5, 1.0))
                continue
            # success: collect output args
            out = {}
            try:
                root = ET.fromstring(text)
                resp = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Body/*")
                if resp is not None:
                    for child in resp:
                        tag = child.tag.split("}")[-1]
                        out[tag] = (child.text or "")
            except ET.ParseError:
                out = {"Result": text}
            return out
        raise RecorderError(0, f"機器が応答しません: {last}")

    # ---------- facts ----------

    def description(self):
        with self.lock:
            status, raw = self._http(f"http://{self.host}:{self.port}/description.xml",
                                     headers={"Accept-Language": "ja"})
        text = raw.decode("utf-8", "replace")
        self._desc = text
        if self.wol_mac is None:
            m = re.search(r"UDN>uuid:[0-9a-fA-F-]+", text)
            if m:
                tail = m.group(0)[-12:]
                if re.fullmatch(r"[0-9a-fA-F]{12}", tail):
                    self.wol_mac = tail
                    self._save_cfg()
        return text

    def friendly(self):
        try:
            d = ET.fromstring(self._desc or self.description())
            ns = {"": "urn:schemas-upnp-org:device-1-0"}
            el = d.find(".//{urn:schemas-upnp-org:device-1-0}friendlyName")
            return el.text if el is not None else ""
        except ET.ParseError:
            return ""

    def facts(self, force=False):
        if self._facts and not force:
            return self._facts
        with self.lock:
            try:
                fw = self.call("/X_PvrControl", PVR_TYPE, "X_GetFirmwareVersion", [], fast=True)
                ip = self.call("/X_PvrControl", PVR_TYPE, "X_GetPrivateIp", [], fast=True)
            except RecorderError:
                return None
        result = html.unescape(ip.get("Result", ""))
        mac = None
        m = re.search(r"(?:macAddr|MAC|HardwareAddress)>([0-9A-Fa-f:]{12,17})<", result)
        if m:
            mac = m.group(1)
        if mac:
            self.wol_mac = mac.replace(":", "")
            self._save_cfg()
        fw_text = fw.get("Result", "")
        mfw = re.search(r"<version>([^<]+)</version>", fw_text)
        self._facts = {"firmware": mfw.group(1) if mfw else fw_text.strip(),
                       "privateIpXml": result,
                       "mac": self.wol_mac}
        return self._facts

    def play_status(self):
        r = self.call("/X_PvrControl", PVR_TYPE, "X_GetPlayStatus", [], fast=True)
        return html.unescape(r.get("Result", ""))

    def play_info(self):
        """X_GetPlayStatus の応答XMLを dict 化する
        （powerstatus / playstatus / position 等のキー）。"""
        return dict(re.findall(r"<(\w+)>([^<]*)</\1>", self.play_status()))

    def play_title(self, title_id):
        """録画タイトルを本体のHDMI出力で再生する。
        Position は本体側で無効（常に先頭から再生）。Operation=stop 等の
        非 play 値も無効なため、停止は input_remote_key("PLAY_STOP") を使う。"""
        return self.call("/X_PvrControl", PVR_TYPE, "X_PlayControlTitle",
                         [("TitleID", title_id), ("Operation", "play"), ("Position", 0)])

    def input_remote_key(self, key):
        """リモコンキーを送信する（キーの一覧は REMOTE_KEYS 参照）。
        本体はキー名を厳格検証するため、未対応のキー名は RecorderError(803) になる。
        Stopped状態で PLAY を送ると、最後に再生した録画を続きの位置から
        再開する（続きから再生）。"""
        return self.call("/X_PvrControl", PVR_TYPE, "X_InputRemoteKey",
                         [("RemoteKey", key)])

    def _save_cfg(self):
        os.makedirs(DATA, exist_ok=True)
        path = os.path.join(DATA, "device.json")
        cfg = {"host": self.host, "mac": self.wol_mac}
        try:
            with open(path, "w") as f:
                json.dump(cfg, f)
        except OSError:
            pass

    @classmethod
    def load(cls, config_path):
        """config.json から読み出す。host 未設定時は data/device.json、
        それでも無ければ SSDP 探索行い、見つけた host を device.json に記憶する
        （mac の自動取得・記憶と同じ仕組み）。"""
        with open(config_path) as f:
            cfg = json.load(f)
        host = str(cfg.get("host") or "").strip()
        mac = cfg.get("mac") or None
        dev_path = os.path.join(DATA, "device.json")
        dev = {}
        if os.path.exists(dev_path):
            try:
                with open(dev_path) as f:
                    dev = json.load(f)
            except (OSError, json.JSONDecodeError):
                dev = {}
        if not mac:
            mac = dev.get("mac") or None
        source = "config.json"
        if not host:
            host = str(dev.get("host") or "").strip()
            if host:
                source = "data/device.json"
                print(f"config.jsonにhostなし。data/device.jsonの値を使用: {host}", flush=True)
        if not host:
            print("config.jsonにhostなし。SSDPでレコーダーを探索します…", flush=True)
            host = discover_host()
            if not host:
                raise RecorderError(0, "レコーダーが見つかりませんでした。本体の電源とネットワークを確認してください"
                                       "（SSDP探索は同一セグメントのみ対象）。またはconfig.jsonにhostを設定してください。")
            print(f"レコーダーを探索しました: {host}", flush=True)
            source = "SSDP"
        rec = cls(host, cfg.get("client_name", "RecWeb"), mac)
        if source == "SSDP":
            rec._save_cfg()  # 見つけたhostを data/device.json に記憶
        return rec

    # ---------- XSRS: schedules ----------

    @staticmethod
    def parse_items(result_xml):
        """Parse <xsrs> list XML into a list of dicts."""
        items = []
        root = None
        try:
            root = ET.fromstring(result_xml)
        except ET.ParseError:
            try:
                root = ET.fromstring(html.unescape(result_xml))
            except ET.ParseError:
                return items
        for it in root:
            tag = it.tag.split("}")[-1]
            if tag not in ("item", "object"):
                continue
            d = {"_id": it.get("id") or "", "_type": tag}
            for ch in it:
                key = ch.tag.split("}")[-1]
                if key == "scheduledChannelID":
                    d["channel"] = {"serviceId": ch.text, "broadcastingType": ch.get("broadcastingType"),
                                    "channelType": ch.get("channelType")}
                elif key == "desiredMatchingID":
                    d["matchingId"] = {"value": ch.text, "type": ch.get("type")}
                elif key == "lastPlaybackTime":
                    d["lastPlaybackTime"] = {"value": ch.text, "resumePoint": ch.get("resumePoint")}
                elif key == "searchSetting":
                    sub = {"_type": ch.get("type", ""), "_logic": ch.get("logic", "")}
                    for gc in ch:
                        sub[gc.tag.split("}")[-1]] = (gc.text or "").strip()
                    d["searchSetting"] = sub
                elif key == "portableRecordFile":
                    continue
                else:
                    txt = "".join(ch.itertext()).strip()
                    d[key] = txt
            items.append(d)
        return items

    def schedule_list(self, count=200):
        out = []
        start = 0
        while True:
            r = self.call("/XSRS", XSRS_TYPE, "X_GetRecordScheduleList",
                          [("SearchCriteria", ""), ("StartingIndex", start), ("RequestedCount", min(count, 200)),
                           ("SortCriteria", "-scheduledStartDateTime"), ("Filter", "*")], fast=True)
            items = self.parse_items(r.get("Result", ""))
            out += items
            total = int(r.get("TotalMatches", "0") or 0)
            start += len(items)
            if not items or start >= total:
                break
        return out

    # NOTE: X_GetRecordScheduleInfoExt does not exist on this device (401);
    # details are served from the schedule list instead.

    def conflict_list(self, elements):
        r = self.call("/XSRS", XSRS_TYPE, "X_GetConflictList", [("Elements", elements)])
        return self.parse_items(r.get("Result", ""))

    @staticmethod
    def build_elements(sched_id="", title="", start_iso="", duration_sec=0, condition="1",
                       wave="TRD", service_id=None, quality=250, destination="HDD",
                       event_id=None):
        sid = int(service_id) if not isinstance(service_id, str) else int(service_id, 16)
        bt = TYPE_BY_WAVE[wave]
        matching = ""
        if event_id is not None:
            matching = (f'<desiredMatchingID type="SI_PROGRAMID">'
                        f',,0x{sid:x},0x{int(event_id):x}</desiredMatchingID>')
        return (f'<xsrs xmlns="{XSRS_NS}"><item id="{sched_id}">'
                f'<title>{html.escape(title, quote=False)}</title>'
                f'<scheduledStartDateTime>{start_iso}</scheduledStartDateTime>'
                f'<scheduledDuration>{int(duration_sec)}</scheduledDuration>'
                f'<scheduledConditionID>{condition}</scheduledConditionID>'
                f'<scheduledChannelID broadcastingType="{bt}" channelType="2">0x{sid:04x}</scheduledChannelID>'
                f'{matching}'
                f'<desiredQualityMode>{quality}</desiredQualityMode>'
                f'<priorityFlag>0</priorityFlag>'
                f'<recordDestinationID>{destination}</recordDestinationID>'
                f'<portableRecordFile target="preselect" transferPath="none"></portableRecordFile>'
                f'</item></xsrs>')

    def create_reservation(self, elements):
        r = self.call("/XSRS", XSRS_TYPE, "X_CreateRecordSchedule", [("Elements", elements)])
        return r.get("RecordScheduleID", "")

    def delete_reservation(self, sched_id):
        self.call("/XSRS", XSRS_TYPE, "X_DeleteRecordSchedule", [("RecordScheduleID", sched_id)])

    def delete_reservation_by_match(self, chan_service, start_dt):
        """Recorder-made (1100) schedules get renumbered; find by channel+start then delete."""
        for s in self.schedule_list():
            ch = (s.get("channel") or {}).get("serviceId", "")
            st = s.get("scheduledStartDateTime", "")
            if ch.lower() == chan_service.lower() and st.startswith(start_dt):
                self.delete_reservation(s["_id"])
                return s["_id"]
        raise RecorderError(804, "該当する予約が見つかりません（本体側で変更された可能性）")

    # ---------- XSRS: titles ----------

    def title_list(self, destination=None, count=200):
        criteria = "" if destination in (None, "HDD") else f'recordDestinationID="{destination}"'
        out, start = [], 0
        while True:
            r = self.call("/XSRS", XSRS_TYPE, "X_GetTitleList",
                          [("SearchCriteria", criteria), ("StartingIndex", start),
                           ("RequestedCount", min(count, 200)),
                           ("SortCriteria", "-scheduledStartDateTime"), ("Filter", "*")], fast=True)
            items = self.parse_items(r.get("Result", ""))
            out += items
            total = int(r.get("TotalMatches", "0") or 0)
            start += len(items)
            if not items or start >= total:
                break
        return out

    def delete_title(self, title_id):
        self.call("/XSRS", XSRS_TYPE, "X_DeleteTitle", [("TitleID", title_id)])

    @staticmethod
    def build_title_update(title_id, title=None, protected=None, is_new=None, marking=None):
        props = ""
        if title is not None:
            props += f"<title>{html.escape(title, quote=False)}</title>"
        if protected is not None:
            props += f"<titleProtectFlag>{int(protected)}</titleProtectFlag>"
        if is_new is not None:
            props += f"<titleNewFlag>{int(is_new)}</titleNewFlag>"
        if marking is not None:
            props += f"<markingID>{html.escape(marking, quote=False)}</markingID>"
        return f'<xsrs xmlns="{XSRS_NS}"><item id="{title_id}">{props}</item></xsrs>'

    def update_title(self, elements):
        self.call("/XSRS", XSRS_TYPE, "X_UpdateTitle", [("Elements", elements)])

    def media_info(self, destination="HDD"):
        r = self.call("/X_PvrControl", PVR_TYPE, "X_GetMediaInfo", [("recordDestinationID", destination)], fast=True)
        return html.unescape(r.get("Result", ""))

    # ---------- channels ----------

    def live_channels(self, wave="TRD"):
        bt = TYPE_BY_WAVE[wave]
        r = self.call("/X_PvrControl", PVR_TYPE, "X_GetLiveChList",
                      [("BroadcastType", str(bt)), ("SkipChannel", "0")])
        result = html.unescape(r.get("Result", ""))
        ids = re.findall(r"(\d+)_?", result)
        # entries look like decimal object ids (1024 = 0x0400); dedupe, keep order
        seen, out = set(), []
        for v in ids:
            n = int(v)
            if n and n not in seen and n < 0x10000:
                seen.add(n)
                out.append(n)
        return out

    # ---------- pref-rec (おまかせ・まる録) ----------

    def prefrec_list(self):
        r = self.call("/X_PvrControl", PVR_TYPE, "X_GetPrefRecSettingList",
                      [("SearchCriteria", ""), ("Filter", "*"), ("StartingIndex", 0),
                       ("RequestedCount", 200), ("SortCriteria", ""), ("Format", "")], fast=True)
        return self.parse_items(r.get("Result", ""))

    @staticmethod
    def build_prefrec_elements(keyword, quality=250, destination="HDD", time_scope="ALL",
                               broadcast_scope="ALL", setting_id=None):
        id_attr = f' id="{setting_id}"' if setting_id else ""
        return (f'<xsrs xmlns="{XSRS_NS}"><object type="SEARCH"{id_attr}>'
                f'<desiredQualityMode>{quality}</desiredQualityMode>'
                f'<desiredQualityModeForAdvanced>{quality}</desiredQualityModeForAdvanced>'
                f'<recordDestinationID>{destination}</recordDestinationID>'
                f'<searchSetting type="MULTIPLE" logic="OR">'
                f'<name>{html.escape(keyword, quote=False)}</name>'
                f'<keyword>{html.escape(keyword, quote=False)}</keyword>'
                f'<timeScope>{time_scope}</timeScope>'
                f'<broadcastTypeScope>{broadcast_scope}</broadcastTypeScope>'
                f'</searchSetting></object></xsrs>')

    def prefrec_create(self, elements):
        r = self.call("/X_PvrControl", PVR_TYPE, "X_CreatePrefRecSetting",
                      [("Elements", elements), ("Format", "")])
        return r.get("SearchSettingID", "")

    def prefrec_update(self, elements, setting_id):
        r = self.call("/X_PvrControl", PVR_TYPE, "X_UpdatePrefRecSetting",
                      [("Elements", elements), ("Format", ""), ("SearchSettingID", setting_id)])
        return r.get("SearchSettingID", "")

    def prefrec_delete(self, setting_id):
        self.call("/X_PvrControl", PVR_TYPE, "X_DeletePrefRecSetting", [("SearchSettingID", setting_id)])

    # ---------- EPG ----------

    def _epg_fetch_raw(self, wave):
        fname = EPG_FILES[wave]
        url = f"http://{self.host}:{self.epg_port}//{fname}"
        with self.lock:
            try:
                status, raw = self._http(url, timeout=20)
            except urllib.error.HTTPError as e:
                # 本体は応答している（HTTPエラー）。WoLも再試行も無意味なので行わない。
                # 500は「ファイルまだ生成前」（再起動/再スキャン後・毎日深夜に作り直し）と観察された状態。
                if e.code == 500:
                    raise RecorderError(500, "本体が番組表ファイルをまだ生成していません（毎日深夜付近に自動生成されます）。少し時間をおいて再度お試しください。") from None
                if e.code == 416:
                    raise RecorderError(416, f"この種別のチャンネルは設定されていません: {fname}") from None
                if e.code == 403:
                    raise RecorderError(403, "クライアント機器の登録が必要です（本体側の登録状態をご確認ください）。") from None
                raise RecorderError(e.code, f"EPGファイルの取得に失敗しました（HTTP {e.code}）: {fname}") from None
            except (urllib.error.URLError, socket.timeout, ConnectionError, OSError):
                # 接続レベルの失敗のみ: WoLを送って再試行（本体完全オフ時を想定）
                self._wol()
                time.sleep(8)
                status, raw = self._http(url, timeout=20)
        if status != 200:
            raise RecorderError(status, f"EPGファイルの取得に失敗: {fname}")
        return raw

    def epg_services(self, wave="TRD", refresh=False):
        """{service_id(int): {"name": str, "programs": [...]}} — programs sorted by start."""
        cached = self._epg.get(wave)
        now = time.time()
        if cached and not refresh and now - cached["loaded"] < EPG_TTL:
            return cached["services"]
        raw = self._epg_fetch_raw(wave)
        services = self._epg_decode(raw)
        self._epg[wave] = {"loaded": now, "services": services}
        return services

    @staticmethod
    def _epg_decode(raw):
        x = bytes(b ^ 0x9D for b in raw)
        streams, pos = [], 0
        while pos < len(x):
            d = zlib.decompressobj()
            data = d.decompress(x[pos:])
            used = len(x) - pos - len(d.unused_data)
            if used <= 0:
                break
            streams.append(data)
            pos += used
        services = {}
        for rec in streams:
            if rec[:4] != b"@SRV":
                continue
            service_id = _be16(rec, 8)
            name_len = _be16(rec, 26)
            name = _clean(rec[28:28 + name_len])
            progs = []
            p = 156
            while p + 16 <= len(rec) and rec[p:p + 4] == b"@DAY":
                block_len = _be32(rec, p + 8)
                e, end = p + 16, p + block_len
                while e + 12 <= end and rec[e:e + 4] == b"@EVT":
                    event_len = _be16(rec, e + 8)
                    if event_len < 28:
                        break
                    flags = rec[e + 10]
                    start = datetime.fromtimestamp(_be32(rec, e + 16) - 32400, JST)
                    endt = datetime.fromtimestamp(_be32(rec, e + 20) - 32400, JST)
                    event_id = _be16(rec, e + 6)
                    ref = None
                    if (flags >> 6) & 1 and not (flags >> 5) & 1:
                        ref = (_be16(rec, e + 24), _be16(rec, e + 26))
                    else:
                        t = e + 56
                        # header be16s at +44..+54:
                        # [title_len, desc_len, desc_off, detail_off, detail_len, total]
                        title_len, desc_len = _be16(rec, e + 44), _be16(rec, e + 46)
                        desc_off, detail_off = _be16(rec, e + 48), _be16(rec, e + 50)
                        detail_len = _be16(rec, e + 52)
                        title = _clean(rec[t:t + title_len]) if title_len else ""
                        desc = _clean(rec[t + desc_off:t + desc_off + desc_len]) if desc_len else ""
                        detail = _clean(rec[t + detail_off:t + detail_off + detail_len]) if detail_len else ""
                        if detail.startswith("番組内容"):
                            detail = detail[len("番組内容"):].lstrip("\n")
                        progs.append({"sid": service_id, "eid": event_id,
                                      "start": start.isoformat(), "end": endt.isoformat(),
                                      "title": title, "desc": desc or detail,
                                      "detail": detail, "ref": ref})
                    e += event_len
                p += block_len
            progs.sort(key=lambda pr: pr["start"])
            services[service_id] = {"name": name, "programs": progs}
        return services

    def epg_search(self, keyword="", channel="", date_from="", date_to="",
                   waves=("TRD", "BS", "CS"), limit=100, refresh=False):
        """EPG検索。条件はすべて省略可（少なくとも1つ必要。全部空なら[]を返す）。

        keyword: タイトル/desc/detail の部分一致（両側をNFKC正規化し全角/半角を吸収）。
        channel: チャンネル名の部分一致（同様に正規化。例: "日テレ" → 日テレ１）。
        date_from/date_to: "YYYY-MM-DD"。期間と重複する放映を返す（date_to当日も含む）。
        今後の放映分を先頭に、続いて過去分を limit 本切り抜きで返す。"""
        kw = unicodedata.normalize("NFKC", keyword or "").strip()
        ch = unicodedata.normalize("NFKC", channel or "").strip()
        if not (kw or ch or date_from or date_to):
            return []  # 8日分の番組表フルダンプを防止
        d_from = d_to = None
        if date_from:
            try:
                d_from = datetime.strptime(date_from.strip(), "%Y-%m-%d").replace(tzinfo=JST)
            except ValueError:
                raise ValueError(f"date_fromを解釈できません: {date_from!r}（YYYY-MM-DDで指定）") from None
        if date_to:
            try:
                # date_toは「当日の終わり」まで（翌0:00に終わる放映も含める）
                d_to = datetime.strptime(date_to.strip(), "%Y-%m-%d").replace(tzinfo=JST) + timedelta(days=1)
            except ValueError:
                raise ValueError(f"date_toを解釈できません: {date_to!r}（YYYY-MM-DDで指定）") from None
        now = datetime.now(JST)
        hits = []
        for wave in waves:
            try:
                services = self.epg_services(wave, refresh=refresh)
            except RecorderError:
                continue
            for sid, svc in services.items():
                if ch and ch not in unicodedata.normalize("NFKC", svc["name"]):
                    continue
                for pr in svc["programs"]:
                    if pr["ref"] or not pr["title"]:
                        continue
                    if d_from or d_to:
                        start = datetime.fromisoformat(pr["start"])
                        end = datetime.fromisoformat(pr["end"])
                        if (d_from and end <= d_from) or (d_to and start >= d_to):
                            continue
                    if kw:
                        # detailも検索対象（出演者・あらすじ等にのみ語が存在する番組の取りこぼし防止）
                        if not (kw in unicodedata.normalize("NFKC", pr["title"])
                                or kw in unicodedata.normalize("NFKC", pr.get("desc", ""))
                                or kw in unicodedata.normalize("NFKC", pr.get("detail", ""))):
                            continue
                    hits.append({**pr, "wave": wave,
                                 "serviceName": svc["name"],
                                 "past": pr["start"] < now.isoformat()})
        hits.sort(key=lambda h: h["start"])
        future = [h for h in hits if not h["past"]]
        return (future + [h for h in hits if h["past"]])[:limit]

    def epg_detail(self, sid, eid, wave=None):
        """1番組の全情報（detail全文含む）。見つからなければNone。
        sid/eidはint（文字列の解釈は呼び出し側）。wave省略時はTRD→BS→CSの順に探す。"""
        if wave and wave not in TYPE_BY_WAVE:
            raise ValueError(f"waveを解釈できません: {wave!r}")
        for w in ((wave,) if wave else ("TRD", "BS", "CS")):
            try:
                services = self.epg_services(w)
            except RecorderError:
                continue
            svc = services.get(sid)
            if not svc:
                continue
            for pr in svc["programs"]:
                if pr["eid"] == eid:
                    return {**pr, "wave": w, "serviceName": svc["name"]}
        return None