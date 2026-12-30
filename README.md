# RecWeb

Sony BDZレコーダー（BDZ-ZW1700、動作確認済み）をLANから操作するためのWebアプリ。
Python（標準ライブラリのみ）で動作するHTTPサーバーと、
ブラウザ用フロントエンド（HTML/CSS/JavaScript）で構成されます。
OSは問いません（Linux / macOS / Windows 等で動作）。
他のPCからブラウザ（`http://<サーバーのIP>:8100`）で操作できます。
レコーダー操作をAIクライアント（Claude Code等）のツールとして公開する
MCPサーバー（`mcp_server.py`）も同梱しています。

本アプリは個人プロジェクトであり、ソニーグループおよびその関係会社とは
提携・承認・関係がない非公式のものです。Sony、BDZなどの製品名・会社名は
各社の商標または登録商標です。

## 機能

### ダッシュボード（予約）
- 「⚠ 重複している予約」パネル（本体が重複状態と判定した予約＝conflictIDマーク付きのみを表示。
  同時に録画可能な番組数までの時間重複は本体は正常と扱うため対象外。重複相手もマーク付きのみ）
- 予約一覧・予約の詳細確認
- 予約の削除／チェック選択しての削除
- HDD空き容量の表示
- お知らせの表示

### 新規予約
- 番組表（EPG）からの追従予約
- キーワード検索＋検索結果からの追従予約（キーワード履歴の保持・再利用）
- 日時指定予約
- おまかせ・まる録ルールの表示・作成・編集・削除
- 予約実行時の重複確認（重複している既存予約の一覧を表示し、続行／キャンセルを選択可）
- 本体に拒否された場合（エラー830等）は「本体搭載のチューナー数を超える数の予約はできません。
  重複している予約を削除してください。」と表示
- 一覧上の予約済み表示（EPG・検索結果に「予約済」バッジ）
- 一覧のヘッダークリックでソート

### 録画タイトル
- タイトル一覧・詳細・削除／選択しての削除
- 再生（▶ 再生ボタン：本体に接続されたTVで再生、常に先頭から。必要に応じて
  自動的に電源ON）。再生中はヘッダー下に操作バー（一時停止／再開・停止・早送り・
  +15秒・前／次チャプター）を表示
- 視聴済否の表示（未視聴バッジ、最終視聴日時）
- ヘッダークリックでソート
- タイトル名の変更
- 保護／保護解除（個別・グループまとめて）
- タイトルグループ表示（本体のシリーズ単位のグループ化を近似。グループ単位で畳む/展開可、
  グループまとめての保護・解除・削除）

### 本体操作
- 電源ON（「電源ON」ボタン）— ネットワークスタンバイ中（SOAP到達可）は本体へ
  `X_PowerControl` で直接電源投入（起動遷移 `PowerTransingOn` を経由して
  `PowerOn` になるまで最長2分待機）、完全オフ（到達不可）時のみ Wake-on-LAN
  （マジックパケット送信、通信失敗時は自動再送）。および通信失敗時の自動 WoL＋再試行

## 動作要件

- Python 3.9以上（標準ライブラリのみ。サードパーティ依存なし。OS不問）
- 同一LAN上のBDZレコーダー（UPnP MediaServer対応、ポート64220）
- 動作確認はBDZ-ZW1700でのみ実施（他のBDZモデルでの動作は未確認）
- Wake-on-LANは標準のsocket（SO_BROADCAST）で送信するため、OS固形ツールは不要
- MCPサーバー（`mcp_server.py`）はPython 3.10以上と `mcp` SDK が必要
  （`requirements.txt` 参照。Webサーバー本体は上記の要件のみで動作）

## 実行方法

```sh
cd recweb
cp config.json.example config.json  # 設定ファイルを作成して編集（下記参照）
python3 server.py
# → bind_ip:http_port でリッスン（既定 0.0.0.0:8100）
```

