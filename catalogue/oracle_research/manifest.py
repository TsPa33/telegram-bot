"""MCP tool manifest for the research tools (single source for adapter + MCP).

Pure data: no imports of database code, so the MCP server can ship it alone.
Each entry: description, JSON input schema, heavy flag (sequential execution).
All research tools require the OAuth permission ``catalogue:research``.
"""
from __future__ import annotations

RESEARCH_PERMISSION = "catalogue:research"

ID = {"type": "integer", "minimum": 1, "maximum": 2147483647}
KIND = {"type": "string", "enum": ["passenger", "commercial", "engine", "axle", "motorbike"]}
VEHICLE_KIND = {"type": "string", "enum": ["passenger", "commercial"]}
TABLE = {"type": "string", "minLength": 2, "maxLength": 64, "pattern": "^[A-Za-z0-9_]+$"}
COLUMN = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}
SCALAR = {"type": ["string", "integer", "number", "boolean", "null"]}
PARAMS = {"type": "object", "maxProperties": 200,
          "additionalProperties": {"type": ["string", "integer", "number", "boolean", "null", "array"],
                                   "items": {"type": ["string", "integer", "number", "boolean", "null"]},
                                   "maxItems": 1000}}
SQL = {"type": "string", "minLength": 1, "maxLength": 20000}
MODE = {"type": "string", "enum": ["normal", "deep"]}
OBJ = {"type": "object", "properties": {"kind": KIND, "id": ID}, "required": ["kind", "id"],
       "additionalProperties": False}

NOTE = (" Read-only TecDoc 1Q2018 (td1q2018). OEM links are TecAlliance cross-references, "
        "not factory EPC and not VIN fitment.")


def _t(description, properties=None, required=(), heavy=False):
    return dict(description=description + NOTE, heavy=heavy,
                inputSchema=dict(type="object", properties=properties or {}, required=list(required),
                                 additionalProperties=False))


