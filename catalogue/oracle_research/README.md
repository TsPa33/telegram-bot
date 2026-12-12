# CarPot Oracle Research engine (MCP 2.0)

Read-only research engine for TecDoc 1Q2018 (`td1q2018`), runs next to MySQL on the
Oracle VM (loopback) and is exposed to Claude Code only through `catalogue/research_mcp`
(OAuth permission `catalogue:research`).

* Report, architecture, security layers, results: `docs/oracle-research-mcp/ORACLE_RESEARCH_MCP_2_REPORT.md`
* Deploy (owner approval required): `deploy/create_research_db_user.sh`, `deploy/install_research_adapter.sh`,
  rollback `deploy/rollback_research_adapter.sh`
* Studies: `python -m oracle_research.study --config studies/passenger_15.json --out DIR`
* Live acceptance: `python -m oracle_research.live_check --out result.json`
* Tests: `python -m pytest -q catalogue/tests/test_oracle_research_*.py` (from `catalogue/`)
