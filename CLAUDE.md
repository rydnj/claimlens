# ClaimLens: rules for Claude Code
- Spec: docs/SPEC.md. Follow it; ask before changing scope.
- Never invent a metric. Every number in the README or docs comes from a file in results/.
- Synthetic data only. Never read, copy or connect to any employer system or data.
- All SQL runs through the policy validator. No database connection outside mcp_server/db.py.
- Tests first for every policy control; a control is done only when its test failed, then passed.
- Python 3.12 with uv, ruff, mypy strict, pytest. TypeScript strict in web/.
- After each phase, add every decision to docs/DECISIONS.md: the choice, the alternatives, why.