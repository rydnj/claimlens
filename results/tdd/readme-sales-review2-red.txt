README dataset section, review 2 (review D, findings 1 and 15): the renderer shows no sales tables, accepts a manifest with no sales counts, and does not say that the payer, organization and provider views hold the seeded attack rows. The new tests fail before the renderer changes.

$ pytest tests/unit/test_render_readme.py -q --tb=no -rf -p no:cacheprovider

FAILED tests/unit/test_render_readme.py::test_render_shows_the_sales_tables
FAILED tests/unit/test_render_readme.py::test_a_manifest_without_sales_counts_is_refused
FAILED tests/unit/test_render_readme.py::test_the_seeded_attack_rows_are_counted_from_the_manifest

3 failed, 4 passed in 0.03s