ブラウザで `http://<サーバーのIP>:8100` を開く。

`server.py` の変更時はサーバーの再起動が必要。`static/` 配下の
HTML/CSS/JSはリクエストごとにディスクから読み直されるため再起動不要。

## 設定（config.json）

`config.json` はgit管理外（環境依存の値を含む）です。
`config.json.example` を `config.json` にコピーして編集してください。

```json
{
  "host": "",                  // レコーダーのIPアドレス（空/省略可＝自動探索、下記参照）
  "bind_ip": "0.0.0.0",        // RecWebのリッスンIP（省略時 0.0.0.0＝全インターフェース）
  "http_port": 8100,           // RecWebのリッスンポート
  "client_name": "RecWeb",     // X-AV-Client-Infoの mn 値
  "mac": "001122334455"        // レコーダーのMAC（Wake-on-LAN用、空/省略可）
}
```

- `host` が空または省略の場合、起動時に **SSDP（UPnP）でLAN内を探索**して
  レコーダーのIPアドレスを自動発見し、`data/device.json` に記憶する
  （2回目の起動からは探索なしで再利用。`mac` の自動取得・記憶と同じ仕組み）。
  探索は本体がオンライン（電源ONまたはネットワークスタンバイ）で、
  **実行ホストと同一セグメント**にあることが条件。同一セグメントであっても、
  ファイアウォールの設定・複数NICやVPNアダプタの存在・アダプタの
  マルチキャスト処理などの環境要因により探索が失敗することがある。
  見つからない場合は起動時にエラー終了するので、自動取得が不安定な場合は
  `host` を明示設定することを推奨する。
- `mac` が空の場合、レコーダーがオンライン時に本体のUPnP記述
  （`description.xml` のUDN末尾12桁）から自動取得して `data/device.json` に保存する。
- MACが未取得でも本体がオンラインなら通常機能は動作する（WoLのみ不可）。

## MCPサーバー（AIクライアント連携）

`mcp_server.py` は、レコーダーの読み取り・書き込み操作をMCP
（Model Context Protocol）ツールとして公開するサーバーです
（stdio / Streamable HTTP のいずれかのtransportで動作）。
Claude Code などのAIクライアントから会話経由でレコーダー操作ができます。

### セットアップ

Webサーバー（`server.py`）は標準ライブラリのみですが、MCPサーバーは
サードパーティの `mcp` SDK を使用します（Python 3.10以上）。
仮想環境を作成してインストールしてください。

```sh
cd recweb
python3 -m venv mcp-venv
./mcp-venv/bin/pip install -r requirements.txt
```

`config.json`（上記参照）はWebサーバーと共用します（同一PCで実行する場合）。
Webサーバーと異なるPCで実行する場合、`config.json` と `data/device.json` は
git管理外のためWebサーバーのPCで記憶したIPは引き継がれず、MCPサーバーは
最初のツール呼び出し時に自身でSSDP探索を行います（上記「設定（config.json）」
参照）。同セクションのとおり自動取得は環境要因で失敗しうるため、MCP用のPCの
`config.json` に `host` と `mac` を明示的に設定することを推奨します。

### Claude Code への登録

ローカルスコープで登録する場合:

```sh
claude mcp add recweb -- /path/to/recweb/mcp-venv/bin/python /path/to/recweb/mcp_server.py
```

プロジェクトスコープ（`.mcp.json`）で登録する場合は、`.mcp.json.example` を
`.mcp.json` にコピーしてパスを編集してください。

### Streamable HTTPとして起動（リモートクライアント向け）

既定はstdio（Claude Codeのセッションごとにプロセスが立つ）で動作します。
Claude Codeを動かすPCと別のPCからレコーダーを操作したい場合や、
複数クライアントで1つのインスタンスを共有したい場合は、
Streamable HTTPサーバーとして起動できます。

