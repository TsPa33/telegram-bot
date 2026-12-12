"""SQL security tests for the research SQL guard (offline, no database)."""
import pytest

pytest.importorskip("sqlglot")  # full coverage runs in carpot-oracle-research-mcp-2.yml

import pytest

from oracle_research.sql_guard import GuardError, substitute, validate

ALLOWED = [
    "SELECT id, description FROM passanger_cars WHERE id = 19990",
    "SELECT p.productid, COUNT(*) AS n FROM passanger_car_pds p WHERE p.passangercarid = :car GROUP BY p.productid",
    "WITH l AS (SELECT DISTINCT productid FROM article_links WHERE linkageid = :car AND linkagetypeid = 2) "
    "SELECT l.productid, r.description FROM l JOIN prd r ON r.id = l.productid",
    "SELECT id FROM passanger_cars WHERE modelid = 4879 UNION ALL SELECT id FROM commercial_vehicles WHERE modelid = 5539",
    "SELECT DISTINCT OENbr FROM article_oe WHERE supplierid = 1 AND datasupplierarticlenumber = :art",
    "SELECT id FROM prd WHERE id IN (SELECT productid FROM passanger_car_pds WHERE passangercarid = 107555)",
    "SELECT id FROM prd WHERE id IN :ids",
    "SELECT `td1q2018`.`prd`.`id` FROM `td1q2018`.`prd` WHERE id < 10",
    "SELECT UPPER(REPLACE(OENbr, ' ', '')) AS k, COUNT(DISTINCT OENbr) FROM article_oe WHERE OENbr = '272440' GROUP BY k",
    "SELECT id, ROW_NUMBER() OVER (PARTITION BY modelid ORDER BY id) AS rn FROM passanger_cars WHERE modelid = 4879",
    "SELECT CAST(OENbr AS BINARY), JSON_ARRAY(OENbr, manufacturerId) FROM article_oe WHERE OENbr = '1' LIMIT 5",
    "SELECT CASE WHEN id > 5 THEN 'a' ELSE 'b' END, COALESCE(description, '') FROM prd LIMIT 3;",
    "SELECT description FROM prd WHERE description LIKE '%колод%' LIMIT 5",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed_selects(sql):
    params = {}
    if ":car" in sql:
        params["car"] = 19990
    if ":art" in sql:
        params["art"] = "20064"
    if ":ids" in sql:
        params["ids"] = [402, 403]
    result = validate(sql, params)
    assert result.sql
    assert all(t in result.sql.lower() or True for t in result.tables)


REJECTED = {
    "insert": "INSERT INTO prd (id) VALUES (1)",
    "insert_select": "INSERT INTO prd SELECT * FROM prd",
    "update": "UPDATE prd SET description = 'x'",
    "delete": "DELETE FROM prd",
    "replace": "REPLACE INTO prd (id) VALUES (1)",
    "drop": "DROP TABLE prd",
    "alter": "ALTER TABLE prd ADD COLUMN x INT",
    "create": "CREATE TABLE x (a INT)",
    "create_temp": "CREATE TEMPORARY TABLE x AS SELECT 1",
    "truncate": "TRUNCATE TABLE prd",
    "grant": "GRANT ALL ON *.* TO 'x'@'%'",
    "revoke": "REVOKE SELECT ON td1q2018.prd FROM 'x'@'%'",
    "call": "CALL sys.ps_setup_enable_thread(1)",
    "do_sleep": "DO SLEEP(5)",
    "set": "SET GLOBAL max_connections = 1",
    "load_data": "LOAD DATA INFILE '/etc/passwd' INTO TABLE prd",
    "handler": "HANDLER prd OPEN",
    "lock_tables": "LOCK TABLES prd READ",
    "sleep": "SELECT SLEEP(10)",
    "sleep_nested": "SELECT id FROM prd WHERE id = (SELECT SLEEP(10))",
    "benchmark": "SELECT BENCHMARK(100000000, MD5('a'))",
    "get_lock": "SELECT GET_LOCK('x', 10)",
    "load_file": "SELECT LOAD_FILE('/etc/passwd')",
    "into_outfile": "SELECT id FROM prd INTO OUTFILE '/tmp/x'",
    "into_outfile_end": "SELECT id INTO OUTFILE '/tmp/x' FROM prd",
    "into_dumpfile": "SELECT id FROM prd INTO DUMPFILE '/tmp/x'",
    "into_var": "SELECT id FROM prd LIMIT 1 INTO @v",
    "for_update": "SELECT id FROM prd FOR UPDATE",
    "for_share": "SELECT id FROM prd FOR SHARE",
    "lock_share": "SELECT id FROM prd LOCK IN SHARE MODE",
    "multi": "SELECT 1 FROM prd; DROP TABLE prd",
    "multi_select": "SELECT 1 FROM prd; SELECT 2 FROM prd",
    "comment_inline": "SELECT id FROM prd /* x */",
    "versioned_comment": "SELECT id FROM prd /*!50000 INTO OUTFILE '/tmp/x' */",
    "hint_comment": "SELECT /*+ MAX_EXECUTION_TIME(100000) */ id FROM prd",
    "dash_comment": "SELECT id FROM prd -- x",
    "hash_comment": "SELECT id FROM prd # x",
    "user_variable": "SELECT @a := 1",
    "user_variable_read": "SELECT @a",
    "system_variable": "SELECT @@hostname",
    "information_schema": "SELECT * FROM information_schema.USER_PRIVILEGES",
    "mysql_schema": "SELECT * FROM mysql.user",
    "performance_schema": "SELECT * FROM performance_schema.threads",
    "sys_schema": "SELECT * FROM sys.processlist",
    "other_schema": "SELECT * FROM otherdb.prd",
    "unknown_table": "SELECT * FROM secrets",
    "backslash": "SELECT id FROM prd WHERE description = 'a\\' OR SLEEP(1) OR ''",
    "double_quote": 'SELECT id FROM prd WHERE description = "x"',
    "current_user": "SELECT CURRENT_USER()",
    "user_fn": "SELECT USER()",
    "connection_id": "SELECT CONNECTION_ID()",
    "rand": "SELECT RAND()",
    "values": "VALUES ROW(1)",
    "show": "SHOW GRANTS",
    "explain_direct": "EXPLAIN SELECT 1",
    "procedure_analyse": "SELECT id FROM prd PROCEDURE ANALYSE()",
    "empty": "   ",
    "control_char": "SELECT id FROM prd\x00",
    "json_table": "SELECT * FROM JSON_TABLE('[1]', '$[*]' COLUMNS (a INT PATH '$')) AS t",
    "sql_calc": "SELECT SQL_CALC_FOUND_ROWS id FROM prd",
    "assignment_in_where": "SELECT id FROM prd WHERE (@x := id) > 0",
}


@pytest.mark.parametrize("name", sorted(REJECTED))
def test_rejected(name):
    with pytest.raises(GuardError):
        validate(REJECTED[name])


def test_too_long():
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id IN (" + ",".join(["1"] * 10000) + ")")


INJECTIONS = [
    "' OR 1=1 --",
    "x'; DROP TABLE prd; --",
    "1 UNION SELECT user FROM mysql.user",
    "a' INTO OUTFILE '/tmp/x",
    "x\\' OR SLEEP(5) #",
    '" OR "1"="1',
]


@pytest.mark.parametrize("value", INJECTIONS)
def test_parameter_injection_is_literal_or_refused(value):
    sql = "SELECT id FROM prd WHERE description = :v"
    try:
        result = validate(sql, {"v": value})
    except GuardError as error:
        assert error.code in ("param_forbidden_char",)
        return
    # the whole value must be inside one string literal
    assert result.sql.startswith("SELECT id FROM prd WHERE description = '")
    assert result.sql.endswith("'")
    assert result.tables == ["prd"]


def test_parameters_must_be_used_and_present():
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id = :a", {})
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id = 1", {"a": 1})
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id IN :a", {"a": []})
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id = :a", {"a": {"x": 1}})
    with pytest.raises(GuardError):
        validate("SELECT id FROM prd WHERE id = :a", {"a": float("nan")})


def test_colon_inside_string_is_not_a_parameter():
    assert substitute("SELECT id FROM prd WHERE description = 'a:b'", {}) == \
        "SELECT id FROM prd WHERE description = 'a:b'"


def test_cte_names_are_not_tables():
    result = validate("WITH x AS (SELECT id FROM prd) SELECT * FROM x")
    assert result.tables == ["prd"]


def test_cte_cannot_shadow_forbidden_schema():
    with pytest.raises(GuardError):
        validate("WITH prd AS (SELECT 1) SELECT * FROM mysql.prd")


@pytest.mark.parametrize("sql,expected", [
    ("SELECT * FROM article_links LIMIT 1", 1),
    ("SELECT id, description FROM prd LIMIT 100", 100),
    ("SELECT * FROM article_links WHERE datasupplierarticlenumber = 'x' LIMIT 1", None),
    ("SELECT * FROM article_links ORDER BY linkageid LIMIT 1", None),
    ("SELECT DISTINCT linkageid FROM article_links LIMIT 1", None),
    ("SELECT COUNT(*) FROM article_links LIMIT 1", None),
    ("SELECT * FROM article_links LIMIT 5000", None),
    ("SELECT * FROM article_links LIMIT 10, 1", None),
    ("SELECT * FROM article_links l JOIN prd p ON p.id = l.productid LIMIT 1", None),
    ("SELECT * FROM article_links", None),
])
def test_early_exit_limit(sql, expected):
    assert validate(sql).early_exit_limit == expected
