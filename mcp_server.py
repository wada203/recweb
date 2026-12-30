#!/usr/bin/env python3
"""RecWeb MCPサーバー。

BDZレコーダーの読み取り・書き込み操作を recorder.py 経由でMCPツールとして公開する。
書き込み系ツール（予約・録画番組・おまかせ・まる録・電源ON・再生操作）は
各docstringに影響を明記しており、実行の可否はクライアント側の承認フロー
（permission）に任せる。
電源オフ／スタンバイへの操作は提供しない（安全制約）。
登録例（使うディレクトリから、ローカルスコープで）:
    claude mcp add recweb -- /path/to/mcp-venv/bin/python /path/to/recweb/mcp_server.py

Streamable HTTPモード（--http。レコーダーと同一セグメントのPCで常駐させ、
別PCのクライアントから http://<サーバーIP>:8400/mcp で接続する場合）:
    /path/to/mcp-venv/bin/python /path/to/recweb/mcp_server.py --http --host 0.0.0.0 --port 8400
    claude mcp add --transport http recweb http://<サーバーのIP>:8400/mcp
認証はないため、バインド先は信頼できるネットワーク（LAN/tailnet）に限定すること。
"""
import argparse
import os
import sys
from contextlib import redirect_stdout
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from recorder import REMOTE_KEYS, Recorder, RecorderError, TYPE_BY_WAVE

HERE = os.path.dirname(os.path.abspath(__file__))
# クロスプラットフォーム対応（Windows/Linux）
# os.path.join を使用することで、各OSの適切なパス区切り文字が使用される
CONFIG_PATH = os.path.join(HERE, "config.json")
# 絶対パスに変換（cwdに依存しない）
CONFIG_PATH = os.path.abspath(CONFIG_PATH)

mcp = MCPServer("recweb")

_REC = None
_ERR = None


def _get_rec():
    """遅延読み込み。失敗内容は _ERR に入り、各ツール呼び出し時に
    ToolError として送出される。"""
    global _REC, _ERR
    if _REC is None and _ERR is None:
        try:
            # load() は進行メッセージを stdout へ出力することがあるが、
            # stdio transport では stdout が JSON-RPC 専用チャネルのため stderr へ向ける。
            with redirect_stdout(sys.stderr):
                _REC = Recorder.load(CONFIG_PATH)
        except RecorderError as e:
            _ERR = e.desc
        except (OSError, ValueError) as e:
            _ERR = f"config.jsonの読み込みに失敗: {e}"
    return _REC


def _require():
    rec = _get_rec()
    if rec is None:
        raise ToolError(_ERR or "レコーダーの初期化に失敗しました")
    return rec


def _guard(fn):
    """RecorderErrorをToolErrorへ変換する。

    MCP SDKはToolError以外の例外を「クラッシュ」として扱い、クライアントには
    「Error executing tool <name>」のみの汎用メッセージを返す（詳細はサーバー側の
    トレースバックにしか残らない）。想定内の失敗は必ずToolErrorとして送出し、
    メッセージをクライアントへ届けること。"""
    try:
        return fn()
    except RecorderError as e:
        raise ToolError(e.desc or f"本体がエラーを返しました（code={e.code}）") from None


@mcp.tool()
def status() -> dict:
    """レコーダーの状態を取得: 電源状態・再生状態・機器名・ファームウェア・MAC。
    power は PowerOn（電源ON）/ PowerInternalOn（ネットワークスタンバイ）/ 到達不可。
    playstatus は再生状態（Playing / Paused / Stopped / Transitioning 等）、
    position は再生位置（秒）。再生していないときは省略されることがある。
    本体が完全オフのときはWoLで起動を試みるため、応答まで時間がかかることがある。"""
    rec = _require()

    def work():
        out = {}
        try:
            info = rec.play_info()
        except (OSError, RecorderError):
            info = {}
        p = info.get("powerstatus", "")
        out["power"] = p if p else "到達不可"
        if info.get("playstatus"):
            out["playstatus"] = info["playstatus"]
        pos = info.get("position", "")
        if pos:
            out["position"] = int(pos) if pos.isdigit() else pos
        try:
            name = rec.friendly()
            if name:
                out["deviceName"] = name
        except (OSError, RecorderError):
            pass
        try:
            f = rec.facts()
        except (OSError, RecorderError):
            f = None
        if f:
            out["firmware"] = f.get("firmware", "")
            out["mac"] = f.get("mac", "")
        return out

    return _guard(work)


