# Marigold 診断の出典と読み取り範囲

## 実機から取得された記録

2026年12月、Windows の Edge と読み取り専用診断ツールで採取した実機記録をオフラインで照合した。ローカルに保存した診断原本と Work 1.1.0 のバックアップは、ファイル全体の SHA-256 が一致した。実機の VID/PID は `35D8:011C`、レポート ID は送受信ともに `4B`。次の位置はレポート ID を含まないペイロードの先頭を 0 として数える。

| 読み取り対象 | 記録された送信 | 対応した受信 |
| --- | --- | --- |
| 選択番号 | `80 0F 00` | 位置3の値は0 |
| PEQ の8段 | `80 09 18 00 ii 00` の ii を 0〜7 にして各1回 | 全8応答で位置4が要求の段番号と一致。位置7〜26に係数20バイト、位置27〜33に周波数・Q・ゲイン・型 |
| ゲインの読み値 | `80 03` | 位置3〜4を符号付きリトルエンディアン整数として読み、256で割った値は0 dB |

10要求すべてに応答があった。各段の20バイトをリトルエンディアンの符号付き32ビット整数5個として取り出し、8段・計40語を再符号化した結果が元の160バイトと一致した。原本・係数列・通信ログは手元の検証環境で管理する。

## 上流実装で確認したこと

2026年12月7日に、指定コミットのソースファイルを直接取得して照合した。

| 出典 | 確認内容 |
| --- | --- |
| MoondropHID `5305e7ee40ede585d7d08e6323009501de08a8cc` | Marigold を native ハンドラーの `peq8Band6dBPkOnly` として登録する。[機種定義](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/config/registry.js#L51-L60) |
| 同コミットの native ハンドラー | 選択番号の照会、段単位の照会と表示値のデコード、`03` のゲイン照会を実装している。書き込み側の係数設計は96 kHzで、並びは `[b0, b1, b2, -a1, -a2]`。各係数を `2^30` 倍し、最も近い整数を格納する。[照会コード](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L32-L85)・[係数設計と配置](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L135-L242) |
| Hub_Moon `930580386d890381b5babfd25e954e743ad0924f` | 係数順・Q2.30の説明が一致する。実機で試した機種は DAWN PRO2。ゲインの `03` と `23` を別々に扱い、選択番号の設定時に使うペイロード上の位置も MoondropHID と異なる。[根拠と機種](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_hub_reverse_engineering.md#L3-L8)・[係数](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_hub_reverse_engineering.md#L166-L177)・[選択番号とゲイン](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L1426-L1472)・[MoondropHID の選択番号](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L522-L527) |

## Work の再生経路と記録

同梱版はブラウザーの Web Audio と WebHID、標準ライブラリの Python HTTP サーバーで構成されている。試聴は `AudioContext` の96 kHzでデコードし、全曲を `OfflineAudioContext` の IIR で事前処理する。順方向と逆方向のピークを考慮して両モードに共通のゲインを設ける。再生時は同時刻に2本を開始し、ゲインを滑らかに切り替える。出力先は OS・ブラウザー側の選択による。[Work の試聴コード](../Marigold-DSP-Experiment-Windows-v1.1.0/audition.mjs)

手元の過去の実験ログ `marigold-experiment-2026-12-07T06-27-59-147Z.json` に、330.228秒の「竈門炭治郎のうた(Live).flac」を用いた試聴と共通ゲイン約 −7.935 dB が記録されている。observations 配列の2件は診断記録で、聴感の自由記述は audition.note にある。この値は当時の実装と曲の組み合わせに対応する。新プレイヤーとの比較では処理条件を別々に記録する。個人セッションの原本はローカル保管とした。

## 読み取り専用の境界と未解決事項

Work の `reader.mjs` は内部で3種類の読出要求を組み立てる。段番号の許容範囲は0〜7で、送信レポート ID は定数 `4B`。公開入口は任意のペイロードを受け取らない。12月7日に Work のディレクトリで `node --test` を実行し、既存33テストすべて通過した。通信試験は模擬HIDで行った。[送信層](../Marigold-DSP-Experiment-Windows-v1.1.0/reader.mjs)・[読出テスト](../Marigold-DSP-Experiment-Windows-v1.1.0/tests/reader.test.mjs)

現在の資料で決められるのは係数の設計レートと取得時の値まで。相殺モデルでは、実際に聴いている経路で取得済みの8段が働くと仮定する。実機内部の演算レート、選択0と Custom 7 の対応、読出バンク、変更前の Custom、ゲインレジスターの独立性、Flash の保存範囲、中断後・再接続後の復元は未検証である。将来の別実験には、バンクを識別できる基準記録、影響する全項目の変更前データ、部分適用・通信断の識別方法、復元直後と再給電後の独立した検証が必要となる。[プロトコル調査と証拠の範囲](marigold-protocol.md)
