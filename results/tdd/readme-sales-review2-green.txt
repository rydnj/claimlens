README dataset section, review 2: the renderer shows the sales tables, refuses a manifest without their counts, and counts the seeded attack rows as view rows minus raw rows; the README was re-rendered from the regenerated manifest, and every test passes.

$ pytest tests/unit/test_render_readme.py -q --tb=no -rf -p no:cacheprovider


7 passed in 0.04s