@mcp.tool()
def schedules(count: int = 50) -> list:
    """予約一覧を取得（開始時刻の降順）。各要素は _id, title,
    scheduledStartDateTime, scheduledDuration, channel 等を含む。"""
    rec = _require()
    return _guard(lambda: rec.schedule_list(count))


@mcp.tool()
def titles(count: int = 50) -> list:
    """録画済み番組一覧を取得（録画開始時刻の降順）。
    各要素は _id, title, scheduledStartDateTime 等を含む。"""
    rec = _require()
    return _guard(lambda: rec.title_list(None, count))


@mcp.tool()
def epg_search(keyword: str = "", channel: str = "", date_from: str = "", date_to: str = "",
               limit: int = 30) -> list:
    """番組表を検索する（地上/BS/CS対象）。条件はすべて省略可・少なくとも1つ必要。
    今後の放映分を先頭に返す。

    keyword: タイトル・説明文・番組詳細の部分一致（例: "興行収入", "国宝"）。
    channel: チャンネル名の部分一致（例: "日テレ" → 日テレ１。正確な名前はepg_channelsで確認）。
    date_from/date_to: "YYYY-MM-DD"。期間と重複する放映を返す（单日なら同日を両方指定）。
    keyword/channelは全角/半角が正規化されるため、半角入力（例: "日テレ1"）でも一致する。
    注意: チャンネル名や日付はkeywordでは検索できない。それぞれ専用のパラメータを使うこと。
    各ヒットは start/end（JST ISO8601）, title, desc, serviceName, wave, sid/eid を含む。
    detail（番組詳細）は先頭500字程度に切り詰めて返す。ヒットはdetail一致の場合があり
    （切り詰められた本文には見えないため）、全文はepg_detail(sid, eid)で取得すること。"""
    rec = _require()
    if not (keyword.strip() or channel.strip() or date_from.strip() or date_to.strip()):
        raise ToolError("keyword / channel / date_from / date_to のいずれかは指定してください"
                        "（チャンネルの番組一覧ならchannel+日付、内容検索ならkeyword）")
    try:
        if date_from:
            datetime.strptime(date_from.strip(), "%Y-%m-%d")
        if date_to:
            datetime.strptime(date_to.strip(), "%Y-%m-%d")
    except ValueError:
        raise ToolError("date_from / date_to は YYYY-MM-DD 形式で指定してください") from None

    def work():
        return rec.epg_search(keyword, channel=channel, date_from=date_from,
                              date_to=date_to, limit=limit)

    hits = _guard(work)
    # detail（数KB/番組）を切り詰め応答サイズを抑える。recorder側は全文のまま
    # （Web側 server.py は影響を受けない）。hitsは浅いコピーなのでEPGキャッシュは不変。
    for h in hits:
        d = h.get("detail", "")
        if len(d) > 500:
            h["detail"] = d[:500] + "…（省略—全文はepg_detail）"
    return hits


@mcp.tool()
def epg_channels(wave: str = "TRD") -> list:
    """番組表のチャンネル一覧を取得。wave: TRD=地上波, BS=BS, CS=CS。
    serviceId（16進文字列）, name, 番組表内の番組数 programCount を返す。"""
    rec = _require()

    def work():
        services = rec.epg_services(wave)
        return [{"serviceId": f"0x{sid:04x}", "name": v["name"],
                 "programCount": len(v["programs"])}
                for sid, v in sorted(services.items())]

    return _guard(work)


