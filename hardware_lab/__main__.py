"""Show the experiment entry points without opening any device."""


def main():
    print("""Marigold Hardware Lab · EXP-001

  python -m hardware_lab.baseline --help    基準採取・独立した読戻し・比較
  python -m hardware_lab.simulation         模擬機器の操作プレビュー
  python -m hardware_lab.operator --help    公式UIでの最初の操作票

公式ツールの観測準備と操作手順
  docs/experiments/EXP-001-observation.md
  docs/experiments/EXP-001-results.md""")


if __name__ == "__main__":
    main()
