# EXP-001 実施記録

## 2026-12-07　段階A

着手時の `main` は [b715006](https://github.com/ty-mmh/MG_DSP/commit/b715006d74a44bdf94e22cc2881f7c5cac00ffcb4d65be864f53d94ab46ac21d)。Windows 11、USB接続の MOONDROP Marigold 1台、Python 3.12.10、HIDAPI 0.15.0 を使用した。目的は、次の公式操作と比較できる読出し基準を残すこと。実機への照会、公式ページの観測準備、障害の模擬を別々に記録した。

| 項目 | 観測と範囲 |
| --- | --- |
| 実機からの新規読出し | 18:48:12 JST。Windows の HID インターフェース3、Consumer Control 内のベンダー入出力を照合。Report ID `4B` で選択番号1件、バンド8件、ゲイン03を1件、それぞれ1回照会。10件すべてに63バイトの応答を受信した。 |
| 初回Work原本との差 | 選択番号は0、ゲイン03は0 dB。全8バンドの周波数・Q・ゲイン・型が一致し、Q2.30の符号付き整数の差は **0 / 40語**。意味が未解明な位置も含め、応答ペイロードの差は **0 / 10件**。 |
| 原本と個体の同定 | 初回Work原本、新規原本、SHA-256、時刻付き送受信、Windows HIDAPI が再構成した記述子と差分をローカル保管。初回Work原本には一意の個体識別子がなく、今回確認できたのは読値の一致。Windows のパスや USB リビジョンから物理個体の連続性やDSPファーム版を確定することはできない。 |
| 実機変更・復元 | 今回の実機操作は上記10照会。書込・適用・保存、公式UIからの変更、逆操作、再接続後の保持、音響出力・試聴は未観測。Customの旧内容、0/7の対応、実際の適用バンク、ゲイン23、Flashの範囲が残る。 |

Work の読出し実装と、MoondropHID `5305e7e` の機種登録・native handler、Hub_Moon `9305803` の選択・ゲイン処理を再照合した。選択の送信位置に違いがあり、Hub_Moon の選択は既定で保存も伴う。SDKのEQ書込も適用・保存を連動させる。今回の基準採取に使用したのは従来の3種類の照会だけである。[固定コミットの出典と比較](../protocol-evidence.md)・[Workの読出し実装](../../Marigold-DSP-Experiment-Windows-v1.1.0/reader.mjs)

## 実験入口とローカル証跡

以下はリポジトリ直下の PowerShell 用。模擬系、操作票、保存済み原本の比較には Python の標準ライブラリを使う。実機読出しだけに Windows 用の追加依存がある。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m hardware_lab
& $py -m hardware_lab.simulation
# 実機読出しを使う環境で一度だけ
& $py -m pip install --only-binary=:all: hidapi==0.15.0
```

初回のWork単体診断を手元に持つ環境で基準を新たに採る場合の手順。時点ごとに異なるディレクトリを作る。対象の曖昧さ、未知の応答、タイムアウト、切断時には取得を中止し、不完全な記録も保持する。今回の採取済み原本は `.lab-data/exp-001/baselines/` にある。

```powershell
$original = Read-Host "初回のWork単体診断JSONのパス"
& $py -m hardware_lab.baseline capture --stage baseline --reference $original
$baseline = Read-Host "比較基準として保存した capture.json のパス"
& $py -m hardware_lab.baseline compare $original $baseline
```

各採取フォルダーには、比較元のバイト列を保存した `reference.json`、時刻付き `trace.jsonl`、対象・記述子・全送受信・読値を収めた `capture.json` を置く。完了時は `comparison.json` も保存する。各JSONのSHA-256は同じ名前の `.sha256` に保存する。異なるOS識別情報の混在や不完全な原本は操作根拠から外す。生データ、実機識別子、操作票、観測拡張のログはすべてローカル保管。

## 最初の公式操作を行うとき

1. **最初は接続前で区切る。** 新しいChromeまたはEdgeプロファイルに観測拡張を読み込み、公式ページに「対象待ち・送0・受0」が出た時点で準備ができる。再生・通知を止めて耳から外し、公式接続前の独立診断を採る。公式ツールが接続時に自動で送る内容も観測対象なので、利用者がその可能性を受け入れたときに「接続」だけを1回行う。接続で未分類送信や警告が出たらログを保存し、EQ操作は保留して独立照会に戻る。[観測拡張の導入、開始・終了の記録](EXP-001-observation.md)
2. **次の1操作を画面から決める。** 接続後の表示をローカル保存し、同じ機器に対して直前の独立診断を採る。画面に番号が明示された単独の選択があればそれを優先する。独立した選択がない場合は、実際に編集対象として表示された既存PK一段を1 dB下げる。段番号は操作票で1始まり。画面の表示値と読出値は別々に保持する。
3. **プレビューで影響を読む。** 意図する変更は一つでも全8バンド、全体ゲイン、選択番号、Customの旧内容、Flashに波及し、戻せない可能性がある。操作票には現在値と予定値、対象、照合した原本を記録する。`--record` を付けると、専用の確認入力を受けて操作前の承認をローカル保存する。公式UIで変更と保存が不可分なら必ず `--flash inseparable` を指定し別途確認する。手動のFlash保存は選ばない。
4. **利用者が公式画面で1回操作する。** 開始マーカーと操作票を先に記入する。直後のマーカーを付けてログを保存し、独立照会で全項目を比較する。応答喪失、予定外の送信・差、切断があれば操作を止める。逆操作も個別に確認し、直後と物理再接続後の読戻しを別々に保存する。操作票が存在するだけでは、送信、変更、復元のいずれも成立と判定しない。

画面と照会が競合する場合は観測を保存して先に公式ツールを閉じる。再度接続したときはその前後を新しい観測区間にし、間に状態変化があれば操作票を作り直す。接続のために操作・採取を反復する必要が生じたらそこで止め、受動採取経路を再検討する。

```powershell
& $py -m hardware_lab.baseline capture --stage pre-change --reference $baseline
$before = Read-Host "今採った pre-change の capture.json"
$uiName = Read-Host "公式画面の編集対象名"
$saveBehavior = Read-Host "画面上の保存挙動（unknown / no-explicit-save / inseparable）"
# 単独の選択が確認できた場合
$currentSlot = Read-Host "公式画面の現在番号"
$nextSlot = Read-Host "公式画面で選べる非ゼロの対象番号"
& $py -m hardware_lab.operator $before --profile $uiName --ui-slot $currentSlot --slot $nextSlot --flash $saveBehavior
```

単独選択が提供されない場合は、上の選択票の代わりに次のPK操作票を使う。プレビューを読んで実行を決めた場合にだけ、選んだ操作票のコマンド末尾に `--record` を追加して実行する。CLIから機器への設定送信は発生しない。

```powershell
$band = Read-Host "公式画面の既存PK番号（1～8）"
$freq = Read-Host "表示されている周波数（Hz）"
$bandQ = Read-Host "表示されているQ"
$gain = Read-Host "表示されている変更前ゲイン（dB）"
& $py -m hardware_lab.operator $before --profile $uiName --pk $band --ui-pk $freq $bandQ $gain --flash $saveBehavior
```

前後比較には同じ `$before` を指定する。以下は公式操作直後の例。個別に承認した逆操作直後は `post-reverse`、その記録後に利用者がUSBを再接続した場合は `post-reconnect` を用いる。読めた値が一致する時点と範囲を記録する。Flash全体や耳元での効果には別の証拠が必要である。

```powershell
& $py -m hardware_lab.baseline capture --stage post-change --reference $before
```

## 模擬試験と判定

メモリ上の機器で、変更拒否、応答前後の喪失、部分適用、切断、予定外の差、異なる個体への再接続を試した。応答が失われても読戻しは「変更前と一致」と「目的値と一致」の両方になった。応答があっても、メタデータだけが変わり係数が残る例を検出した。模擬の結果を次回の実機の応答予測や復元実績には含めない。

開発PCでPython 67件（既存41件、基準採取11件、模擬機器9件、操作票6件）、観測拡張のNodeテスト7件、既存Work版34件がすべて通過した。Chrome 158.0.8127.108 の新規プロファイルで公式オリジンの文書をオフラインの合成HTMLに置き換え、拡張の起動順と「対象待ち・送0・受0」のパネル表示を確認した。実際の公式ページでの接続・送受信と、Edgeでのパネル表示は未検証である。

私有診断や音源を含まない公開対象ファイルだけを別フォルダーに展開して再実行したところ、Python 66件、観測拡張7件、Work版33件が通過した。私有原本と照合するテストだけがPythonとWorkで各1件スキップされた。

```powershell
& $py -m hardware_lab.simulation --simulate timeout-after --reconnect retained
& $py -m unittest discover -s tests -q
node --test tests/test_hardware_observer.cjs
Push-Location Marigold-DSP-Experiment-Windows-v1.1.0
node --test
Pop-Location
```

## 2026-12-07　段階B1・公式接続前

19:24 JST、実験系 `1b03919` で、18:48の原本を参照して公式ツールの接続前に独立照会を行った。同じWindows HIDインターフェースを照合し、10照会・10応答。選択番号・03ゲイン・8段のPEQ・40語の係数に変化はなく、全10件の応答ペイロードも一致した。実行時刻・対象識別情報・原本ハッシュはローカル保管。

同時点の公式ページの配信表記は Beta 1.11.2（26B1228）。日本語の「接続を開始する」が次の観測対象である。これは接続前の記録で、公式ページからの送信内容、接続直後の設定、永続化は未観測。[公式ツール](https://hub.moondroplab.tech/)・[B1の観測手順](EXP-001-observation.md)

## 段階B1　公式プリセット一覧までの実測

利用者が提示した画面は Marigold の公式プリセット一覧で、受動記録パネルは「対象あり・送4／受4・未分類送信0・未完了0」だった。ローカルに保存された2件は記録開始時刻が異なる。以下はそれぞれの公式トップページの WebHID API で観測した件数。open は API 上の操作を表す。

| 保存時刻（JST） | 公式ページで観測した動き | 操作マーカー |
| --- | --- | --- |
| 19:36:30 | open → 選択番号の照会2回・応答2回 → close | 「接続前」が付いた時点ですでに2回の照会が終わっていた |
| 19:37:49 | open → 同じ照会2回・応答2回 → close → open → 同じ照会2回・応答2回 | 4回の応答の後に「接続直後」 |

選択番号の応答は6件とも0。各記録の未分類送信、未完了、欠落、警告は0件。観測できた送信はすべて既知の読出し照会だった。記録間には空白があり、APIのopenと利用者のクリックを一対一には対応付けられない。「接続」の1クリックに全6件を帰属させることはできない。

19:40:59 JST、実験系 `5ce4e6e` から同じWindows HIDインターフェースへ、接続操作後の独立照会を1回実施した。19:24の原本と照合し、選択番号0・03ゲイン0 dB・全8バンドのPEQ・40整数すべてが一致し、全10応答ペイロードにも差はなかった。これは取得可能な状態の前後比較で、Flash全体、再接続後の保持、再生への反映は未検証。公式ログ2件・各原本・SHA-256・相互の対応表はローカルに保管した。