@mcp.tool()
def epg_detail(sid: str | int, eid: str | int) -> dict:
    """1番組の全情報を取得する（detail・番組詳細の全文を含む）。
    epg_searchでdetailが切り詰められている場合、全文を取得する場合に使う。

    sid: epg_search結果のsid、またはepg_channelsのserviceId
    （数値・10進文字列・0x始まりの16進文字列のいずれも可）。
    eid: epg_search結果のevent ID（数値または10進文字列）。
    title/desc/detail（全文）/start/end/serviceName/wave/sid/eid を返す。
    見つからない場合（番組表の更新でイベントが無くなった等）はエラーになる。"""
    rec = _require()

    def work():
        try:
            if isinstance(sid, int):
                s_id = sid
            else:
                s = str(sid).strip()
                s_id = int(s, 16) if s.lower().startswith("0x") else int(s, 10)
            e_id = eid if isinstance(eid, int) else int(str(eid).strip(), 10)
        except (ValueError, TypeError):
            raise ToolError(f"sid/eidを解釈できません: {sid!r} / {eid!r}") from None
        d = rec.epg_detail(s_id, e_id)
        if d is None:
            raise ToolError(f"番組が見つかりません: sid={s_id}, eid={e_id}"
                            "（番組表が更新されている可能性あり。epg_searchで再検索すること）")
        return d

    return _guard(work)


@mcp.tool()
def media_info() -> str:
    """HDDの記録容量・残容量情報を取得（XMLテキストそのまま）。"""
    rec = _require()
    return _guard(lambda: rec.media_info())


@mcp.tool()
def prefrec_list() -> list:
    """おまかせ・まる録（優先録画設定）の一覧を取得。"""
    rec = _require()
    return _guard(lambda: rec.prefrec_list())


# ---------- 書き込み系 ----------
# 以下は本体の状態を変更する。各docstringに影響を明記し、
# 実行の可否はクライアント側の承認フローに任せる。


@mcp.tool()
def wake(wait_sec: int = 120) -> dict:
    """【書き込み・電源系】本体を電源ONにする（電源ONのみ。電源オフ／スタンバイへの操作は提供しない）。

    ネットワークスタンバイ中（PowerInternalOn）はSOAPで直接電源を入れる。
    完全オフのときはWake-on-LANのマジックパケットを送って起動する
    （MAC住所が未設定の場合はエラーになる）。
    powerstatusがPowerOnになるまで最大wait_sec秒待機する。
    返値のpoweredがTrueなら起動成功、Falseなら待機時間内にPowerOnに至らなかった。"""
    rec = _require()
    ok = _guard(lambda: rec.wake_up(wait_sec))
    return {"powered": ok, "waitedSec": wait_sec}


# 実機検証済み（BDZ-ZW1700, fw 34.008）のリモコンキーはrecorder.pyの
# REMOTE_KEYS（Webサーバーと共通）を参照する。本体はキー名を厳格検証するため
# （未対応キーはエラー803）、検証済みのキーのみ受け付ける。


@mcp.tool()
def play_title(title_id: str) -> dict:
    """【書き込み】録画済み番組を本体のHDMI出力で再生する
    （本体に接続されたTVで再生される）。

    title_id: 番組ID（titlesツールの結果の_idフィールド）。
    必要に応じて本体の電源を自動でONにする（ネットワークスタンバイ中は
    SOAPで電源ON、完全オフならWoLで起動し、PowerOnになるまで待機して
    から再生する）。
    注意: 再生は常に先頭から始まる（Position指定は本体側で無効）。
    続きから再生（前回の続き位置からの再開）は、Stopped状態で
    input_remote_key("PLAY") を行うこと（最後に再生した番組のみ）。
    一時停止・停止・早送り等は input_remote_key ツールで行う。
    返値: played=再生を開始した番組ID、woken=電源ONの自動実行の有無、
    playstatus=再生状態、position=再生位置（秒）。"""
    rec = _require()

    def work():
        woken = False
        if rec.power_status() != "PowerOn":
            if not rec.wake_up():
                raise ToolError("電源ON待機がタイムアウトしました。"
                                "wakeツールのwait_secを大きくして再試行してください。")
            woken = True
        try:
            rec.play_title(title_id)
        except RecorderError as e:
            if e.code == 820:
                raise ToolError("タイトルが見つかりません"
                                "（titlesツールの_idを確認してください）") from None
            raise
        try:
            info = rec.play_info()
        except (OSError, RecorderError):
            info = {}
        pos = info.get("position", "")
        return {"played": title_id, "woken": woken,
                "playstatus": info.get("playstatus", ""),
                "position": int(pos) if pos.isdigit() else pos}

    return _guard(work)


