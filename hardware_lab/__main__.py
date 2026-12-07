"""Show the experiment entry points without opening any device."""


def main():
    print("""Marigold Hardware Lab · EXP-001

  python -m hardware_lab.baseline --help    基準採取・独立した読戻し・比較
  python -m hardware_lab.simulation         模擬機器の操作プレビュー
  python -m hardware_lab.operator --help    公式UIでの最初の操作票
  python -m hardware_lab.checkpoint --help  選択番号・8段・両ゲインの11応答を検証・比較
  python -m hardware_lab.stage_c --help     段階Cの送信プレビュー・模擬試験・公式B2との照合
  python -m hardware_lab.select_once --help 段階Cの選択番号0→7・単回操作と直後の読戻し
  python -m hardware_lab.neutral_once --help 段階Dの8段PEQ中立化・プレビューと直後の読戻し
  python -m hardware_lab.first_band_once --help 段階Dの第1段60 Hzだけを設定し、全段適用後に照合

実験資料
  docs/experiments/EXP-001-observation.md
  docs/experiments/EXP-001-stage-c.md
  docs/experiments/EXP-001-stage-d.md
  docs/experiments/EXP-001-results.md""")


if __name__ == "__main__":
    main()
