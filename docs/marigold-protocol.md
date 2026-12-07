# Marigold のスロットと EQ 復元の検証記録

手元の Marigold では、選択番号の照会が **0** を返す状態で、8バンドの生応答を保存できた。ここから Custom 7 の元の内容や、7 から 0 に戻したときの再生状態は確定できない。診断アプリで実機に送るのは読み出し要求だけとし、Flatはホスト上で生成する。聴き比べでは、記録済みの実測係数から作る逆フィルターをPC上の音源に適用する。

## この個体で観測したこと

Windows PC の読み取り専用診断で MOONDROP Marigold（VID `35D8`、PID `011C`）の応答を確認した。実機診断 JSON と通信ログはローカル保管とし、この資料にはプロトコルの形式と検証結果を記す。以下の位置はすべて、レポート ID を除いたペイロードの先頭を 0 として数える。

| 送信した照会 | 受信した内容 | 解釈できる範囲 |
| --- | --- | --- |
| `80 0F 00` | 応答位置3が `00` | 照会時の選択番号は 0 |
| `80 09 18 00 ii 00` × 8 | バンド番号0〜7。全応答63バイトで、位置7〜26に各20バイトの係数領域、位置27以降に周波数・Q・ゲイン・型。全件で位置35は `00` | 要求に指定したのはバンド番号。読出対象のバンクを指定する引数はなく、応答位置35の意味も未確認 |
| `80 03` | デコード値 0 dB | サブコマンド `03` の読み値。別のレジスター `23` の値は未採取 |

「0を選択中に読んだ8バンド」が、再生中のプリセット、専用の編集用PEQ領域、それらのコピーのどれかを判別するには、選択や内容が既知の対照記録が要る。現在の記録はこの個体の比較基準として保存する。選択番号から「工場設定0に戻せる」「0はバイパス」「7は空き」とは判定できない。[上流の読出要求・デコード](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L32-L85)

## 公開実装が送る内容