@mcp.tool()
def input_remote_key(key: str) -> dict:
    """【書き込み】リモコンキーを本体に送信する
    （再生中の停止・一時停止・早送り等に使用）。

    key（実機検証済み。大文字小文字は問わない）:
      PLAY=再生／再開（Stopped状態では最後に再生した番組を
      続きの位置から再開）、PAUSE=一時停止、PLAY_STOP=停止、
      FF=早送り（連打で加速、PLAYで正常速度に復帰）、
      REPLAY=少し戻る（約-10秒）、FR=早戻し（約12倍速）、
      SKIP=約15〜17秒前進、NEXT=チャプター次へ、PREV=チャプター前へ、BACK=停止。
    注意: 未対応のキー名的な場合はエラー803になる。
    電源OFF／ネットワークスタンバイ中は送信できない
    （先にwakeまたはplay_titleを実行すること）。
    返値: key=送信したキー、playstatus=送信後の再生状態。"""
    rec = _require()
    k = key.strip().upper()
    if k not in REMOTE_KEYS:
        raise ToolError(f"keyを解釈できません: {key!r}"
                        f"（有効なキー: {', '.join(REMOTE_KEYS)}）")

    def work():
        p = rec.power_status()
        if p != "PowerOn":
            raise ToolError(f"本体の電源状態が「{p or '到達不可'}」のため送信できません。"
                            "先にwake（またはplay_title）を実行してください。")
        _guard(lambda: rec.input_remote_key(k))
        try:
            info = rec.play_info()
        except (OSError, RecorderError):
            info = {}
        return {"key": k, "playstatus": info.get("playstatus", "")}

    return _guard(work)


@mcp.tool()
def add_reservation(title: str, start_iso: str, duration_sec: int, service_id: str | int,
                    wave: str = "TRD", condition: str = "1", quality: int = 250,
                    destination: str = "HDD", event_id: str | int | None = None) -> dict:
    """【書き込み】録画予約を本体に追加する（本体の予約一覧に実エントリが追加される）。
    既存予約と競合する場合でも予約は作成される（重複録画の可能性あり）。

    title: 予約名。start_iso: 開始時刻（JSTの+09:00形式。例 "2026-12-25T19:00:00+09:00"）。
    duration_sec: 録画時間（秒）。service_id: チャンネルID（数値または文字列。
    epg_searchのsidのような10進、epg_channelsのserviceIdのような0x始まりの16進の両方可）。
    wave: TRD=地上波, BS, CS。
    condition: "1"=単発, "d"=毎日, "w1"〜"w7"=毎週月〜日。
    event_id: epg_searchのeid（数値または10進文字列）を指定するとEPG番組に一致した予約になる。
    quality: 画質モード（既定250）。destination: 記録先（既定HDD）。
    作成に失敗した場合、エラーメッセージに重複している既存予約（名称・開始時刻・
    チャンネル）を一覧表示し、競合の原因を特定できるようにする。
    返値のcreatedが作成されたRecordScheduleID（delete_reservationに使う）。"""
    rec = _require()

    def work():
        if not start_iso.endswith("+09:00"):
            raise ToolError("開始時刻は+09:00形式で指定してください"
                            "（例: 2026-12-25T19:00:00+09:00）")
        try:
            if isinstance(service_id, int):
                sid = service_id
            else:
                s = service_id.strip()
                sid = int(s, 16) if s.lower().startswith("0x") else int(s, 10)
        except ValueError:
            raise ToolError(f"service_idを解釈できません: {service_id!r}") from None
        try:
            eid = int(event_id) if event_id is not None else None
        except (ValueError, TypeError):
            raise ToolError(f"event_idを整数として解釈できません: {event_id!r}") from None
        if wave not in TYPE_BY_WAVE:
            raise ToolError(f"waveを解釈できません: {wave!r}"
                            f"（{', '.join(TYPE_BY_WAVE)}のいずれか）")
        elements = Recorder.build_elements(
            title=title, start_iso=start_iso, duration_sec=duration_sec,
            condition=condition, wave=wave, service_id=sid,
            quality=quality, destination=destination,
            event_id=eid)
        # 競合チェックは行わない（常に作成を試みる）。失敗時のみ競合一覧を
        # 照会してエラーメッセージに含める。
        try:
            rid = rec.create_reservation(elements)
        except RecorderError as e:
            try:
                conf = rec.conflict_list(elements)
            except RecorderError:
                conf = []
            if conf:
                detail = "、".join(
                    f"{c.get('title') or '?'}"
                    f"（{(c.get('scheduledStartDateTime') or '')[:16]} "
                    f"{(c.get('channel') or {}).get('serviceId') or '?'}）"
                    for c in conf[:5])
                desc = e.desc or f"本体がエラーを返しました（code={e.code}）"
                raise ToolError(
                    f"予約の作成に失敗しました: {desc}。"
                    f"重複している既存予約: {detail}") from None
            raise
        return {"created": rid}

    return _guard(work)


