"""CarPot Oracle Research MCP 2.0 — read-only research engine for td1q2018.

The package runs next to the Oracle MySQL server (loopback only). Every SQL
statement it sends is a single read-only SELECT inside a READ ONLY transaction,
bounded by max_execution_time, sql_select_limit, a plan gate and an audit log.
"""

VERSION = "2.0.0"
DATABASE = "td1q2018"
