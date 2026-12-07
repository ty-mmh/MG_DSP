# Audio Laboratory Player

Windows でローカル音源の同じ一節を繰り返し聴き、Marigold の **Original（A）** と **Flat（B）** を切り替えて観測するプレイヤーです。聴感メモを先に残し、後から同じ区間のスペクトログラムや帯域別減衰曲線を開けます。

**A** は逆補正なし、**B** はホストで実機から採取した8段の逆フィルターを適用します。両方に同じ減衰と試聴音量がかかります。Marigold 本体の DSP は動作したままです。相殺の解釈には、採取した8段が実際の再生経路で有効であるという仮定があります。

**実験の現況（2026-12-08）**　02:57にCustom 7の全8段中立を確認し、スマートフォンでの試聴後、03:55にPCで選択0・初期PEQを読み戻しました。04:07に選択番号だけを7にすると、前回Custom 7で読んだ初期PEQと693/693バイトが一致し、両ゲインは0 dBでした。スマートフォン再生中の適用状態は未確認です。[再選択直後の照合](docs/experiments/EXP-002-results.md#second-phone-selection)・[02:57の中立対照](docs/experiments/EXP-002-results.md#rebuilt-neutral)

## 実機での検証環境

開発には **Windows 11 PC に USB-C 接続した MOONDROP Marigold 実機**を使用しています。読み取り専用の WebHID 診断で8バンドの係数を取得し、WASAPI 共有モードで出力先・再生位置・A/B 切替・ループを検証しました。実機での出力試験にはデジタル無音を使っています。この PC では、アプリのストリームは 96 kHz、Windows の共有ミックスは 48 kHz でした。[実機での検証記録](docs/testing.md) · [分析表示中のタイミング測定](docs/playback-timing.md)

実機診断 JSON、生の HID 送受信ログ、購入音源はローカルに保管します。通常プレイヤーと同梱のWork版は読み取り専用です。実機設定の変更は独立したHardware Labまたは公式ツールで利用者が操作し、実験手順と集計結果を公開しています。

## 起動

1. Windows でルートの **[start.cmd](start.cmd)** を起動します。動作確認環境は Python 3.12（Tk 付き）と PATH 上の FFmpeg / FFprobe 8.0.1 です。初回はこのフォルダーに仮想環境を作り、不足する Python パッケージを取得します。導入後の試聴・計測はオフラインでできます。
2. 初回は「DSP プロファイル → 診断 JSON を取り込む」で、自分の Marigold の**単体診断 JSON**を選びます。取得するには、「診断」メニューから Work の読み取り専用ツールを開き、「機器を選択 → EQを読み取る → JSON を保存」を使います。取り込んだ原本は SHA-256 をファイル名にして `.lab-data/profiles/` に保存します。以後は保存した診断で、機器を接続せずに区間解析やメモの記録ができます。
3. 「音源を開く」から手元の FLAC または WAV を選びます。M4A のデコードにも対応します。全曲のピークと数値異常の確認が終わると「準備完了」と表示します。
4. 出力先に Marigold が選ばれていることを確認して「再生」を押します。初回の試聴音量は **−24 dB**、再生中に A/B を切り替えられます。画面には音源、DSP、WASAPI ストリーム、Windows 共有ミックスの各フォーマットが表示されます。

## 長音を比較する

1. 「竈門炭治郎のうた (Live)」を開き、対象の音を耳で選びます。「開始」「終了」に秒を入力するか、それぞれの「現在位置」で印を付けます。「区間ループ」をオンにして「区間を記録」を押します。
2. 「聴感ノート」で区間または再生位置を選び、気づいたことを記録します。グラフを確認した後のメモには「直近の分析条件を添付」も使えます。
3. 「信号分析」で **Host Output → Spectrogram → 選択区間を分析** を選びます。上下の A/B に同じ軸と色目盛を使います。クリックすると同じ窓・同じ周波数ビンの値と B−A を読めます。グラフ上のドラッグで区間を絞り、下部のツールバーで時刻・周波数を拡大できます。
4. **Band decay** に切り替え、帯域の下限・上限を Hz で入力して「適用」を押します。各曲線の高さと時間方向の下がり方を別々に読み取れます。**Estimated Device Output** に切り替えると、同じ条件で採取係数を正方向に通した推定を比較できます。
5. 「セッションを保存」でメモ・ループ・分析設定・試聴条件を JSON に保存します。「ファイル → セッションを開く」で音源とプロファイルを照合して、停止状態で再開します。

操作例として、過去の Work の切替位置に近い **309.125～311.125 秒** を計算済みです。この開発PCでは「ファイル → セッションを開く」で `.lab-data/Marigold-309s.json` を選ぶと、該当曲・ループ・分析条件が揃った停止状態から始められます。このJSONは手元の音源パスを含むためローカル保管です。利用者が長音を指した時刻は、実際に聴きながら選べます。[対象 FLAC の計測条件と結果](docs/measurements.md)

## 資料

| 調べたいこと | 資料 |
| --- | --- |
| 既存資産・技術選定・制約 | [初期設計](docs/design.md) |
| 再生経路・観測点・単位・安全処理 | [アーキテクチャ](docs/architecture.md) |
| 実機観測・上流・未確認のバンクと復元条件 | [Marigold のプロトコル](docs/marigold-protocol.md)、[固定コミットの照合](docs/protocol-evidence.md) |
| 聴感実験の進め方 | [実験計画](docs/experiment.md)、[ThinkingTank](ThinkingTank/README.md) |
| 保存形式・検証 | [セッション JSON](docs/session-format.md)、[テスト結果](docs/testing.md)、[DSP・音源の計測値](docs/measurements.md) |
| 分析画面を開いた際の再生ノイズ | [修正前後のタイミング測定と再現手順](docs/playback-timing.md) |

## 利用範囲

モノラル／ステレオの 8～384 kHz 音源を扱います。ネイティブ PCM と96 kHzの比較信号を一時ディスクに置くため、今回のステレオ曲では処理中に約1.27 GBを使います。終了時に解放します。楽曲本体、作業用 PCM、ローカルセッション、仮想環境を配布物に含めません。

出力は Windows WASAPI 共有モードです。OS ミキサー、拡張機能、DAC、アンプ、ドライバー、装着状態を含む耳元の測定は別途必要です。排他モード、ブラインド化、VST3、合成・再合成は将来の拡張項目です。

## 共同開発と構想

MG_DSP は、普段の音楽鑑賞から生まれる問いを、聴感・音響分析・信号処理・音の生成の往復によって探索する共同実験プロジェクトです。

- [共同開発ガイド（AGENTS.md）](AGENTS.md)
- [構想](docs/concept.md)・[開発計画](docs/development-plan.md)
- [プロトコル資料の入口](docs/protocol/README.md)・[実験資料の入口](docs/experiments/README.md)
- [ThinkingTank — 対話・観測・問い](ThinkingTank/README.md)
- [公開fixtureの運用](fixtures/marigold/README.md)

プレイヤー本体は `lab/`、読み取り専用の参照ツールは同梱Work版、独立した実機実験の入口は `hardware_lab/` にあります。ThinkingTankの提案は採択されるまで仕様とみなしません。

## 実機DSP探索（2026-12-07 採択）

リポジトリ直下の `python -m hardware_lab` が実験用CLIの入口です。段階Bでは公式ツールで1321 Hz段の変更・復元とデフォルト適用を行い、USB再接続後の読戻しまで記録しました。段階Cでは、自作コードで組み立てた同じ変更を送信前に表示し、模擬機器と保存済みの公式通信で照合できます。[EXP-001 計画](docs/experiments/EXP-001-hardware-dsp-write.md)・[実機結果](docs/experiments/EXP-001-results.md)・[段階Cの操作と検証](docs/experiments/EXP-001-stage-c.md)

段階Cで選択番号だけの効果を調べるときは `hardware_lab.select_once` を使います。利用者の確認入力で番号0から7への単回選択と前後の11項目の読戻しを行い、係数・両ゲイン・Flashへの設定要求は0件です。[単回選択の手順](docs/experiments/EXP-001-stage-c.md#選択番号07の単回試験)

段階DではホストをOriginal (A)に固定し、実機の8段PEQを中立化する前後で同じ一節を比較します。`hardware_lab.neutral_once prepare` は送信予定をオフラインで表示します。実機の適用は利用者が専用端末で選ぶ単回操作です。[段階Dの操作・レベル変化・試聴条件](docs/experiments/EXP-001-stage-d.md)

EXP-002では、中立状態Nに初期PEQを一段だけ戻し、同じ一節をHost Originalで聴き比べます。個々の条件は直後の11応答と結び付けます。[個別復元の準備状況と操作順](docs/experiments/EXP-002-results.md)・[試聴と分析の手順](docs/experiments/EXP-002-listening.md)