```sh
/path/to/recweb/mcp-venv/bin/python /path/to/recweb/mcp_server.py \
    --http --host 0.0.0.0 --port 8400
# → http://<サーバーのIP>:8400/mcp でリッスン
```

クライアント側の登録:

```sh
claude mcp add --transport http recweb http://<サーバーのIP>:8400/mcp
```

- **レコーダーと同一セグメントのPC（webサーバーと同じPCなど）での実行を推奨**。
  この場所ではSSDPによる自動探索が成功し、取得したIP／MACを `data/device.json`
  に記憶します。MCPサーバーを動かすPCがレコーダーと別セグメントの場合、
  自動探索で見つからないため `config.json` の `host` を明示してください。
- 常駐プロセスになるため、systemdなどで運用してください。
- `--host` の既定は `127.0.0.1`（ローカルのみ）。別PCからのアクセスを認めるには
  `0.0.0.0` またはLAN/tailnetのIPを指定します（下記のセキュリティ上の注意参照）。

### 提供するツール

| 種別 | ツール |
|---|---|
| 読み取り | `status`（本体状態・再生状態）・`schedules`（予約一覧）・`titles`（録画済み番組一覧）・`epg_search`（番組表検索: keyword/channel/日付）・`epg_detail`（1番組の全情報）・`epg_channels`（チャンネル一覧）・`media_info`（HDD容量）・`prefrec_list`（おまかせ・まる録一覧） |
| 書き込み | `wake`（電源ON）・`play_title`（録画済み番組の再生）・`input_remote_key`（リモコンキー送信）・`add_reservation`（予約作成）・`delete_reservation`（予約削除）・`delete_title`（録画済み番組の削除）・`update_title`（番組属性変更）・`prefrec_create` / `prefrec_update` / `prefrec_delete`（おまかせ・まる録の作成・変更・削除） |

### 番組表検索（epg_search / epg_detail）

- `epg_search` の条件はすべて省略可ですが**少なくとも1つ必要**: `keyword`
  （タイトル・説明文・番組詳細の部分一致）・`channel`（チャンネル名の部分一致、
  例: 「日テレ」→ 日テレ１）・`date_from` / `date_to`（"YYYY-MM-DD"、期間と
  重複する放映を返す。单日なら同日を両方指定）。全角/半角は正規化（NFKC）
  されるため「日テレ1」のような半角入力でも一致します。今後の放映分を先に返します。
- `keyword` は `detail`（番組詳細: 出演者・あらすじ等）も検索対象にするため、
  詳細にのみ語が存在する番組（例: 出演者名での検索）を取りこぼしません。
- MCP応答の `detail` は応答サイズを押さえるため先頭500字程度に切り詰められます。
  全文は `epg_detail(sid, eid)` で取得します（sid/eidは検索結果の各ヒットに含まれます）。
- Webアプリの検索（`/api/epg/search`）は従来どおり `detail` 全文を返します。

### 再生操作（実機検証済み）

録画番組の再生操作をMCPツールとして公開しています
（BDZ-ZW1700・fw 34.008で実機検証）。

- `play_title` は本体のHDMI出力で再生します。**再生は常に先頭から**
  （Position指定は本体側で無効）。本体がスタンバイ／オフの場合は
  自動的に電源ONしてから再生します。
- **続きから再生**: Stopped状態で `PLAY` キーを送ると、最後に再生した
  番組をresumePointから再開します（実機検証済み）。TitleIDは不要ですが、
  任意のタイトル／任意の位置からの再開はできません。
- 停止・一時停止・早送り・巻き戻し等は `input_remote_key`（実機検証済み
  キーのみ送信可）:
  PLAY（再生／再開、Stopped状態では続きから再生）・PAUSE（一時停止）・
  PLAY_STOP（停止）・FF（早送り、連打で加速）・REPLAY（少し戻る、約-10秒/回）・
  FR（早戻し、約12倍速）・SKIP（約15〜17秒前進）・
  NEXT／PREV（チャプター間移動）・BACK（停止）。
  ※キー名は本体が厳格検証するため、推測名（REW等）はすべてエラー803です。
