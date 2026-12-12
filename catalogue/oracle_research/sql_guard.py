"""AST-based guard for agent-supplied SQL.

Layer 3-5 of the read-only defence (see docs/oracle-research-mcp):
  * lexical rules: no comments (incl. /*! versioned and /*+ hint comments),
    no backslashes, no double quotes, no control characters;
  * named parameters ``:name`` are substituted as escaped literals *before*
    parsing, so the validated text is exactly the text that MySQL executes;
  * sqlglot parses with the MySQL dialect; a parse error is a rejection;
  * exactly one statement whose root is SELECT or a set operation (UNION ...);
  * every table must be an allow-listed td1q2018 table or a CTE name;
  * every function must be allow-listed (SLEEP, BENCHMARK, GET_LOCK, LOAD_FILE,
    user variables, @@system variables, INTO, FOR UPDATE / SHARE are rejected).
MySQL privileges and the READ ONLY transaction remain the authoritative layers.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.dialects.mysql import MySQL
from sqlglot.errors import ParseError, TokenError

from . import DATABASE

MAX_SQL_LENGTH = 20000
MAX_PARAMS = 200
MAX_PARAM_TEXT = 256
MAX_LIST_ITEMS = 1000

# All base tables of td1q2018 (verified 2026-12-11 from information_schema).
CATALOGUE_TABLES = frozenset("""
article_acc article_attributes article_cross article_ean article_images article_inf
article_li article_links article_nn article_numbers article_oe article_parts article_prd
article_rn article_un articles axle_attributes axle_pds axle_prd axle_trees axles
commercial_driver_cabs commercial_vehicle_attributes commercial_vehicle_axles
commercial_vehicle_engines commercial_vehicle_pds commercial_vehicle_prd
commercial_vehicle_qsi commercial_vehicle_sub_types commercial_vehicle_trees
commercial_vehicles countries country_groups engine_attributes engine_pds engine_prd
engine_trees engines languages manufacturers manufacturers_of_new_linkages models
motorbike_attributes motorbike_pds motorbike_prd motorbike_qsi motorbike_trees motorbikes
passanger_car_attributes passanger_car_engines passanger_car_pds passanger_car_prd
passanger_car_qsi passanger_car_trees passanger_cars prd supplier_details suppliers
suppliers_with_nv_articles suppliers_with_nv_linkages
""".split())

# sqlglot expression classes that MySQL executes as pure, side-effect free
# scalar / aggregate / window functions.
ALLOWED_FUNCTION_CLASSES = frozenset("""
Count Sum Avg Min Max StddevPop StddevSamp Stddev Variance VariancePop GroupConcat
CountIf AnyValue Abs Round Floor Ceil Sqrt Ln Log Pow Exp Sign
Coalesce Nullif If Case Cast TryCast Concat ConcatWs Lower Upper Trim Length
Left Right Substring Replace RegexpLike RegexpReplace Hex Unhex MD5 SHA SHA2
Greatest Least Year Month Day Quarter Week DayOfWeek DayOfMonth DayOfYear
Pad StrPosition Reverse Repeat Initcap ArraySize Split Ascii Chr
JSONObject JSONExtract JSONExtractScalar
RowNumber Rank DenseRank PercentRank CumeDist Ntile Lag Lead FirstValue LastValue NthValue
CurrentSchema CurrentVersion Div Mod IntDiv SafeDivide
StrToDate DateFormat TimeToStr StrToTime TsOrDsToDate Date Extract
""".split())

ALLOWED_ANONYMOUS = frozenset("""
JSON_ARRAY JSON_OBJECT CHAR_LENGTH CHARACTER_LENGTH OCTET_LENGTH BIT_LENGTH FIELD
FIND_IN_SET INSTR LOCATE POSITION LPAD RPAD SUBSTRING_INDEX STRCMP SPACE ELT
CRC32 FORMAT TRUNCATE CEILING MOD SIGN CONV BIN OCT ORD COLLATION CHARSET
""".split())

DENIED_FUNCTIONS = frozenset("""
SLEEP BENCHMARK GET_LOCK RELEASE_LOCK RELEASE_ALL_LOCKS IS_FREE_LOCK IS_USED_LOCK
LOAD_FILE SYS_EXEC SYS_EVAL USER CURRENT_USER SESSION_USER SYSTEM_USER CONNECTION_ID
LAST_INSERT_ID ROW_COUNT FOUND_ROWS PASSWORD RANDOM_BYTES UUID UUID_SHORT RAND NOW
SYSDATE MASTER_POS_WAIT SOURCE_POS_WAIT WAIT_FOR_EXECUTED_GTID_SET NAME_CONST
GTID_SUBSET GTID_SUBTRACT VALIDATE_PASSWORD_STRENGTH STATEMENT_DIGEST STATEMENT_DIGEST_TEXT
""".split())

FORBIDDEN_NODE_TYPES = tuple(getattr(exp, name) for name in (
    "Insert", "Update", "Delete", "Create", "Drop", "Alter", "Merge", "Command",
    "Into", "Lock", "SessionParameter", "Parameter", "PropertyEQ", "Set", "Use",
    "Transaction", "Commit", "Rollback", "Grant", "Revoke", "LoadData", "Copy",
    "Pragma", "Describe", "Kill", "Analyze", "Values", "TruncateTable", "Show",
    "Cache", "Uncache", "Refresh", "Summarize", "Lateral", "JSONTable", "Hint",
) if hasattr(exp, name))

_LEXICAL = re.compile(r"[\\\"\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class GuardError(ValueError):
    """Raised for any SQL that is not a provably read-only allowed SELECT."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class GuardResult:
    sql: str
    tables: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    statement: str = "select"
    early_exit_limit: int | None = None


