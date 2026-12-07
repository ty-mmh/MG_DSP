# EXP-002　同じホスト出力で N と一段復元を聴く

N は8段中立、S1〜S8は指定した一段だけが初期PEQの条件。いずれも選択7・両ゲイン0 dBとする。下記の試聴セッションは対象条件の11応答693バイトを照合できた時点で作成できる。段階Eでは初期の選択0を読み戻したため、Eの原本からNの試聴セッションは作れない。[段階E](EXP-001-stage-e.md)・[EXP-002計画](EXP-002-factory-peq-decomposition.md)

## 最初に決める区間

1. Audio Laboratory Playerで手元の音源を開き、出力先を選ぶ。試す録音版と同じ一節を耳で選び、開始・終了と出力先を入れたセッションを保存する。例ではこのファイルを `template.json` と呼ぶ。各条件に同じファイルを使う。
2. 実機変更は停止中に行う。Nの基準採取または単段試行に成功したら、その時の読戻し原本を試聴に使う。読戻し後にUSBを抜き差ししたり設定を変えた場合は、その履歴に対応する新しい読戻し・セッションを使う。過去のセッションは記録時点の分析に使える。
3. 装着、左右、Windowsのミキサー音量・拡張機能、試聴前にほかの機器で聴いたかを自由記述に残す。ソフトウェア内のゲイン固定と耳元の音圧は別に扱う。

## 確認済みの読戻しからセッションを作る

以下はリポジトリ直下のPowerShellで実行する例。変数にはローカルに保存したファイルのパスを入れる。`$factory` は段階Cの選択7直後、`$neutral` は段階D最終、`$observation` は段階E。これらは基準原本で、`$nReadback` と `$s1Readback` が今回の試行で確認した各条件の原本。S1のセッションはS1の成功後に作る。

```powershell
$player = '.\.venv\Scripts\python.exe'
$commonArgs = @('--factory', $factory, '--neutral', $neutral, '--observation', $observation, '--template', $template)
& $player -m hardware_lab.decomposition_listen session @commonArgs --readback $nReadback --condition N --out .lab-data/exp-002/listening/N.json
& $player -m hardware_lab.decomposition_listen session @commonArgs --readback $s1Readback --condition S1 --out .lab-data/exp-002/listening/S1.json
```

両方でホストをOriginalに固定する。既定の共通ゲインは初期原本から全10条件のモデル利得を求め、安全上限を0.1 dB単位で減衰側に丸めた値。さらに各条件の全曲PCMを検査し、上限を超える場合は停止する。固定値を下げる場合は全条件に同じ `--common-db` を指定し、新しいセッションを作る。試聴音量の既定は−36 dBで、全条件に同じ `--volume-db`（−80～−24 dB）を指定できる。ホストPCMのSHA-256は共通減衰後・試聴音量適用前の全曲float32バッファを対象とし、比較時は試聴音量と出力先IDも照合する。

## 先に聴感を記録する

1. プレイヤーの「ファイル → セッションを開く」で、今確認した実機条件のファイルを選ぶ。画面上部で条件名と**読戻し時点**を確認する。プレイヤーは機器設定の変更を監視しない。停止状態で聴感ノートが開き、区間ループ・共通ゲイン・Original・試聴音量を復元する。
2. 「再生」で試聴し、聴き取れた音、差を感じなかった箇所、判断できない箇所を記録する。「現在の条件でメモを記録」からセッションを保存する。ノートには実際の再生条件、出力先、読戻しSHA、全曲ホストPCMのSHAが残る。再生中に取得できたストリーム情報も残る。試行間の本体変更は停止してから、Hardware Labで個別に操作する。
3. 印象を書いた後で「信号分析」を開く。そのセッションのSource、Host Original、Estimated Device Output（読戻した40係数の正方向モデル）でスペクトログラム、波形、FFT、帯域別減衰を確認できる。聴感が変わった場合は新しいメモとして残す。

## 2条件のスペクトログラムと減衰を並べる

両方のセッションで選択区間を揃え、保存する。次の例は左チャンネル、250～2000 Hzの帯域を指定する。右は `--channel R` で個別に分析できる。

```powershell
& $player -m hardware_lab.decomposition_listen compare --control .lab-data/exp-002/listening/N.json --candidate .lab-data/exp-002/listening/S1.json --out .lab-data/exp-002/listening/N-S1-L --fft 4096 --hop 1024 --band 250 2000 --channel L --range-db 120
```

| ローカルに保存するファイル | 内容 |
| --- | --- |
| `comparison.png` | Source、固定Host、推定N、推定Siの共通時間軸・対数周波数軸・dBFS色目盛。Si−Nと帯域別減衰も表示。差分図の色幅は±12 dB。 |
| `measurements.npz` | 各観測点の周波数、時間列境界、dBFSスペクトログラム、帯域エネルギーの時間変化、クリップ前の差分値。両条件の有限値を比較できないセルはNaN。 |
| `comparison.json` とSHA側車 | モデル・ホスト・元音源それぞれの選択区間RMSとピーク、分析条件、音源・ホスト・読戻し原本のSHA、セッションID・保存版のSHA・ノート件数。正確な無音のdBFSはJSONでnull。 |

解析は曲頭からフィルターを連続計算し、区間内に完全に入る周期Hann窓を使う。NとSiのモデルは同じ96 kHz、FFTサイズ、ホップ、チャンネルで計算する。Sourceはデコード時の音源レート、表示周波数の上端は各観測点で共通に表示できる範囲とする。二つの推定出力の差には装着、DAC、アンプ、ドライバー、OSのミキサー処理は含まれない。聴感とモデルの対応は各試行の記録から評価する。