@mcp.tool()
def delete_reservation(sched_id: str) -> dict:
    """【書き込み・破壊系】録画予約を本体から削除する（予約は取り消せない）。

    sched_id: 予約ID（schedulesツールの結果の_idフィールド）。
    本体自身が作成した予約（reservationCreatorID=1100）はIDが採番され直されることが
    あるため、その場合はチャンネル＋開始時刻で特定して削除する。
    返値のdeletedが削除された予約ID。"""
    rec = _require()

    def work():
        latest = {s.get("_id"): s for s in rec.schedule_list()}
        s = latest.get(sched_id)
        if s is None:
            raise RecorderError(804, "予約が見つかりません（既に削除された可能性）")
        if s.get("reservationCreatorID") == "1100":
            rid = rec.delete_reservation_by_match(
                (s.get("channel") or {}).get("serviceId", ""),
                s.get("scheduledStartDateTime", "")[:16])
            return {"deleted": rid}
        rec.delete_reservation(sched_id)
        return {"deleted": sched_id}

    return _guard(work)


@mcp.tool()
def delete_title(title_id: str) -> dict:
    """【書き込み・破壊系】録画済み番組を本体のHDDから削除する（録画データは消えて復元できない）。

    title_id: 番組ID（titlesツールの結果の_idフィールド）。
    保護中の番組（エラー877）は削除できない。先にupdate_titleで
    protected=Falseとして保護を解除すること。"""
    rec = _require()

    def work():
        try:
            rec.delete_title(title_id)
        except RecorderError as e:
            msg = {877: "保護中のため削除できません（update_titleでprotected=Falseに設定してください）",
                   820: "タイトルが見つかりません（既に削除された可能性）"}.get(e.code, e.desc)
            raise ToolError(msg or f"本体がエラーを返しました（code={e.code}）") from None
        return {"deleted": title_id}

    return _guard(work)


@mcp.tool()
def update_title(title_id: str, title: str | None = None, protected: bool | None = None,
                 is_new: bool | None = None, marking: str | None = None) -> dict:
    """【書き込み】録画済み番組の属性を変更する（タイトル・保護フラグ・新着フラグ・マーク）。

    title_id: 番組ID（titlesツールの結果の_idフィールド）。
    title: 新しいタイトル。protected: 保護フラグ（True=保護され削除できなくなる）。
    is_new: 新着フラグ（True=未視聴扱い）。marking: マークID。
    指定した項目のみ更新され、省略した項目は変わらない。"""
    rec = _require()

    def work():
        elements = Recorder.build_title_update(
            title_id, title=title, protected=protected, is_new=is_new, marking=marking)
        rec.update_title(elements)
        return {"updated": title_id}

    return _guard(work)


