The README's benchmark and red-team section is rendered from results/benchmark/summary.json and results/redteam/direct.json (red: before render_evals exists)

$ pytest tests/unit/test_render_readme.py -m unit -q -p no:cacheprovider -rA

ERROR tests/unit/test_render_readme.py

1 error in 0.17s
