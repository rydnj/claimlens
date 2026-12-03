README dataset section, review 2: the renderer states that supervisors and analysts see the same rows but printed only the supervisor counts without comparing them. The new test fails before the check exists.

$ pytest tests/unit/test_render_readme.py -q --tb=no -rf -p no:cacheprovider

FAILED tests/unit/test_render_readme.py::test_one_table_stands_for_both_masked_views_only_if_their_rows_agree

1 failed, 3 passed in 0.02s