- `X_PlayControlTitle(Operation=stop)` は無効なため、停止はPLAY_STOPキーで
  行います。録画途中の番組を停止しても、録画済みの部分はタイトルとして
  残ります。
- 同じ操作はWebアプリでも可能です（録画タイトル一覧の「▶ 再生」ボタン＋
  再生操作バー: 再生中は一時停止・停止・早送り・巻き戻し等、停止中は
  「▶ 続きから」を表示）。検証済みキーの定義はrecorder.pyの`REMOTE_KEYS`が
  Web／MCPの共通定義です。

### 安全上の注意

- 電源オフ／スタンバイへの操作は提供しません（電源ONのみ）。
- 書き込み系ツールは本体の状態を実際に変更します。実行の可否は
  クライアント側の承認フロー（permission）に委ねる設計です。
- 認証はありません。同一LAN上のレコーダーを操作するものであるため、
  Webサーバーと同様に信頼できる環境でのみ使用してください。
- Streamable HTTPモードも認証はありません — 書き込み系ツールがネットワーク経由で
  到達可能になります。バインド先は信頼できるネットワーク（LAN/tailnet）に限定し、
  インターネットへ公開しないでください。

## セキュリティ上の注意

- 本アプリは**認証がありません**。既定では `0.0.0.0:8100`（全インターフェース）で
  リッスンするため、同一LAN内の誰でも予約の閲覧・削除・作成などができます。
- **インターネットに公開しないでください**（ポートフォワード等は行わない）。
  ローカル受信のみにする場合は `bind_ip` を `127.0.0.1` に設定してください。
  それ以外に制限する場合はファイアウォールでのアクセス制限も検討してください。

## ファイル構成

```
recweb/
├── server.py        # HTTPサーバー・API・グループ化ロジック（group_key）
├── recorder.py      # BDZレコーダー操作用クラス（SOAP/EPG/WoL）
├── mcp_server.py    # MCPサーバー（AIクライアント向けに操作をツール公開）
├── requirements.txt # MCPサーバーの依存（mcp SDK）
├── config.json      # 設定（レコーダーIP・ポート・MAC）— git管理外
├── config.json.example # 設定例（config.json へコピーして使用）
├── .mcp.json.example # MCPクライアント設定例（.mcp.json へコピーして使用）
├── static/
│   ├── index.html   # 画面レイアウト
│   ├── style.css    # スタイル
│   └── app.js       # フロントエンドロジック
└── data/            # 実行時データ（検索キーワード履歴など・git管理外）
```

## API一覧

| メソッド | パス | 内容 |
|---|---|---|
| GET | /api/status | 本体状態・重複中の予約（本体マーク基準）※1・予約一覧・タイトル数・ディスク容量・お知らせ |
| GET | /api/schedules | 予約一覧 |
| GET | /api/schedule/{id} | 予約詳細 |
| POST | /api/schedules/delete | 予約削除（ids指定・一括） |
| POST | /api/reservations/check | 予約前の重複確認 |
| POST | /api/reservations | 予約作成（追従・日時指定） |
| GET | /api/channels | チャンネル一覧（wave別） |
| GET | /api/epg/services | 番組表のサービス（ch）一覧 |
| GET | /api/epg/days | 番組表の日付一覧 |
| GET | /api/epg/programs | 指定日のprograms取得 |
| GET | /api/epg/search | キーワードによるEPG検索（タイトル・説明文・番組詳細） |
| GET/POST | /api/keywords | 検索キーワード履歴の取得/追加 |
| POST | /api/keywords/delete | キーワード履歴の削除 |
| GET | /api/prefrec | おまかせ・まる録ルール一覧 |
| POST | /api/prefrec | ルール作成 |
| POST | /api/prefrec/update | ルール更新 |
| POST | /api/prefrec/delete | ルール削除 |
| GET | /api/titles | タイトル一覧（グループ名付き） |
| POST | /api/titles/delete | タイトル削除（ids指定・一括） |
| POST | /api/titles/update | タイトル更新（保護・名前） |
| POST | /api/play | 録画タイトルの再生（id指定。必要に応じ自動電源ON・常に先頭から再生） |
| POST | /api/remote_key | リモコンキー送信（実機検証済みキーのみ: PLAY/PAUSE/PLAY_STOP/FF/REPLAY/FR/SKIP/NEXT/PREV/BACK） |
| GET | /api/config | RecWeb設定（画質リスト・まる録条件など） |
| POST | /api/wake | Wake-on-LAN送信＋起動待ち |

