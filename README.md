# gt7tui

Gran Turismo 7（PS4）のUDPテレメトリを受信・表示・記録するためのターミナルUI（TUI）フロントエンドです。Salsa20復号および構造体オフセット解析によりパケットをデコードし、[Textual](https://github.com/Textualize/textual) ベースのビジュアルメーターとして描画します。

- **対象環境**: Gran Turismo 7（PS4 / 同一LAN）
- **プロトコル参考**: [Bornhall/gt7telemetry](https://github.com/Bornhall/gt7telemetry) およびコミュニティ調査（PDTools issue #14）

## 主な機能

- **3つの動作モード**: 実機受信（`--live`）、オフライン再生（`--replay`）、PS4不要のデモ（`--demo`）
- **生パケット録画**: `--record` でテレメトリ受信およびハートビート送信の全UDP通信をタイムスタンプ・方向付きで `*.gt7cap`（v2形式）に保存
- **ハートビート種別切替**: `A`（`0x128`）、`B`（`0x13C`）、`~`（`0x158` / デフォルト）を選択可能
- **視認性重視の画面構成**: ゲーム画面に隠れがちな情報を太いブロックバー＋数値で1画面に集約する `Overview`、配信・常時表示向けの `--stream`、詳細解析用の `Detail` を搭載
- **レスポンシブ表示**: ターミナル幅に応じて2カラム（compact / wide / ultra）と1カラム縦積み表示を自動切替
- **柔軟な設定**: `gt7tui.json` でしきい値、配色、ハートビート種別、車両ごとの駆動方式を上書き可能

## 動作要件

- **Python**: 3.11 以上
- **ネットワーク**: PS4と同一LAN上にあること（UDP受信 `33740` / ハートビート送信 `33739`）
- **依存パッケージ**: `pycryptodome`, `textual`

## セットアップ

### Linux / macOS / Termux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -e .
```

### Windows（PowerShell）

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -e .
```

## 使い方

### 基本コマンド

```bash
python -m gt7tui -h                                                # ヘルプ表示（引数なしでも表示）
python -m gt7tui --live 192.168.55.253                             # PS4からライブ受信
python -m gt7tui --live 192.168.55.253 --record captures/race.gt7cap  # 受信しながら録画
python -m gt7tui --replay captures/race.gt7cap                     # 録画ファイルを再生
python -m gt7tui --replay captures/race.gt7cap --speed 4.0         # 4倍速で再生
python -m gt7tui --demo                                            # PS4不要のデモ実行
```

### ヘルパースクリプト

```bash
# Linux / macOS / Termux
./scripts/run_gt7tui.sh --live <PS4_IP>   # --demo, -h も指定可能
```

```powershell
# Windows (PowerShell)
.\scripts\run_gt7tui.ps1 -Live <PS4_IP>   # -Demo, -h / Get-Help も指定可能
```

### CLIオプション

| オプション | 説明 |
| --- | --- |
| `--live <PS4_IP>` | 指定したIPのPS4からUDPテレメトリをライブ受信 |
| `--replay <FILE>` | 記録済みの `*.gt7cap` ファイルを再生 |
| `--demo` | PS4なしでデモデータを表示 |
| `--stream` | 配信・常時表示モード（Overviewのみ表示） |
| `--heartbeat {A,B,~}` | ハートビート種別（デフォルト: `~`、`0x158` 拡張パケット） |
| `--record <FILE>` | 生UDP通信を記録（ライブ時のみ） |
| `--speed <FACTOR>` | リプレイ時の再生速度倍率 |
| `--bind` | バインド先アドレスを指定 |
| `--recv-port` | UDP受信ポートを指定 |
| `--send-port` | ハートビート送信ポートを指定 |
| `--timeout` | 通信タイムアウトを指定 |
| `--refresh-hz` | 画面更新レート（Hz）を指定 |
| `--version` | バージョンを表示 |

### キーボード操作

| キー | 動作 |
| --- | --- |
| `1` | Overview 画面へ切替 |
| `2` | Tyres 画面へ切替 |
| `3` | Detail 画面へ切替 |
| `r` | 再接続 |
| `?` | ヘルプを表示 |
| `Esc` | ヘルプを閉じる |
| `q` | 終了 |

## 画面・レイアウト

### Overview

ゲーム画面に隠れがちな情報を優先し、1画面に太いブロックバー＋数値で配置しています。速度・ギア・RPM・ラップは1行のリファレンスストリップに表示されます。

- **ペダル（縦型 THR / BRK）**: 操作入力と物理出力を並列表示し、介入差分を色分け表示。TCS / ASM フラグとピーク差分の短時間ラッチに対応
- **駆動方式・EV/HEV**: 駆動方式レイアウトと履歴シェアバー、モーターアシスト／回生、個別モーター出力を表示
- **タイヤ・サスペンション**: 各輪の温度・スリップ・サスペンションバー（温度・危険域カラー）とバランス
- **Gマップ**: ステアリング角／角速度、sway / heave / surge センターバー
- **車両状態**: ブースト、油圧／油温、水温、燃料／充電、クラッチ、RPMバー

### 配信・常時表示モード（`--stream`）

- Overviewのみを表示し、タブバー・フッターを非表示（`RECV` / `STALE` / `DEMO` のステータス行は維持）
- キャプチャ時のコントラストを重視した固定レイアウト・黒背景
- フィード停滞時は古い値をそのまま残さず、全パネルを暗転させて赤字で `STALE <age>` を表示

### Detail

セッション情報、ギアリング（9/10速対応）、ダイナミクス、名称付きフラグ、既知／未知フィールドを確認できます。

### レスポンシブレイアウト

フルスクリーンFHDターミナルでの利用を想定し、バー幅はターミナル幅に追従します。`120x36` 以上であれば Overview がスクロールなしで収まります。

| ターミナル幅 | レイアウト |
| --- | --- |
| `180` 列以上 | 2カラム（ultra） |
| `130`〜`179` 列 | 2カラム（wide） |
| `110`〜`129` 列 | 2カラム（compact） |
| `110` 列未満 | 1カラム（縦積みスクロール表示） |

## 設定（`gt7tui.json`）

カレントディレクトリ直下の `./gt7tui.json`（任意）を読み込みます。設定の優先順位は **デフォルト < `gt7tui.json` < CLI引数** です。

```json
{
  "network": {
    "heartbeat": "~",
    "drive_layouts": {
      "3572": "AWD",
      "1537": "FWD",
      "3568": "FWD",
      "3561": "FWD",
      "3219": "RWD",
      "2120": "AWD"
    }
  },
  "ui": {
    "refresh_hz": 20.0,
    "show": { "dashboard": true, "tyres": true, "detail": true }
  },
  "thresholds": {
    "tyre_temp": { "cold": 60.0, "optimal_min": 80.0, "optimal_max": 100.0, "hot": 110.0 },
    "fuel": { "low_percent": 15.0 },
    "slip": { "warn_ratio": 1.10 }
  },
  "colors": { }
}
```

## キャプチャ形式（`*.gt7cap` v2）

- ヘッダ: `GT7TCAP\0` + version 2
- 各レコード: `timestamp (float64)` / `length (uint32)` / `direction (uint8)` / `port (uint16)` / `reserved (uint8)` + 生ペイロード
- `direction`: `0` = 受信テレメトリ、`1` = 送信ハートビート
- リプレイ時はハートビートの復号キーを自動判別します

## テレメトリ仕様メモ

### パケット内容

- **基本パケット（`0x128`）**: speed, RPM, pedals, gear, tyres（温度・半径・角速度・サスペンション）, road plane, lap times, position, flags
- **拡張パケット（`~` / `0x158`）での追加項目**:

| オフセット | 内容 |
| --- | --- |
| `0x128` | ステアリング角（rad） |
| `0x12C` | ステアリング角速度（rad/s） |
| `0x130` / `0x134` / `0x138` | sway / heave / surge（車体モーション） |
| `0x13C` / `0x13D` | 物理スロットル／ブレーキ出力 |
| `0x13E` | 車両タイプ（car type） |
| `0x13F` | エネルギー回生フラグ |
| `0x140`–`0x14C` | 個別モーター出力（一部車両のみ） |
| `0x150` | モーターアシスト（`1 = MAX`） |
| `0x154` | エンジン出力 |

### ステータスフラグ

| オフセット | ビットマスクと意味 |
| --- | --- |
| `0x8E` | `0x80` Night/Day, `0x40` Handbrake, `0x20` RevLimit, `0x10` ClutchOff, `0x04` Loading, `0x02` Paused, `0x01` Racing |
| `0x8F` | `0x08` TCS, `0x04` ASM, `0x02` LowBeam, `0x01` HighBeam |

### 補足事項

- タコメーターの上限値は、GT7タコメーター上に刻印されたレブリミット値を使用します。シフトポイントは `rev_warning` を参照します。
- HEVバッテリーのSOC自体は配信されないため、HV Battery パネルではモーターアシスト／回生フロー（`0x150`）と個別モーター出力を表示します。
- 一部のAWD車は低速時のみ第2軸を駆動するため、車両ごとの駆動方式は `gt7tui.json` の `drive_layouts` で指定してスリップベースの判定を上書きできます。

## トラブルシューティング

- **`WAIT` のままデータが届かない**: PS4のIPアドレス、同一LAN接続、GT7で走行中であること、およびUDP `33740` / `33739` の到達性を確認してください。
- **拡張フィールドが空になる**: ライブ受信・録画時は `--heartbeat ~`（デフォルト）を使用してください。`A` パケットには拡張フィールドが含まれません。
- **ターミナルが狭く表示が崩れる**: レイアウトは自動切替されます。110列未満ではパネルが1カラムの縦積みスクロール表示になります。

## ライセンス

GPL-3.0-or-later（詳細は `LICENSE` を参照してください）。