診断が参照する MoondropHID の固定コミットは `5305e7e`。調査時の main `7f6c1c4` と照合し、Marigold の機種登録、native ハンドラー、公開クライアントのスロット処理が同じことを確認した。比較対象の Hub_Moon は `9305803`。こちらが実機で確認したと記載している機種は DAWN PRO2 で、以下の相違を Marigold で検証した記録ではない。[固定版の登録](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/config/registry.js#L51-L60)・[現行版の native ハンドラー](https://github.com/shio265/MoondropHID/blob/7f6c1c478b7b25a38fbf808efb1ff0d61182cb2b/src/handlers/native.js)・[Hub_Moon の根拠と対象機種](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_hub_reverse_engineering.md#L3-L8)

| 操作 | 実装で確認したこと | この個体で未確認の点 |
| --- | --- | --- |
| 選択番号だけを変える | MoondropHID の内部関数は `01 0F ss` を1回送信。Hub_Moon は `01 0F 00 ss` を送り、既定では別途 Flash 保存も行う。どちらもペイロード表記で、`ss` の位置が異なる | どちらの位置が 7 を選択するか。選択自体の保存性、再生への反映、元の 0 へ戻す方法 |
| 書込先を選ぶ | SDK の公開 `selectSlot` 相当の処理は、書込オプションを機種の許容リストと照合する内部関数。native の候補は `7 = Custom` の1件。公開 Client に能動的なスロット切替 API はない | 選択番号とカスタム書込バンクの対応。Hub_Moon には DAWN PRO2 で両者が一致しなかった例がある |
| EQ を書いて確定する | SDK は各バンドの `01 09` ペイロード位置35に定数7を入れ、`01 0A` で各バンドを適用。Marigold の設定ではゲイン書込 `01 23` を経て、最後に `01 01` を Flash 保存として送る。引数のスロットをバンドの書込先には使わない | Custom の既存内容、適用中に他バンクから聞こえる音、保存対象の範囲、再接続後の状態 |
| ゲインを戻す | SDK は `80 03` の読み値を globalGain に入れ、書き戻すときは `01 23` を使う。Hub_Moon は `03` を DAC offset、`23` を pre-gain として個別に読み書きする | 両レジスターの初期値・独立性・有効範囲。記録した 0 dB をそのまま `23` の復元値に使える根拠はない |

SDK のスロット選択関数は handler に載るが、固定版の `src` と `tests` にこれを呼ぶ箇所は見つからなかった。Hub_Moon の送信層は63バイトにゼロ埋めしてから別途レポート ID を先頭に付ける。したがって、両実装における選択番号の位置の違いはレポート ID の数え方では説明できない。値が 0 の往路・復路だけではゼロ埋めとの区別もつかない。[SDK の選択命令](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L522-L535)・[Hub_Moon の選択命令](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L1426-L1435)・[その送信層](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L1163-L1169)

公開型が示す `writeConfig` は Custom への書込操作で、少ないバンドを渡すと残りも既定値で埋める。1バンドだけを変える実験でこの API を呼ぶと、変更対象は全8バンドに及ぶ。SDK の `verify: true` は保存命令の後で読み戻す。[公開 API](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/index.d.ts#L270-L288)・[候補7の定義](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/devices/metadata.js#L25-L27)・[スロット検査](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/validation.js#L40-L46)・[書込・適用・保存の順序](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L215-L296)・[検証のタイミング](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/client/client.js#L223-L264)・[別機種での番号の違い](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L622-L632)・[2種類のゲイン処理](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L1437-L1472)

## 元の係数を戻せるか

各バンドの受信位置7〜26を、リトルエンディアンの符号付き32ビット整数5個として保存できる。native の配置は `[b0, b1, b2, −a1, −a2]`、Q2.30 の値は各整数を `2^30` で割って得る。元バイトの比較には割る前の整数を使う。書込側では表示用の周波数・Q・ゲインから96 kHzの式で係数を再計算する。[SDK の係数計算と格納](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L135-L241)・[独立実装の係数形式](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_hub_reverse_engineering.md#L166-L178)

完全取得した8本を、丸め表示前の周波数・Q・ゲインで SDK の既定 PK 式に戻して比較した。バンド1〜5（画面の1始まり表記）は5語のうち少なくとも1語に差があり、バンド6〜8だけが全5語一致した。この採取に限り、Qとゲインを一度小数1桁に丸めた場合に40語がすべて一致することも確認した。実機内部の生成過程は未確認。設定 JSON の周波数・Q・ゲインを戻すだけでは、元の係数列を再現できないことは今回の個体で確認できた。受信の20バイトを保存しても、そのまま再送して元のDSPやFlashを復元できるという実証にはならない。SDK の読み戻し比較も、係数20バイトや再接続後の保持は調べない。[比較対象を定める SDK の関数](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/devices/verification.js#L7-L13)・[比較項目](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/devices/verification.js#L38-L68)

## 実機での書き込みを設計する前に必要な記録

1. **切替のみの往復。** 同型・同ファームの公式操作の送受信を採取できれば、操作前、既知の非ゼロ番号を選んだ直後、元の番号へ戻した直後を照合する。どの位置に番号が入るか、選択だけでバンド・ゲイン・Flash を変更する別命令が発生するかを記録する。選択番号の再読、8バンドの係数・メタデータ、ゲイン各値、必要なら同じ音源の測定結果を別々に評価する。
2. **書込先と元データ。** 同じ8バンドがどの領域から返るかを、既知の異なる内容を持つバンクで識別する。0 側の基準と、上書き対象となる7側の変更前の値を独立に取得する。係数の生バイト、型、パラメーター、書き換わるゲイン各値を回収し、どの値をどの書込命令で復元するかを対にする。選択を0へ戻す操作と、変更済みのCustom内容そのものを戻す操作には、それぞれ復元確認が要る。
3. **適用・保存・中断。** 1本ずつの適用後、ゲイン変更後、保存直前、保存後に中断した状態をまず模擬する。送信が成立して応答だけを失った場合も含める。再開時は同じ機器を読み直し、変更前・目的値・部分適用・判別不能を見分ける。途切れたコマンドの再送、初期化、保存の自動実行は復旧扱いにしない。将来の実機試験では、逆操作直後の再読と電源再投入後の再読を別々に残して初めて、今回の変更に対する復元範囲を示せる。

この版にはこれらの書込・復旧命令を送る経路を設けない。比較用の Flat はホスト側の模擬設定として扱う。実機での選択 `01 0F`、係数書込・適用 `01 09 / 01 0A`、ゲイン変更 `01 23 / 01 03`、Flash 保存・リセット、ファームウェア更新、DAWN PRO2 専用の RAM 操作は実行対象外。特にリセットの結果を個体の変更前の値へ戻す根拠はない。[SDK のリセット関数](https://github.com/shio265/MoondropHID/blob/5305e7ee40ede585d7d08e6323009501de08a8cc/src/handlers/native.js#L508-L527)・[DAWN PRO2 の対象ファーム制限](https://github.com/MiyukiVigil/Hub_Moon/blob/930580386d890381b5babfd25e954e743ad0924f/moondrop_control.py#L1328-L1341)

## 2026-12-07追記：探索方針の変更

上記はWork v1.1.0時点の観測・読み取り専用版の制約であり、当時の判断を記録したもの。実機の未確認事項は解消していない。利用者は、完全な復元の証明を待つのではなく、限定したリスクを受容して実機操作と復元を探索する方針を採択した。[EXP-001](experiments/EXP-001-hardware-dsp-write.md) は独立した実験系での操作範囲・停止条件・記録を定める。通常プレイヤーとWork版は引き続き読み取り専用である。

## EXP-001 初回書き込み後の観測（2026-12-07）

公式エディターで1321 Hz段のゲインを1 dB下げて書き込み、接続したまま独立に読み戻した。選択番号と全8段の応答位置35がともに0から7になった。ゲイン23は0から−0.5 dBに変わり、同じ時点の03は0 dBを返した。この個体では二つの読み値が異なる状態を観測できた。位置35の意味、実際の再生バンク、再給電後の保持は未確定である。[公式送信と全8段の読戻し](experiments/EXP-001-results.md)

同日20:23 JSTにUSBを1回抜き差しして再度照会した。選択番号7、全8段の設定と40係数、ゲイン23の−0.5 dB、ゲイン03の0 dBが保持され、11応答すべてが書き込み直後とバイト単位で一致した。位置35と実際の再生バンクとの対応は未確定である。[再接続前後の比較](experiments/EXP-001-results.md#usbを1回抜き差しした後の保持2026-12-07)
