README judge section: assignment, intervals, held-out pass rates (red)

$ pytest tests/unit/test_render_readme.py tests/unit/test_evals_report.py -q -k judge

FAILED tests/unit/test_render_readme.py::test_a_judge_shows_a_pass_rate_only_where_its_kappa_passed
FAILED tests/unit/test_render_readme.py::test_the_judge_section_says_who_judges_whom_and_what_goes_unjudged
FAILED tests/unit/test_render_readme.py::test_a_judged_held_out_run_shows_its_pass_rate_beside_the_dev_one
FAILED tests/unit/test_evals_report.py::test_the_grid_records_who_judges_whom

4 failed, 2 passed, 46 deselected in 2.62s
