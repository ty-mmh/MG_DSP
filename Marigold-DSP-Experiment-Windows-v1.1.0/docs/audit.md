# Marigold の接続と EQ 読み出し

2026-12-01 に MoondropHID の `main`（`5305e7ee40ede585d7d08e6323009501de08a8cc`）を確認した。この版の公開 `connect()` は、機種を照合し、HID を開き、機種情報と切断監視を準備する。接続だけで EQ、プリアンプ、選択スロットを変更したり、Flash に保存したりする経路は見つからなかった。この結論が対象とするのはアプリが送る命令であり、Windows の USB 列挙やファームウェア内部での起動処理は実機未確認である。[接続の公開入口](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/client.js#L144-L172)・[HID を開く箇所](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/hid/connection.js#L106-L122)・[追加機能は関数を登録するだけ](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/devices/settings.js#L10-L43)

上流自身のメモリ内模擬機器に製品名 `MOONDROP Marigold` を与え、公開 API も実行した。`inspectDevice()` では open 0 回・送信 0 件、`connect()` 後は open 1 回・送信 0 件だった。`readConfig()` で下表の10要求を観測し、`disconnect()` 後も送信は計10件だった。スロット7、8バンド、−2 dB は、この模擬機器が返した値である。[上流テスト用トランスポート](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/tests/helpers/transport.js#L3-L20)・[模擬応答の生成](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/tests/helpers/device.js#L15-L81)

## 機種の照合と HID インターフェース

- 上流の `inspectDevice()` は `requestDevice({ filters: [] })` を呼び、最初のインターフェースから記述子を取得する。ここでは HID を開かず、出力レポートも送らない。ブラウザーは１台の機器について複数の `HIDDevice` を返すことがある。[上流の inspection.js](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/hid/inspection.js#L5-L17)・[Chrome の WebHID 解説](https://developer.chrome.com/docs/capabilities/hid#open)
- 上流の `connect()` は登録済み VID で選択候補を絞る。先頭にベンダー定義のコレクションがないと、過去に許可された機器から同じ VID/PID かつ `usagePage >= 0xFF00` のものを探す。同型機が複数ある環境では VID/PID だけで筐体を特定できない。本ツールで EQ を要求する対象は今回の選択結果に限定する。[上流の候補選択と機種照合](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/hid/connection.js#L23-L76)
- 対象の登録名は `Marigold` と `MOONDROP Marigold` の２つ。照合には両者が登録されたグループの VID と製品名を使う。レジストリには Marigold 固有の固定 PID は掲載されていない。この機種の PID は到着した個体の値を記録する。WebHID が公開する ID・製品名・コレクションから、シリアル番号や USB Audio の対応サンプリング周波数／ビット深度は取得できない。[上流の機種登録](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/config/registry.js#L9-L66)・[HIDDevice の公開プロパティ](https://developer.mozilla.org/en-US/docs/Web/API/HIDDevice#instance_properties)

## 現在値を返す３種類の問い合わせ

上流の `readConfig()` は現在のスロットを１度問い合わせ、バンド０～７、プリアンプの順に読む。正常完了時は計10要求。出力レポート ID は全て `0x4B`。表のバイト列は16進表記で、レポート ID を含まない。バイト位置は応答ペイロード先頭を 0 と数える。[公開 API の呼び出し順](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/client.js#L119-L137)・[native のレポート仕様と順序](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L10-L121)

| 照会 | 出力ペイロード | 対応する入力ペイロード |
| --- | --- | --- |
| 選択中のスロット | `80 0F 00` | 先頭 `80 0F`、4バイト以上。位置3がスロット ID |
| EQ バンド i（0～7） | `80 09 18 00 ii 00` | 先頭 `80 09`、34バイト以上、位置4が要求した i。27–28が周波数 Hz（16ビット符号なし）、29–30が Q、31–32がゲイン dB（ともに16ビット符号付き ÷ 256）。すべてリトルエンディアン。33が種類（1＝LSQ、2＝PK、3＝HSQ） |
| プリアンプ | `80 03` | 先頭 `80 03`、5バイト以上。3–4がゲイン dB（リトルエンディアン、16ビット符号付き ÷ 256） |

WebHID の `sendReport()` はホストから機器へデータを届けるため、読み出し時にも使う。動作を決めるのはペイロードであり、上の３種類は native の `COMMAND_READ`（`0x80`）で始まる。上流は応答待ちを送信前に登録し、既定で要求ごとに 1,000 ms 待つ。入力のレポート ID が出力と異なるファームウェアを考慮し、応答の対応付けにはペイロードを用いる。入力値を再解析する際は実際のレポート ID と受信バイトの両方を見る。[上流の送受信とタイムアウト](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/hid/transport.js#L9-L44)

## JSON の値を解釈するとき

- **プロファイルと実測**　Marigold の定義はピーキング8バンド、バンドゲイン −12～+6 dB、Q 0.1～10、手動プリアンプ、設定読み出し対応。FreeDSP Pro は同じ native でも ±12 dB、ロー／ハイシェルフ対応、プリアンプを機器側で扱う設定。native 用の `Custom = 7` はソフトウェアが提示するスロット候補で、実機の現在値は `80 0F` の応答にある。Marigold の個別の追加設定は公開メタデータ上で空であり、ファームウェアの全機能の有無は判定できない。[制約](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/config/constraints.js#L2-L55)・[FreeDSP Pro の上書き](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/config/registry.js#L51-L67)・[公開メタデータの組み立て](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/devices/metadata.js#L7-L49)
- **未知のバンド**　上流は未知の種類コードを PK にし、周波数が `10 < Hz < 24000` を外れると `disabled: true` と代替値を返す。この判定は有効／無効ビットの直接観測ではない。想定外の値を調べるには、元の入力バイトと型コードを確認する。[上流のデコード](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L36-L63)
- **未取得と 0 dB**　プリアンプを取得できない場合、上流の低層ハンドラは一時的に 0 を返し、同時にエラーを付ける。上位の `readConfig()` はこのエラーを検出して `INCOMPLETE_READ` とする。欠測から 0 dB は導けない。[低層での代替値](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L96-L121)・[上位での完全性確認](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/client.js#L119-L137)
- **読み戻し検証**　11月7日の更新には診断、タイムアウト、中断、書き込み後の読み戻し検証が含まれる。`writeConfig(..., { verify: true })` は書き込み後に現在値と期待値を比較する処理なので、初期状態の採取には使えない。また、８バンドを順次取得する方式では、取得中に別アプリが設定を変えると異なる時点の値が混ざる。受信時刻と生の応答を残すとその後の比較に役立つ。[11月7日のコミット](https://github.com/shio265/MoondropHID/commit/414881ee597ef9c4eaafb04432de3c58a1032f94)・[書き込みと読み戻しの順番](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/client.js#L223-L264)