TOOLS = {
    # Database Explorer
    "database_overview": _t("Overview of the catalogue database: tables by domain, size estimates, linkage types, "
                            "tables unused by CarPot."),
    "list_tables": _t("List allowed tables with row ESTIMATES, data/index size and domain.",
                      {"domain": {"type": "string", "maxLength": 40}, "name_like": {"type": "string", "maxLength": 40}}),
    "describe_table": _t("Columns, types, indexes and known source relations of one table.", {"table": TABLE}, ["table"]),
    "list_indexes": _t("Primary and secondary indexes of a table with cardinality estimates.", {"table": TABLE}, ["table"]),
    "table_statistics": _t("Size and row estimate of a table; optional exact COUNT(*) (small tables, or an indexed "
                           "equality filter) under the plan gate.",
                           {"table": TABLE, "exact": {"type": "boolean"}, "where_column": COLUMN, "where_value": SCALAR,
                            "mode": MODE}, ["table"]),
    "sample_table": _t("Up to 100 real rows (storage order, not random), optional equality filter.",
                       {"table": TABLE, "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                        "columns": {"type": "array", "items": COLUMN, "maxItems": 40},
                        "where_column": COLUMN, "where_value": SCALAR}, ["table"]),
    "find_columns": _t("Find columns by name fragment and/or purpose (oem, vehicle, engine, axle, manufacturer, "
                       "supplier, article, part_type, category, name, year, image, ean, attribute).",
                       {"query": {"type": "string", "maxLength": 64}, "purpose": {"type": "string", "maxLength": 20}}),
    # SQL Research Engine
    "execute_readonly_sql": _t("Run one guarded SELECT (JOIN, GROUP BY, DISTINCT, UNION, CTE, subqueries, :named "
                               "parameters). AST allowlist, EXPLAIN gate, READ ONLY transaction, 5 s (normal) or 30 s "
                               "(deep, sequential), max 1000 rows per page, offset pagination.",
                               {"sql": SQL, "params": PARAMS, "mode": MODE,
                                "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
                                "page_size": {"type": "integer", "minimum": 1, "maximum": 1000}}, ["sql"]),
    "explain_sql": _t("EXPLAIN FORMAT=JSON with plan-gate verdict; analyze=true runs EXPLAIN ANALYZE if the gate passes.",
                      {"sql": SQL, "params": PARAMS, "mode": MODE, "analyze": {"type": "boolean"}}, ["sql"]),
    "benchmark_sql": _t("Repeat one guarded SELECT 1-10 times; min/max/mean/median/stdev/CV, result stability.",
                        {"sql": SQL, "params": PARAMS, "mode": MODE,
                         "repeats": {"type": "integer", "minimum": 1, "maximum": 10}}, ["sql"], heavy=True),
    "compare_queries": _t("Run 2-4 guarded SELECTs interleaved; timing statistics and whether results are identical.",
                          {"queries": {"type": "array", "minItems": 2, "maxItems": 4,
                                       "items": {"type": "object", "properties": {
                                           "label": {"type": "string", "maxLength": 40}, "sql": SQL, "params": PARAMS},
                                           "required": ["sql"], "additionalProperties": False}},
                           "mode": MODE, "repeats": {"type": "integer", "minimum": 1, "maximum": 10}},
                          ["queries"], heavy=True),
    # Relation Analyzer
    "find_relations": _t("Source-defined relations (documented keys with indexes) and potential relations "
                         "(column-name only) for a table or the whole schema.", {"table": TABLE}),
    "trace_product": _t("Trace a part type (prd id): names in all prd tables, linkage volume, and for one object its "
                        "PDS nodes, linked article count and OEMs.",
                        {"product_id": ID, "kind": KIND, "object_id": ID}, ["product_id"]),
    "trace_oem": _t("Trace an OEM number: raw spellings, OE manufacturers, linked part types (via article_prd); "
                    "article numbers are used internally only.",
                    {"oem_number": {"type": "string", "minLength": 1, "maxLength": 64}, "manufacturer_id": ID,
                     "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, ["oem_number"]),
    "trace_vehicle": _t("Vehicle/engine/axle identity, attributes, PDS volume, article links by linkage type (other "
                        "ID spaces flagged), category tree, components (engines, axles, cabs, sub-types).",
                        {"kind": KIND, "id": ID}, ["kind", "id"]),
    "compare_data_sources": _t("Compare PDS part types vs article-link part types vs category tree for one object.",
                               {"kind": KIND, "id": ID}, ["kind", "id"]),
    "analyze_linkage_types": _t("All article_links linkage types with target ID spaces, row estimates and samples; "
                                "article_li types and usability."),
    # Data Quality
    "analyze_duplicates": _t("Duplicate part-type names and OEM format duplicates (original + normalized kept) for "
                             "one object.", {"kind": KIND, "id": ID}, ["kind", "id"]),
    "analyze_null_values": _t("NULL/empty counts per column (whole small table, indexed filter, or labelled sample).",
                              {"table": TABLE, "columns": {"type": "array", "items": COLUMN, "maxItems": 30},
                               "where_column": COLUMN, "where_value": SCALAR}, ["table"]),
    "analyze_oem_conflicts": _t("One OEM linked to several part types, parts without OEM, OEM without part name.",
                                {"kind": KIND, "id": ID}, ["kind", "id"]),
    "catalogue_coverage": _t("Per-category OEM coverage of one object's catalogue.", {"kind": KIND, "id": ID},
                             ["kind", "id"]),
    "compare_vehicles": _t("Compare 2-6 objects: part-type and OEM overlap (Jaccard).",
                           {"items": {"type": "array", "items": OBJ, "minItems": 2, "maxItems": 6}}, ["items"],
                           heavy=True),
    "analyze_orphan_records": _t("Part types without names, product-0 links, linked articles missing in articles.",
                                 {"kind": KIND, "id": ID}, ["kind", "id"]),
    "manufacturer_coverage": _t("Models/modifications of a manufacturer and a reproducible sample of catalogue fill.",
                                {"manufacturer_id": ID, "kind": VEHICLE_KIND,
                                 "sample_size": {"type": "integer", "minimum": 1, "maximum": 25},
                                 "seed": {"type": "string", "maxLength": 40}}, ["manufacturer_id"], heavy=True),
    # Performance Lab
    "database_health": _t("MySQL version, key variables, global status counters and derived buffer-pool ratios."),
    "server_metrics": _t("Host load, memory and disk of the research host; unavailable metrics are labelled."),
    "index_efficiency": _t("Index usage counters from performance_schema (since server start).",
                           {"table": TABLE, "limit": {"type": "integer", "minimum": 1, "maximum": 200}}),
    "slow_query_analysis": _t("Top statement digests for td1q2018 by total time (normalised text).",
                              {"limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
    "benchmark_catalogue": _t("Repeated interleaved catalogue builds with per-stage timing statistics.",
                              {"items": {"type": "array", "items": OBJ, "minItems": 1, "maxItems": 5},
                               "repeats": {"type": "integer", "minimum": 1, "maximum": 10},
                               "algorithm": {"type": "string", "enum": ["evidence_v2", "benchmark_v1", "batched_legacy"]}},
                              ["items"], heavy=True),
    # Catalogue Builder
    "vehicle_parts_catalogue": _t("Vehicle catalogue page: Category -> Part -> Product ID -> OEM (original + "
                                  "normalized, confidence, source). Parts without OEM are kept.",
                                  {"kind": VEHICLE_KIND, "id": ID,
                                   "algorithm": {"type": "string", "enum": ["evidence_v2", "benchmark_v1", "batched_legacy"]},
                                   "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
                                   "limit": {"type": "integer", "minimum": 0, "maximum": 300}}, ["kind", "id"]),
    "engine_parts_catalogue": _t("Engine catalogue page (engine_pds + linkage type 14).",
                                 {"id": ID, "oem_manufacturer_id": ID,
                                  "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
                                  "limit": {"type": "integer", "minimum": 0, "maximum": 300}}, ["id"]),
    "axle_parts_catalogue": _t("Axle catalogue page (axle_pds + linkage type 19).",
                               {"id": ID, "oem_manufacturer_id": ID,
                                "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
                                "limit": {"type": "integer", "minimum": 0, "maximum": 300}}, ["id"]),
    "full_vehicle_catalogue": _t("Vehicle catalogue plus its source-linked engines and axles (summary + first page "
                                 "of each); use export_catalogue for the complete data.",
                                 {"kind": VEHICLE_KIND, "id": ID,
                                  "limit": {"type": "integer", "minimum": 0, "maximum": 200}}, ["kind", "id"], heavy=True),
    "normalize_oem": _t("Normalise OEM numbers (original kept), group format duplicates and leading-zero candidates.",
                        {"values": {"type": "array", "minItems": 1, "maxItems": 1000,
                                    "items": {"type": "string", "maxLength": 64}}}, ["values"]),
    "export_catalogue": _t("Build a complete catalogue and store it as JSON + CSV in the controlled export store "
                           "(24 h); read it with read_export.",
                           {"kind": KIND, "id": ID, "include_components": {"type": "boolean"}}, ["kind", "id"],
                           heavy=True),
    "read_export": _t("Read a stored export in chunks of up to 200000 characters.",
                      {"export_id": {"type": "string", "pattern": "^[a-f0-9]{24}$"},
                       "part": {"type": "string", "enum": ["json", "csv"]},
                       "offset": {"type": "integer", "minimum": 0, "maximum": 100000000},
                       "length": {"type": "integer", "minimum": 1, "maximum": 200000}}, ["export_id"]),
    "batch_vehicle_audit": _t("Catalogue counts for up to 20 objects, sequentially, with timings.",
                              {"items": {"type": "array", "items": OBJ, "minItems": 1, "maxItems": 20}}, ["items"],
                              heavy=True),
    "select_sample": _t("Reproducible stratified sample of modifications (manufacturers x construction-year periods; "
                        "hash or lowest_id order; exclusions with reasons).",
                        {"kind": VEHICLE_KIND,
                         "manufacturers": {"type": "array", "minItems": 1, "maxItems": 20,
                                           "items": {"type": "string", "maxLength": 40}},
                         "periods": {"type": "array", "minItems": 1, "maxItems": 10,
                                     "items": {"type": "array", "minItems": 2, "maxItems": 2,
                                               "items": {"type": "integer", "minimum": 1900, "maximum": 2030}}},
                         "per_cell": {"type": "integer", "minimum": 1, "maximum": 20},
                         "method": {"type": "string", "enum": ["hash", "lowest_id"]},
                         "seed": {"type": "string", "maxLength": 40}}, ["manufacturers"], heavy=True),
    "research_limits": _t("Current limits, caller usage and the read-only proof (session read-only flag, grants)."),
}


def mcp_tools():
    return [dict(name=name, description=spec["description"], inputSchema=spec["inputSchema"],
                 annotations=dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
            for name, spec in TOOLS.items()]


# --------------------------------------------------------------- validation
class ArgumentError(ValueError):
    pass


def _check(value, schema, path):
    types = schema.get("type")
    if types is not None:
        allowed = types if isinstance(types, list) else [types]
        ok = False
        for t in allowed:
            if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                ok = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                ok = True
            elif t == "string" and isinstance(value, str):
                ok = True
            elif t == "boolean" and isinstance(value, bool):
                ok = True
            elif t == "null" and value is None:
                ok = True
            elif t == "array" and isinstance(value, list):
                ok = True
            elif t == "object" and isinstance(value, dict):
                ok = True
        if not ok:
            raise ArgumentError(f"{path}: expected {types}")
    if "enum" in schema and value not in schema["enum"]:
        raise ArgumentError(f"{path}: must be one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10 ** 9):
            raise ArgumentError(f"{path}: length out of range")
        if "pattern" in schema:
            import re
            if not re.fullmatch(schema["pattern"].strip("^$"), value):
                raise ArgumentError(f"{path}: invalid format")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < schema.get("minimum", -10 ** 18) or value > schema.get("maximum", 10 ** 18):
            raise ArgumentError(f"{path}: out of range")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10 ** 6):
            raise ArgumentError(f"{path}: wrong number of items")
        if "items" in schema:
            for i, item in enumerate(value):
                _check(item, schema["items"], f"{path}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise ArgumentError(f"{path}.{key}: required")
        if len(value) > schema.get("maxProperties", 10 ** 6):
            raise ArgumentError(f"{path}: too many properties")
        for key, item in value.items():
            if key in props:
                _check(item, props[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                raise ArgumentError(f"{path}.{key}: unexpected argument")
            elif isinstance(schema.get("additionalProperties"), dict):
                _check(item, schema["additionalProperties"], f"{path}.{key}")


def validate_arguments(name: str, arguments) -> dict:
    if name not in TOOLS:
        raise ArgumentError("Unknown tool")
    if not isinstance(arguments, dict):
        raise ArgumentError("arguments must be an object")
    _check(arguments, TOOLS[name]["inputSchema"], "arguments")
    return arguments