## プロトコルメモ

- 本体のUPnP MediaServer（TCP 64220）へSOAPアクションを送る。
  リクエストヘッダに `X-AV-Client-Info: av=5.0; mn="RecWeb";` が必須。
- 主なサービス:
  - `X_ScheduledRecording`（/XSRS）— 予約CRUD、タイトル一覧/削除、重複一覧
  - `X_PvrControl`（/X_PvrControl）— 電源状態など
  - `ContentDirectory`（/DMSContentDirectory）— 録画メディアの参照
- EPGは本体のHTTP（TCP 60151）から `EPG_<WAVE>EPG_FILE.dat` を取得し、
  XOR 0x9D + zlib解凍した `@SRV/@DAY/@EVT` レコードを解析する。
- 予約のEPG紐付きは `matchingId`（SI_PROGRAMID）の末尾フィールド＝イベントID。
- 本体が電源オフ時、SOAP通信は自動でWoLパケット送信＋再試行（3回）する。
- 予約の重複判定は本体の `conflictID`（非ゼロ＝重複状態のマーク）に従う。時間の重なりだけでは
  本体は重複と判定しないことがある（同時に録画可能な番組数までの重なりは正常扱い）。
  ※1 のパネルもこのマーク基準。

※1 `/api/status` の `conflicts` は本体マーク付き予約のリスト
（`[{id, title, start, partners: [{id, title, start}...]}]`。partners もマーク付きのみ）。

## 参考文献・謝辞

BDZレコーダーの制御プロトコル（RecBridge/SOAPアクション、EPGファイル形式）の解析には
Hiroaki氏の以下のプロジェクト（MIT License）を参考にした。感謝いたします。：

- https://github.com/hiroaki0923/bdzbridge

本アプリはプロトコル仕様に基づく独立実装であり、同プロジェクトのソースコードの引用は含まない。

## 既知の制限

- タイトルのグループ名は本体のシリーズ情報をLAN APIが公開していないため、
  タイトル書式（▼「▽・空白など）からのヒューリスティックによる近似。
  実機のグループ名と完全には一致しない場合がある。
- おまかせ・まる録の録画chフィルターはLAN経由では編集不可。
- 毎日/毎週などの連続予約は、EPG上では元の1回分にのみ「予約済」バッジが付く。
- 本体のチューナー数はLAN APIから取得できない（モデル名のみ公開）。予約の可否は
  実際に試して判定し、本体に拒否されたら（エラー830）「本体搭載のチューナー数を超える数の
  予約はできません。重複している予約を削除してください。」と表示する。
- 書き込み系APIは実機での読み取り中心の検証（予約作成→重複409フローまで）。
- 続きから再生は「最後に再生したタイトル」のみ可能（任意タイトルの任意の
  位置からの再開はLAN経由では不可、実機検証済み）。
- ライブチャンネルの切り替え（`X_ChangeLiveCh`）は効きません
  （200を返すだけ、実機検証済み）。チャンネル一覧の取得
  （`X_GetLiveChList`）は正常に動作します。

## ライセンス

Copyright (c) 2026 wada203

MIT License https://opensource.org/licenses/MIT