def _literal(value, name: str) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        if abs(value) > 2 ** 63:
            raise GuardError("param_out_of_range", f"Parameter {name} out of range")
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GuardError("param_not_finite", f"Parameter {name} must be finite")
        return repr(value)
    if isinstance(value, str):
        if len(value) > MAX_PARAM_TEXT:
            raise GuardError("param_too_long", f"Parameter {name} longer than {MAX_PARAM_TEXT}")
        if _LEXICAL.search(value):
            raise GuardError("param_forbidden_char",
                             f"Parameter {name} contains a backslash, double quote or control character")
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, (list, tuple)):
        if not value or len(value) > MAX_LIST_ITEMS:
            raise GuardError("param_list_size", f"Parameter {name} list must have 1..{MAX_LIST_ITEMS} items")
        if any(isinstance(item, (list, tuple, dict)) for item in value):
            raise GuardError("param_nested", f"Parameter {name} list must contain scalars")
        return "(" + ",".join(_literal(item, name) for item in value) + ")"
    raise GuardError("param_type", f"Parameter {name} has unsupported type {type(value).__name__}")


def substitute(sql: str, params: dict | None) -> str:
    """Replace ``:name`` tokens with escaped literals using token offsets."""
    params = params or {}
    if len(params) > MAX_PARAMS:
        raise GuardError("too_many_params", f"At most {MAX_PARAMS} parameters")
    for key in params:
        if not isinstance(key, str) or not _NAME.match(key):
            raise GuardError("param_name", "Parameter names must match [A-Za-z_][A-Za-z0-9_]*")
    try:
        tokens = MySQL().tokenizer().tokenize(sql)
    except (TokenError, ParseError) as error:
        raise GuardError("tokenize_failed", f"SQL could not be tokenized: {error}") from None
    out, cursor, used = [], 0, set()
    previous_end = -1
    for index, token in enumerate(tokens):
        gap = sql[previous_end + 1:token.start]
        if gap.strip():
            raise GuardError("comment_or_unknown_text", "Comments and unparsed text are not allowed")
        if token.comments:
            raise GuardError("comment", "SQL comments are not allowed")
        previous_end = token.end
    tail = sql[previous_end + 1:]
    if tail.strip() and tail.strip() != ";":
        raise GuardError("comment_or_unknown_text", "Comments and unparsed text are not allowed")
    for index, token in enumerate(tokens):
        if token.token_type.name != "COLON":
            continue
        if index + 1 >= len(tokens):
            continue
        nxt = tokens[index + 1]
        if nxt.start != token.end + 1 or nxt.token_type.name not in ("VAR", "IDENTIFIER") or not _NAME.match(nxt.text):
            continue
        if index > 0 and tokens[index - 1].end == token.start - 1 and tokens[index - 1].token_type.name == "COLON":
            raise GuardError("assignment", "':=' assignments are not allowed")
        name = nxt.text
        if name not in params:
            raise GuardError("param_missing", f"Missing parameter :{name}")
        out.append(sql[cursor:token.start])
        out.append(_literal(params[name], name))
        cursor = nxt.end + 1
        used.add(name)
    out.append(sql[cursor:])
    unused = set(params) - used
    if unused:
        raise GuardError("param_unused", "Unused parameters: " + ", ".join(sorted(unused)))
    return "".join(out)


def _cte_names(tree: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}


