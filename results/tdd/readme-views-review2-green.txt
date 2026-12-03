README dataset section, review 2: the renderer refuses a manifest whose supervisor and analyst views differ in rows; the test passes.

$ pytest tests/unit/test_render_readme.py -q --tb=no -rA -p no:cacheprovider

PASSED tests/unit/test_render_readme.py::test_render_takes_every_number_from_the_manifest
PASSED tests/unit/test_render_readme.py::test_one_table_stands_for_both_masked_views_only_if_their_rows_agree
PASSED tests/unit/test_render_readme.py::test_update_replaces_only_the_generated_block
PASSED tests/unit/test_render_readme.py::test_readme_matches_the_committed_manifest

4 passed in 0.02s
