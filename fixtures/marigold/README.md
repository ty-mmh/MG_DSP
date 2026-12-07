# Marigold fixture の運用

公開リポジトリで使用するfixtureの置き場。現段階の既存テストは [tests/synthetic_diagnostic.py](../../tests/synthetic_diagnostic.py) と [Work版の模擬診断テスト](../../Marigold-DSP-Experiment-Windows-v1.1.0/tests/) を利用する。ここには実機由来の診断JSONや生の係数列を追加していない。

将来、固定fixtureを追加する場合は合成・模擬データを優先し、由来、期待される復号結果、スキーマ版、生成手順を添える。模擬データを実機観測と表示しない。JSONを追加する際は既存.gitignoreを尊重し、公開可否を確認して必要な合成ファイルだけ明示的に許可する。

利用者の実機診断原本・セッション・音源は公開せず、アプリのローカル保存機能を使用する。実機原本によるテストは原本が利用可能な環境に限定する。