@mcp.tool()
def prefrec_create(keyword: str, quality: int = 250, destination: str = "HDD",
                   time_scope: str = "ALL", broadcast_scope: str = "ALL") -> dict:
    """【書き込み】おまかせ・まる録（キーワード検索による自動録画）の条件を本体に作成する。

    keyword: 検索キーワード。番組表は全角の英数字で表記されるため、
    半角より全角（例: "ＡＩ"）や日本語のキーワードの方がヒットしやすい。
    time_scope: 時間帯的条件（既定ALL=制限なし）。
    broadcast_scope: 波向导限（既定ALL=制限なし）。quality: 画質モード（既定250）。
    destination: 記録先（既定HDD）。
    返値のcreatedが作成されたSearchSettingID
    （prefrec_update／prefrec_deleteに使う）。"""
    rec = _require()

    def work():
        elements = Recorder.build_prefrec_elements(
            keyword=keyword, quality=quality, destination=destination,
            time_scope=time_scope, broadcast_scope=broadcast_scope)
        sid = rec.prefrec_create(elements)
        return {"created": sid}

    return _guard(work)


@mcp.tool()
def prefrec_update(setting_id: str, keyword: str | None = None, quality: int | None = None,
                   destination: str | None = None, time_scope: str | None = None,
                   broadcast_scope: str | None = None) -> dict:
    """【書き込み】既存のおまかせ・まる録の条件を変更する（省略した項目は現値のまま）。

    setting_id: 条件ID（prefrec_listの結果の_idフィールド）。
    keyword: 検索キーワード。quality: 画質モード。destination: 記録先。
    time_scope: 時間帯的条件。broadcast_scope: 波向导限。
    注意: 本体の画面で作られた条件はAPIから編集できない場合があり、
    その場合はエラーになる（その条件は本体の画面で編集すること）。
    変更後にIDが採番され直されることがあるため、返値のnewIdも確認すること。"""
    rec = _require()

    def work():
        cur = None
        for o in rec.prefrec_list():
            if o.get("_id") == setting_id:
                cur = o
                break
        if cur is None:
            raise RecorderError(892, "条件が見つかりません（本体側で変更・削除された可能性）")
        elements = Recorder.build_prefrec_elements(
            keyword=keyword if keyword is not None
            else (cur.get("searchSetting") or {}).get("keyword", ""),
            quality=quality if quality is not None
            else int(cur.get("desiredQualityMode", "250") or 250),
            destination=destination or cur.get("recordDestinationID", "HDD"),
            time_scope=time_scope or "ALL",
            broadcast_scope=broadcast_scope or "ALL",
            setting_id=setting_id)
        new_sid = rec.prefrec_update(elements, setting_id)
        return {"updated": setting_id, "newId": new_sid}

    return _guard(work)


@mcp.tool()
def prefrec_delete(setting_id: str) -> dict:
    """【書き込み・破壊系】おまかせ・まる録の条件を本体から削除する（条件は取り消せない）。

    setting_id: 条件ID（prefrec_listの結果の_idフィールド）。
    条件が既に存在しない場合（エラー892）は成功として扱う（冪等）。"""
    rec = _require()

    def work():
        try:
            rec.prefrec_delete(setting_id)
        except RecorderError as e:
            if e.code == 892:  # 既に存在しない
                return {"deleted": setting_id, "note": "条件は既に存在しませんでした"}
            raise
        return {"deleted": setting_id}

    return _guard(work)


def main():
    ap = argparse.ArgumentParser(description="RecWeb MCPサーバー（既定: stdio）")
    ap.add_argument("--http", action="store_true",
                    help="Streamable HTTPサーバーとして起動（既定はstdio）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="--http時のリッスン先（既定127.0.0.1＝ローカルのみ。"
                         "別PCから接続する場合は0.0.0.0またはLAN/tailnet IPを指定）")
    ap.add_argument("--port", type=int, default=8400,
                    help="--http時のリッスンポート（既定8400）")
    args = ap.parse_args()
    if args.http:
        # stdioモードと違いstdoutがJSON-RPC専用ではないが、起動メッセージは
        # stderrへ出す（運用ログと混ざっても protocol を壊さないため）。
        print(f"RecWeb MCP (streamable-http): http://{args.host}:{args.port}/mcp",
              file=sys.stderr)
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run()  # stdio transport


if __name__ == "__main__":
    main()