def validate(sql: str, params: dict | None = None, *, allowed_tables=CATALOGUE_TABLES) -> GuardResult:
    if not isinstance(sql, str) or not sql.strip():
        raise GuardError("empty", "SQL is empty")
    if len(sql) > MAX_SQL_LENGTH:
        raise GuardError("too_long", f"SQL longer than {MAX_SQL_LENGTH} characters")
    if _LEXICAL.search(sql):
        raise GuardError("forbidden_char",
                         "Backslashes, double quotes and control characters are not allowed; "
                         "use single-quoted literals, backticks or :parameters")
    if "/*" in sql or "*/" in sql or "#" in sql or "--" in sql:
        raise GuardError("comment", "SQL comments (/* */, /*! */, /*+ */, #, --) are not allowed")
    final = substitute(sql, params).strip()
    if final.endswith(";"):
        final = final[:-1].rstrip()
    if ";" in final and _has_statement_separator(final):
        raise GuardError("multiple_statements", "Exactly one statement is allowed")
    try:
        statements = [s for s in sqlglot.parse(final, read="mysql") if s is not None]
    except (ParseError, TokenError) as error:
        raise GuardError("parse_failed", f"SQL rejected by parser: {str(error).splitlines()[0][:200]}") from None
    if len(statements) != 1:
        raise GuardError("multiple_statements", "Exactly one statement is allowed")
    tree = statements[0]
    root_ok = isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)) or (
        isinstance(tree, exp.Subquery) and isinstance(tree.this, (exp.Select, exp.Union)))
    if not root_ok:
        raise GuardError("not_select", "Only SELECT, WITH ... SELECT and UNION are allowed")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODE_TYPES):
            raise GuardError("forbidden_construct", f"Forbidden construct: {type(node).__name__}")
    ctes = _cte_names(tree)
    tables = []
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        db = (table.db or "").lower()
        if table.catalog:
            raise GuardError("forbidden_schema", "Catalog-qualified tables are not allowed")
        if not name:
            raise GuardError("forbidden_table", "Table functions are not allowed")
        if db and db != DATABASE:
            raise GuardError("forbidden_schema", f"Schema {db} is not allowed (only {DATABASE})")
        if not db and name in ctes:
            continue
        if name not in allowed_tables:
            raise GuardError("forbidden_table", f"Table {name} is not in the research allowlist")
        tables.append(name)
    functions = []
    operators = tuple(getattr(exp, n) for n in ("Connector", "Binary", "Unary", "Predicate") if hasattr(exp, n))
    for func in tree.find_all(exp.Func):
        if isinstance(func, operators) and not isinstance(func, exp.Anonymous):
            continue  # AND/OR/XOR/NOT, comparisons and arithmetic are operators, not callable functions
        if isinstance(func, exp.Anonymous):
            fname = func.name.upper()
            if fname in DENIED_FUNCTIONS or fname not in ALLOWED_ANONYMOUS:
                raise GuardError("forbidden_function", f"Function {fname} is not allowed")
            functions.append(fname)
            continue
        cls = type(func).__name__
        if cls not in ALLOWED_FUNCTION_CLASSES:
            sql_name = func.sql_name() if hasattr(func, "sql_name") else cls
            raise GuardError("forbidden_function", f"Function {sql_name} ({cls}) is not allowed")
        functions.append(cls)
    upper = final.upper()
    for word in ("SQL_CALC_FOUND_ROWS", "HIGH_PRIORITY", "SQL_BUFFER_RESULT", "PROCEDURE", "OUTFILE",
                 "DUMPFILE", "FOR UPDATE", "FOR SHARE", "LOCK IN SHARE MODE"):
        if re.search(r"\b" + word.replace(" ", r"\s+") + r"\b", _strip_strings(upper)):
            raise GuardError("forbidden_keyword", f"Keyword {word} is not allowed")
    return GuardResult(sql=final, tables=sorted(set(tables)), functions=sorted(set(functions)),
                       statement=type(tree).__name__.lower(), early_exit_limit=_early_exit_limit(tree))


def _early_exit_limit(tree) -> int | None:
    """LIMIT n of a plain single-table read that MySQL stops after n rows.

    Only: one table, no WHERE/JOIN/GROUP/HAVING/ORDER/DISTINCT, no aggregates,
    windows, subqueries or CTEs, literal LIMIT <= 1000 and no OFFSET.
    """
    if not isinstance(tree, exp.Select):
        return None
    if any(tree.args.get(k) for k in ("where", "joins", "group", "having", "order", "distinct", "with",
                                      "offset", "qualify", "windows")):
        return None
    if len(list(tree.find_all(exp.Table))) != 1 or tree.find(exp.Subquery) or tree.find(exp.AggFunc)             or tree.find(exp.Window):
        return None
    limit = tree.args.get("limit")
    if limit is None or limit.args.get("offset"):
        return None
    value = limit.expression if limit.expression is not None else limit.this
    if not isinstance(value, exp.Literal) or not value.is_int:
        return None
    n = int(value.this)
    return n if 0 < n <= 1000 else None


def _strip_strings(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def _has_statement_separator(sql: str) -> bool:
    return ";" in _strip_strings(sql)


def quote_identifier(name: str) -> str:
    if not _NAME.match(name or ""):
        raise GuardError("identifier", f"Invalid identifier {name!r}")
    return "`" + name + "`"
