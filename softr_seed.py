#!/usr/bin/env python3
"""Generate a Softr database schema and seed it with fake data.

Schema and data spec are generated dynamically via an LLM from a single
natural-language description. Faker is used for record data.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import uuid
import logging
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timedelta, date, timezone
from itertools import product as itertools_product
from typing import Any, Callable, TypedDict
from collections.abc import Iterable

# ---------------------------------------------------------------------------
# Dependency imports with helpful error messages
# ---------------------------------------------------------------------------

def _require_import(module_name: str, package_name: str) -> Any:
    """Import a module or exit with a helpful error message."""
    try:
        return __import__(module_name)
    except ImportError:
        sys.exit(f"Missing dependency '{package_name}'. Install with: pip install -r requirements.txt")


requests = _require_import("requests", "requests")
faker_module = _require_import("faker", "faker")
Faker = faker_module.Faker
dotenv_module = _require_import("dotenv", "python-dotenv")
load_dotenv = dotenv_module.load_dotenv


# ---------------------------------------------------------------------------
# TypedDict definitions for structured data
# ---------------------------------------------------------------------------

class UsageDict(TypedDict):
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int


class CostDict(TypedDict):
    total: float
    input: float
    output: float
    cache_write: float
    cache_read: float


class CostRatesDict(TypedDict):
    input: float | None
    output: float | None
    cache_write: float | None
    cache_read: float | None


BASE_URL_DEFAULT = "https://tables-api.softr.io/api/v1"

# ---------------------------------------------------------------------------
# Softr field type constants
# ---------------------------------------------------------------------------

# Basic field types
SOFTR_SINGLE_LINE_TEXT = "SINGLE_LINE_TEXT"
SOFTR_LONG_TEXT = "LONG_TEXT"
SOFTR_NUMBER = "NUMBER"
SOFTR_CHECKBOX = "CHECKBOX"
SOFTR_DATETIME = "DATETIME"
SOFTR_DATE_RANGE = "DATE_RANGE"
SOFTR_TIME = "TIME"
SOFTR_LINKED_RECORD = "LINKED_RECORD"

# Contact/identity types
SOFTR_EMAIL = "EMAIL"
SOFTR_PHONE = "PHONE"
SOFTR_URL = "URL"
SOFTR_ADDRESS = "ADDRESS"

# Selection types
SOFTR_SELECT = "SELECT"

# Numeric types
SOFTR_CURRENCY = "CURRENCY"
SOFTR_PERCENT = "PERCENT"
SOFTR_RATING = "RATING"
SOFTR_DURATION = "DURATION"
SOFTR_PROGRESS = "PROGRESS"

# Media types
SOFTR_ATTACHMENT = "ATTACHMENT"

# Computed/system types
SOFTR_LOOKUP = "LOOKUP"
SOFTR_ROLLUP = "ROLLUP"
SOFTR_FORMULA = "FORMULA"
SOFTR_COUNT = "COUNT"
SOFTR_CREATED_AT = "CREATED_AT"
SOFTR_UPDATED_AT = "UPDATED_AT"
SOFTR_CREATED_BY = "CREATED_BY"
SOFTR_UPDATED_BY = "UPDATED_BY"
SOFTR_AUTONUMBER = "AUTONUMBER"
SOFTR_RECORD_ID = "RECORD_ID"
SOFTR_USER = "USER"
SOFTR_BUTTON = "BUTTON"

# All valid Softr field types
SOFTR_FIELD_TYPES = {
    SOFTR_SINGLE_LINE_TEXT, SOFTR_LONG_TEXT, SOFTR_NUMBER, SOFTR_CHECKBOX,
    SOFTR_DATETIME, SOFTR_DATE_RANGE, SOFTR_TIME, SOFTR_LINKED_RECORD,
    SOFTR_EMAIL, SOFTR_PHONE, SOFTR_URL, SOFTR_ADDRESS,
    SOFTR_SELECT, SOFTR_CURRENCY, SOFTR_PERCENT, SOFTR_RATING,
    SOFTR_DURATION, SOFTR_PROGRESS, SOFTR_ATTACHMENT,
    SOFTR_LOOKUP, SOFTR_ROLLUP, SOFTR_FORMULA, SOFTR_COUNT,
    SOFTR_CREATED_AT, SOFTR_UPDATED_AT, SOFTR_CREATED_BY, SOFTR_UPDATED_BY,
    SOFTR_AUTONUMBER, SOFTR_RECORD_ID, SOFTR_USER, SOFTR_BUTTON,
}

# Schema types used in LLM output -> Softr field type mapping
ALLOWED_SCHEMA_TYPES = {
    # Original types
    "uuid", "text", "int", "bool", "date", "timestamp", "linked_record",
    # Extended types
    "long_text", "email", "phone", "url", "address",
    "select", "currency", "percent", "rating", "duration", "progress",
    "attachment", "time", "date_range",
    # System/computed types (read-only, but can be in schema)
    "lookup", "rollup", "formula", "count",
    "created_at", "updated_at", "created_by", "updated_by",
    "autonumber", "record_id", "user", "button",
}

SOFTR_TYPE_MAP = {
    # Original mappings
    "uuid": SOFTR_SINGLE_LINE_TEXT,
    "text": SOFTR_SINGLE_LINE_TEXT,
    "int": SOFTR_NUMBER,
    "bool": SOFTR_CHECKBOX,
    "date": SOFTR_DATETIME,
    "timestamp": SOFTR_DATETIME,
    "linked_record": SOFTR_LINKED_RECORD,
    # Extended mappings
    "long_text": SOFTR_LONG_TEXT,
    "email": SOFTR_EMAIL,
    "phone": SOFTR_PHONE,
    "url": SOFTR_URL,
    "address": SOFTR_ADDRESS,
    "select": SOFTR_SELECT,
    "currency": SOFTR_CURRENCY,
    "percent": SOFTR_PERCENT,
    "rating": SOFTR_RATING,
    "duration": SOFTR_DURATION,
    "progress": SOFTR_PROGRESS,
    "attachment": SOFTR_ATTACHMENT,
    "time": SOFTR_TIME,
    "date_range": SOFTR_DATE_RANGE,
    # System/computed types
    "lookup": SOFTR_LOOKUP,
    "rollup": SOFTR_ROLLUP,
    "formula": SOFTR_FORMULA,
    "count": SOFTR_COUNT,
    "created_at": SOFTR_CREATED_AT,
    "updated_at": SOFTR_UPDATED_AT,
    "created_by": SOFTR_CREATED_BY,
    "updated_by": SOFTR_UPDATED_BY,
    "autonumber": SOFTR_AUTONUMBER,
    "record_id": SOFTR_RECORD_ID,
    "user": SOFTR_USER,
    "button": SOFTR_BUTTON,
}

# ---------------------------------------------------------------------------
# Faker alias configuration (single source of truth)
# ---------------------------------------------------------------------------

# Maps alias -> (description, generator_function)
# Generator functions take (faker, rng) and return a value
FAKER_ALIAS_CONFIG: dict[str, tuple[str, Callable[[Any, random.Random], Any]]] = {
    "f.p.f": ("person.first_name", lambda f, r: f.first_name()),
    "f.p.l": ("person.last_name", lambda f, r: f.last_name()),
    "f.p.n": ("person.name", lambda f, r: f.name()),
    "f.p.j": ("person.job_title", lambda f, r: f.job()),
    "f.c.n": ("company.name", lambda f, r: f.company()),
    "f.c.i": ("company.company_suffix", lambda f, r: f.company_suffix()),
    # "f.c.cp": ("company.catch_phrase", lambda f, r: f.catch_phrase()),
    "f.i.e": ("internet.email", lambda f, r: f.email()),
    "f.i.u": ("internet.username", lambda f, r: f.user_name()),
    "f.i.d": ("internet.domain", lambda f, r: f.domain_name()),
    "f.i.url": ("internet.url", lambda f, r: f.url()),
    "f.l.c": ("location.city", lambda f, r: f.city()),
    "f.l.co": ("location.country", lambda f, r: f.country()),
    "f.l.a": ("location.address", lambda f, r: f.address().replace("\n", ", ")),
    "f.d.d": ("date (YYYY-MM-DD)", lambda f, r: f.date()),
    "f.d.p": ("date in past (YYYY-MM-DD)", lambda f, r: f.date_between(start_date="-2y", end_date="today").isoformat()),
    "f.d.f": ("date in future (YYYY-MM-DD)", lambda f, r: f.date_between(start_date="today", end_date="+2y").isoformat()),
    "f.d.t": ("datetime/timestamp (ISO)", lambda f, r: format_datetime(f.date_time())),
    "f.n.u": ("uuid (string)", lambda f, r: str(uuid.uuid4())),
}

# Derived sets/lists for validation and documentation
ALLOWED_FAKER_ALIASES = set(FAKER_ALIAS_CONFIG.keys())

# Additional doc entry for the parameterized integer range
FAKER_ALIAS_DOCS = [(alias, desc) for alias, (desc, _) in FAKER_ALIAS_CONFIG.items()]
FAKER_ALIAS_DOCS.append(("f.n.i(min,max)", "integer range (inclusive)"))


def build_faker_mapping_docs() -> str:
    return "\n".join([f"{alias} = {desc}" for alias, desc in FAKER_ALIAS_DOCS])


def load_system_prompt() -> str:
    path = os.getenv("SYSTEM_PROMPT_FILE")
    if path:
        prompt_path = Path(path).expanduser()
    else:
        prompt_path = Path(__file__).with_name("system_prompt.md")

    if not prompt_path.exists():
        raise SystemExit(f"System prompt file not found: {prompt_path}")
    content = prompt_path.read_text(encoding="utf-8").strip()
    return content.replace("{{FAKER_MAPPINGS}}", build_faker_mapping_docs())


@dataclass
class ColumnSpec:
    name: str
    col_type: str
    required: bool
    desc: str | None = None
    fk: tuple[str, str] | None = None


@dataclass
class TableSpec:
    name: str
    rows: int
    schema: list[ColumnSpec]
    faker_columns: dict[str, str]
    manual_generators: dict[str, str]
    manual_columns: dict[str, list[Any]]


class SchemaValidationError(Exception):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed Softr database with fake data")
    parser.add_argument(
        "--description",
        type=str,
        default=None,
        help="Short natural language description of the database purpose",
    )
    parser.add_argument(
        "--description-file",
        type=str,
        default=None,
        help="Path to a text file with the database purpose description",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print payloads without calling the API")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--base-url", type=str, default=os.getenv("SOFTR_BASE_URL", BASE_URL_DEFAULT))

    parser.add_argument(
        "--anthropic-base-url",
        type=str,
        default=os.getenv("ANTHROPIC_API_BASE", "https://api.anthropic.com"),
    )
    parser.add_argument("--anthropic-api-key", type=str, default=os.getenv("ANTHROPIC_API_KEY"))
    parser.add_argument("--anthropic-model", type=str, default=os.getenv("ANTHROPIC_MODEL"))
    parser.add_argument("--anthropic-version", type=str, default=os.getenv("ANTHROPIC_VERSION", "2023-06-01"))
    parser.add_argument("--anthropic-timeout", type=int, default=60)
    parser.add_argument("--llm-retries", type=int, default=2, help="Retries for invalid LLM output")
    parser.add_argument("--log-level", type=str, default=os.getenv("LOG_LEVEL", "INFO"))
    parser.add_argument("--log-file", type=str, default=os.getenv("LOG_FILE"))
    parser.add_argument("--log-payloads", action="store_true", help="Log full request payloads")
    parser.add_argument(
        "--llm-json-dir",
        type=str,
        default=os.getenv("LLM_JSON_DIR"),
        help="Directory to write one JSON file per LLM response (parsed from response_text)",
    )
    parser.add_argument("--database-id", type=str, default=os.getenv("SOFTR_DATABASE_ID"))
    parser.add_argument("--workspace-id", type=str, default=os.getenv("SOFTR_WORKSPACE_ID"))
    parser.add_argument("--database-name", type=str, default=os.getenv("SOFTR_DATABASE_NAME"))
    parser.add_argument("--database-description", type=str, default=os.getenv("SOFTR_DATABASE_DESCRIPTION"))
    parser.add_argument(
        "--use-existing-database",
        action="store_true",
        help="Use --database-id (or SOFTR_DATABASE_ID) instead of creating a new database",
    )
    parser.add_argument(
        "--linked-record-mode",
        type=str,
        default=os.getenv("SOFTR_LINKED_RECORD_MODE", "array"),
        choices=["single", "array"],
        help="How to send LINKED_RECORD values: single id or array of ids",
    )
    parser.add_argument(
        "--linked-record-option-key",
        type=str,
        default=os.getenv("SOFTR_LINKED_RECORD_OPTION_KEY", "linkedTableId"),
        help="Options key for LINKED_RECORD field to point to target table",
    )
    parser.add_argument(
        "--linked-record-option-keys",
        type=str,
        default=os.getenv("SOFTR_LINKED_RECORD_OPTION_KEYS", ""),
        help="Comma-separated fallback option keys for LINKED_RECORD fields",
    )

    parser.add_argument(
        "--records-endpoint-template",
        type=str,
        default=os.getenv("SOFTR_RECORDS_ENDPOINT_TEMPLATE"),
        help="Override records endpoint template. Use {tableId} and {databaseId} placeholders.",
    )
    parser.add_argument("--sleep", type=float, default=0.0, help="Seconds to sleep between API calls")

    return parser.parse_args()


def setup_logging(level: str, log_file: str | None) -> logging.Logger:
    logger = logging.getLogger("softr_seed")
    if logger.handlers:
        return logger
    logger.setLevel(level.upper())

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_file:
        log_path = Path(log_file).expanduser()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def write_llm_json(
    dir_path: str | None,
    filename: str,
    response_text: str,
    logger: logging.Logger | None = None,
) -> None:
    if not dir_path:
        return
    out_dir = Path(dir_path).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        data = parse_llm_response(response_text)
    except json.JSONDecodeError as exc:
        if logger:
            logger.warning("Failed to parse LLM response for JSON export: %s", exc)
        return
    out_file = out_dir / filename
    with out_file.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def ensure_env(key: str) -> str:
    val = os.getenv(key)
    if not val:
        raise SystemExit(f"Missing required env var: {key}")
    return val


def read_description(args: argparse.Namespace) -> str:
    if args.description and args.description_file:
        raise SystemExit("Use only one of --description or --description-file.")
    if args.description_file:
        with open(args.description_file, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    if args.description:
        return args.description.strip()
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    raise SystemExit("Missing description. Provide --description, --description-file, or pipe via stdin.")


def is_snake_case(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9_]*", value))


def parse_fk(desc: str | None) -> tuple[str, str] | None:
    if not desc:
        return None
    match = re.search(r"fk->([a-z0-9_]+)\\.([a-z0-9_]+)", str(desc))
    if not match:
        return None
    return match.group(1), match.group(2)


def is_pk(desc: str | None) -> bool:
    if not desc:
        return False
    return "pk" in str(desc).split(",")


def format_datetime(value: datetime) -> str:
    # Strip timezone info and microseconds, then add Z suffix for UTC
    dt = value.replace(microsecond=0, tzinfo=None)
    return dt.isoformat() + "Z"


def parse_llm_response(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
    return json.loads(match.group(0))


def extract_usage(payload: dict[str, Any]) -> UsageDict:
    usage = payload.get("usage") or {}

    def _int(value: Any) -> int:
        if value is None:
            return 0
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    return {
        "input_tokens": _int(usage.get("input_tokens")),
        "output_tokens": _int(usage.get("output_tokens")),
        "cache_creation_input_tokens": _int(usage.get("cache_creation_input_tokens")),
        "cache_read_input_tokens": _int(usage.get("cache_read_input_tokens")),
    }


def _load_pricing() -> dict[str, Any]:
    """Load pricing data from pricing.json next to this script."""
    pricing_path = Path(__file__).parent / "pricing.json"
    if not pricing_path.exists():
        return {}
    with open(pricing_path) as f:
        return json.load(f)


def cost_rates_for_model(model: str) -> CostRatesDict:
    def _get_env(name: str) -> float | None:
        value = os.getenv(name)
        if value is None or value == "":
            return None
        try:
            return float(value)
        except ValueError:
            return None

    # Load rates from pricing.json
    pricing = _load_pricing()
    models = pricing.get("models", {})
    aliases = pricing.get("aliases", {})

    # Resolve alias then look up model
    resolved = aliases.get(model, model)
    model_rates = models.get(resolved, {})

    rates: CostRatesDict = {
        "input": _get_env("ANTHROPIC_COST_INPUT_PER_M") or model_rates.get("input"),
        "output": _get_env("ANTHROPIC_COST_OUTPUT_PER_M") or model_rates.get("output"),
        "cache_write": _get_env("ANTHROPIC_COST_CACHE_WRITE_PER_M") or model_rates.get("cache_write"),
        "cache_read": _get_env("ANTHROPIC_COST_CACHE_READ_PER_M") or model_rates.get("cache_read"),
    }

    return rates


def compute_cost(usage: UsageDict, rates: CostRatesDict) -> CostDict | None:
    input_rate = rates.get("input")
    output_rate = rates.get("output")
    cache_write_rate = rates.get("cache_write")
    cache_read_rate = rates.get("cache_read")

    if input_rate is None and output_rate is None and cache_write_rate is None and cache_read_rate is None:
        return None

    input_cost = (usage.get("input_tokens", 0) * (input_rate or 0.0)) / 1_000_000
    output_cost = (usage.get("output_tokens", 0) * (output_rate or 0.0)) / 1_000_000
    cache_write_cost = (usage.get("cache_creation_input_tokens", 0) * (cache_write_rate or 0.0)) / 1_000_000
    cache_read_cost = (usage.get("cache_read_input_tokens", 0) * (cache_read_rate or 0.0)) / 1_000_000
    total = input_cost + output_cost + cache_write_cost + cache_read_cost

    return {
        "total": total,
        "input": input_cost,
        "output": output_cost,
        "cache_write": cache_write_cost,
        "cache_read": cache_read_cost,
    }


def call_llm(
    base_url: str,
    api_key: str,
    model: str,
    description: str,
    timeout: int,
    system_prompt: str,
    anthropic_version: str,
    validation_error: str | None = None,
) -> tuple[dict[str, Any], str, UsageDict]:
    url = base_url.rstrip("/") + "/v1/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": anthropic_version,
        "Content-Type": "application/json",
    }
    user_prompt = f"Input: {description}"
    if validation_error:
        user_prompt += f"\n\nValidation error: {validation_error}\nRegenerate JSON only."

    payload = {
        "model": model,
        "max_tokens": 2048,
        "temperature": 0.2,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code >= 300:
        raise RuntimeError(f"LLM error {resp.status_code}: {resp.text}")
    data = resp.json()
    usage = extract_usage(data)
    content = data.get("content") or []
    if isinstance(content, list):
        text = "".join([c.get("text", "") for c in content if isinstance(c, dict)]).strip()
    else:
        text = str(content).strip()
    return parse_llm_response(text), text, usage


def _parse_column_spec(
    col_data: dict[str, Any],
    table_name: str,
    logger: logging.Logger | None,
) -> ColumnSpec:
    """Parse a single column specification from LLM output."""
    cname = str(col_data.get("name", "")).strip()
    ctype = str(col_data.get("type", "")).strip()
    required = bool(col_data.get("required", False))
    desc = col_data.get("desc")

    if not cname or not is_snake_case(cname):
        raise SchemaValidationError(f"Invalid column name in table '{table_name}': {cname!r}")
    if ctype not in ALLOWED_SCHEMA_TYPES:
        raise SchemaValidationError(f"Invalid column type '{ctype}' in table '{table_name}.{cname}'")

    fk = parse_fk(desc)
    if fk and ctype != "linked_record":
        if logger:
            logger.warning("Coercing type to linked_record for fk column %s.%s (was %s)", table_name, cname, ctype)
        ctype = "linked_record"
    if ctype == "linked_record" and not fk:
        if logger:
            logger.warning("Linked_record without fk desc on %s.%s; will attempt inference later", table_name, cname)

    return ColumnSpec(name=cname, col_type=ctype, required=required, desc=desc, fk=fk)


def _validate_faker_columns(
    faker_columns: dict[str, Any],
    manual_generators: dict[str, Any],
    schema_names: set[str],
    table_name: str,
    logger: logging.Logger | None,
) -> dict[str, str]:
    """Validate and normalize faker column aliases."""
    result: dict[str, str] = {}
    placeholder_names = {"manualGenerators", "manualColumns", "fakerColumns", "schema", "rows", "name"}

    for col, alias in list(faker_columns.items()):
        if col not in schema_names:
            raise SchemaValidationError(f"fakerColumns references unknown column '{table_name}.{col}'")

        if alias is None or alias == "":
            if logger:
                logger.warning("Removing empty faker alias for %s.%s", table_name, col)
            continue

        alias_str = str(alias)
        if alias_str in placeholder_names:
            if logger:
                logger.warning("Dropping placeholder faker alias '%s' for %s.%s", alias_str, table_name, col)
            continue

        # Parameterized integer range
        if alias_str.startswith("f.n.i("):
            if not re.fullmatch(r"f\.n\.i\(-?\d+,\s*-?\d+\)", alias_str):
                raise SchemaValidationError(f"Invalid faker alias '{alias_str}' for '{table_name}.{col}'")
            result[col] = alias_str
            continue

        # Known static alias
        if alias_str in ALLOWED_FAKER_ALIASES:
            result[col] = alias_str
            continue

        # Check if it's actually a manual generator misplaced in fakerColumns
        try:
            parse_manual_generator(alias_str)
            if col not in manual_generators:
                manual_generators[col] = alias_str
                if logger:
                    logger.warning(
                        "Moved manual generator '%s' from fakerColumns to manualGenerators for %s.%s",
                        alias_str, table_name, col,
                    )
        except ValueError:
            raise SchemaValidationError(f"Invalid faker alias '{alias_str}' for '{table_name}.{col}'")

    return result


def _validate_manual_generators(
    manual_generators: dict[str, Any],
    schema_names: set[str],
    table_name: str,
) -> dict[str, str]:
    """Validate manual generator expressions."""
    result: dict[str, str] = {}
    for col, expr in manual_generators.items():
        if col not in schema_names:
            raise SchemaValidationError(f"manualGenerators references unknown column '{table_name}.{col}'")
        if not isinstance(expr, str) or not expr:
            raise SchemaValidationError(f"manualGenerators for '{table_name}.{col}' must be a string")
        try:
            parse_manual_generator(expr)
        except ValueError as exc:
            raise SchemaValidationError(f"Invalid manual generator '{expr}' for '{table_name}.{col}': {exc}") from exc
        result[col] = str(expr)
    return result


def _validate_manual_columns(
    manual_columns: dict[str, Any],
    schema_names: set[str],
    table_name: str,
    rows: int,
) -> dict[str, list[Any]]:
    """Validate manual column values."""
    result: dict[str, list[Any]] = {}
    for col, values in manual_columns.items():
        if col not in schema_names:
            raise SchemaValidationError(f"manualColumns references unknown column '{table_name}.{col}'")
        if not isinstance(values, list):
            raise SchemaValidationError(f"manualColumns for '{table_name}.{col}' must be a list")
        if len(values) != rows:
            raise SchemaValidationError(
                f"manualColumns for '{table_name}.{col}' must have exactly {rows} values (got {len(values)})"
            )
        result[col] = values
    return result


def _resolve_generator_collisions(
    faker_columns: dict[str, str],
    manual_generators: dict[str, str],
    manual_columns: dict[str, list[Any]],
    table_name: str,
    logger: logging.Logger | None,
) -> None:
    """Remove duplicate generators with precedence: manualColumns > manualGenerators > fakerColumns."""
    for col in set(manual_columns) & set(manual_generators):
        manual_generators.pop(col, None)
        if logger:
            logger.warning("Removed manualGenerators for %s.%s (manualColumns takes precedence)", table_name, col)
    for col in set(manual_columns) & set(faker_columns):
        faker_columns.pop(col, None)
        if logger:
            logger.warning("Removed fakerColumns for %s.%s (manualColumns takes precedence)", table_name, col)
    for col in set(manual_generators) & set(faker_columns):
        faker_columns.pop(col, None)
        if logger:
            logger.warning("Removed fakerColumns for %s.%s (manualGenerators takes precedence)", table_name, col)


def _parse_single_table(
    table_data: dict[str, Any],
    logger: logging.Logger | None,
) -> TableSpec:
    """Parse and validate a single table specification."""
    name = str(table_data.get("name", "")).strip()
    if not name or not is_snake_case(name):
        raise SchemaValidationError(f"Invalid table name (must be snake_case): {name!r}")

    rows = int(table_data.get("rows", 10))
    schema_in = table_data.get("schema") or []
    if not isinstance(schema_in, list) or not schema_in:
        raise SchemaValidationError(f"Table '{name}' missing schema")

    # Parse columns
    schema = [_parse_column_spec(c, name, logger) for c in schema_in]
    schema_names = {c.name for c in schema}

    # Get raw generator configs
    faker_columns_raw = table_data.get("fakerColumns") or {}
    manual_generators_raw = table_data.get("manualGenerators") or {}
    manual_columns_raw = table_data.get("manualColumns") or {}

    if not isinstance(faker_columns_raw, dict) or not isinstance(manual_generators_raw, dict) or not isinstance(manual_columns_raw, dict):
        raise SchemaValidationError(f"Invalid faker/manual config for table '{name}'")

    # Validate and normalize (manual_generators_raw may be mutated by _validate_faker_columns)
    faker_columns = _validate_faker_columns(faker_columns_raw, manual_generators_raw, schema_names, name, logger)
    manual_generators = _validate_manual_generators(manual_generators_raw, schema_names, name)
    manual_columns = _validate_manual_columns(manual_columns_raw, schema_names, name, rows)

    # Resolve collisions
    _resolve_generator_collisions(faker_columns, manual_generators, manual_columns, name, logger)

    return TableSpec(
        name=name,
        rows=rows,
        schema=schema,
        faker_columns=faker_columns,
        manual_generators=manual_generators,
        manual_columns=manual_columns,
    )


def _build_pk_map(tables: list[TableSpec]) -> dict[str, str]:
    """Build mapping of table name to primary key column name."""
    pk_by_table: dict[str, str] = {}
    for t in tables:
        pk = None
        for c in t.schema:
            if is_pk(c.desc):
                pk = c.name
                break
        if not pk and t.schema:
            pk = t.schema[0].name
        if pk:
            pk_by_table[t.name] = pk
    return pk_by_table


def _infer_and_normalize_fks(
    tables: list[TableSpec],
    table_by_name: dict[str, TableSpec],
    pk_by_table: dict[str, str],
    logger: logging.Logger | None,
) -> None:
    """Infer FK relationships and normalize FK targets."""
    for t in tables:
        for col in t.schema:
            # Infer FK from ref() generator (e.g., ref(users.user_id) -> fk to users.user_id)
            if col.col_type == "linked_record" and not col.fk:
                gen = t.manual_generators.get(col.name)
                if gen and gen.startswith("ref(") and gen.endswith(")"):
                    ref_expr = gen[4:-1].split(",")[0]  # Handle ref(t.c,unique)
                    if "." in ref_expr:
                        ref_table, ref_col = ref_expr.split(".", 1)
                        if ref_table in table_by_name:
                            col.fk = (ref_table, ref_col)
                            col.desc = f"fk->{ref_table}.{ref_col}"
                            if logger:
                                logger.info("Inferred fk from ref() for %s.%s -> %s.%s", t.name, col.name, ref_table, ref_col)

            # Infer FK from column name pattern (e.g., client_id -> clients)
            if col.col_type == "linked_record" and not col.fk:
                if col.name.endswith("_id"):
                    base = col.name[:-3]
                    candidates = [base, f"{base}s"]
                    ref_table = next((c for c in candidates if c in table_by_name), None)
                    if ref_table:
                        ref_col = pk_by_table.get(ref_table)
                        if ref_col:
                            col.fk = (ref_table, ref_col)
                            col.desc = f"fk->{ref_table}.{ref_col}"
                            if logger:
                                logger.info("Inferred fk for %s.%s -> %s.%s", t.name, col.name, ref_table, ref_col)

            # Validate and normalize FK targets
            if col.fk:
                ref_table, ref_col = col.fk
                ref_tbl = table_by_name.get(ref_table)
                if not ref_tbl:
                    raise SchemaValidationError(f"Ref target table not found: {ref_table}")
                ref_cols = {c.name for c in ref_tbl.schema}
                if ref_col not in ref_cols:
                    if ref_col == "id" and ref_table in pk_by_table:
                        new_col = pk_by_table[ref_table]
                        if logger:
                            logger.warning(
                                "Rewriting fk %s.%s from %s.id to %s.%s",
                                t.name, col.name, ref_table, ref_table, new_col,
                            )
                        col.fk = (ref_table, new_col)
                        col.desc = f"fk->{ref_table}.{new_col}"
                    else:
                        raise SchemaValidationError(f"Ref target column not found: {ref_table}.{ref_col}")


def _auto_add_ref_generators(
    tables: list[TableSpec],
    logger: logging.Logger | None,
) -> None:
    """Auto-add ref() generators for FK columns without generators."""
    for t in tables:
        for col in t.schema:
            if col.fk and col.name not in t.manual_generators and col.name not in t.manual_columns and col.name not in t.faker_columns:
                ref_table, ref_col = col.fk
                t.manual_generators[col.name] = f"ref({ref_table}.{ref_col})"
                if logger:
                    logger.info("Added manual generator ref(%s.%s) for fk column %s.%s", ref_table, ref_col, t.name, col.name)


def validate_and_build_schema(raw: dict[str, Any], logger: logging.Logger | None = None) -> list[TableSpec]:
    """Validate LLM output and build table specifications."""
    # Extract tables array
    tables_raw = raw.get("tables")
    if isinstance(raw, list):
        tables_raw = raw
    if not isinstance(tables_raw, list) or not tables_raw:
        raise SchemaValidationError("LLM response missing 'tables' array.")

    # First pass: parse and validate individual tables
    tables = [_parse_single_table(t, logger) for t in tables_raw]

    # Second pass: infer/normalize FK targets and add generators
    table_by_name = {t.name: t for t in tables}
    pk_by_table = _build_pk_map(tables)
    _infer_and_normalize_fks(tables, table_by_name, pk_by_table, logger)
    _auto_add_ref_generators(tables, logger)

    return tables


def faker_value(alias: str, faker: Faker, rng: random.Random) -> Any:
    """Generate a fake value based on the alias using dictionary dispatch."""
    # Check static aliases first
    if alias in FAKER_ALIAS_CONFIG:
        _, generator = FAKER_ALIAS_CONFIG[alias]
        return generator(faker, rng)

    # Check parameterized integer range
    match = re.fullmatch(r"f\.n\.i\((-?\d+),\s*(-?\d+)\)", alias)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        return rng.randint(start, end)

    raise ValueError(f"Unknown faker alias: {alias}")


def parse_manual_generator(expr: str) -> tuple[str, tuple[Any, ...]]:
    expr = expr.strip()
    if expr == "uuid()":
        return ("uuid", ())
    if expr == "now()":
        return ("now", ())
    if expr.startswith("enum(") and expr.endswith(")"):
        raw = expr[len("enum(") : -1]
        options = [o for o in raw.split("|") if o]
        return ("enum", tuple(options))
    if expr.startswith("range(") and expr.endswith(")"):
        raw = expr[len("range(") : -1]
        start, end = [s.strip() for s in raw.split(",", 1)]
        return ("range", (int(start), int(end)))
    if expr.startswith("ref(") and expr.endswith(")"):
        raw = expr[len("ref(") : -1]
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        target = parts[0]
        unique = len(parts) > 1 and parts[1] == "unique"
        if "." not in target:
            raise ValueError(f"Invalid ref target: {expr}")
        table, col = target.split(".", 1)
        return ("ref", (table, col, unique))
    if expr.startswith("date(") and expr.endswith(")"):
        raw = expr[len("date(") : -1]
        return ("date", (int(raw),))
    raise ValueError(f"Unsupported manual generator: {expr}")


def default_value_for_type(col_type: str, faker: Faker, rng: random.Random) -> Any:
    if col_type == "uuid":
        return str(uuid.uuid4())
    if col_type == "text":
        return faker.sentence(nb_words=4).rstrip(".")
    if col_type == "int":
        return rng.randint(0, 1000)
    if col_type == "bool":
        return rng.choice([True, False])
    if col_type == "date":
        return faker.date()
    if col_type == "timestamp":
        return format_datetime(faker.date_time())
    if col_type == "linked_record":
        return None
    return faker.word()


def topological_sort_tables(tables: list[TableSpec], logger: logging.Logger) -> list[TableSpec]:
    by_name = {t.name: t for t in tables}
    deps: dict[str, set[str]] = {t.name: set() for t in tables}
    for t in tables:
        for col in t.schema:
            if col.fk:
                ref_table, _ref_col = col.fk
                if ref_table in by_name and ref_table != t.name:
                    deps[t.name].add(ref_table)

    result: list[TableSpec] = []
    ready = [name for name, d in deps.items() if not d]
    while ready:
        name = ready.pop()
        result.append(by_name[name])
        for t_name, d in deps.items():
            if name in d:
                d.remove(name)
                if not d:
                    ready.append(t_name)

    if len(result) != len(tables):
        logger.warning("Cycle detected in fk dependencies. Using original table order.")
        return tables

    return result


def pick_primary_field(table: TableSpec) -> str:
    for col in table.schema:
        if col.desc and "pk" in str(col.desc):
            return col.name
    return table.schema[0].name


def detect_junction_tables(tables: list[TableSpec]) -> set[str]:
    """Identify junction/many-to-many tables where all non-PK columns are FKs."""
    junction = set()
    for t in tables:
        pk = pick_primary_field(t)
        non_pk = [c for c in t.schema if c.name != pk]
        if non_pk and all(c.fk for c in non_pk):
            junction.add(t.name)
    return junction


def snake_to_title(name: str) -> str:
    """Convert snake_case to Title Case (e.g., 'project_name' -> 'Project Name')."""
    return " ".join(word.capitalize() for word in name.split("_"))


def build_table_payload(
    table: TableSpec,
    primary_field: str,
) -> dict[str, Any]:
    fields = []
    for col in table.schema:
        if col.name == primary_field:
            continue
        if col.fk:
            continue
        softr_type = SOFTR_TYPE_MAP[col.col_type]
        options: dict[str, Any] = {}
        if softr_type == SOFTR_SELECT:
            # Extract choices from enum() generator if present
            choices = []
            if col.name in table.manual_generators:
                expr = table.manual_generators[col.name]
                if expr.startswith("enum(") and expr.endswith(")"):
                    raw = expr[len("enum(") : -1]
                    choices = [{"label": snake_to_title(o)} for o in raw.split("|") if o]
            options["choices"] = choices
        fields.append({"name": snake_to_title(col.name), "type": softr_type, "options": options})
    return {
        "name": snake_to_title(table.name),
        "description": None,
        "primaryFieldName": snake_to_title(primary_field),
        "fields": fields,
    }


# ---------------------------------------------------------------------------
# HTTP client with connection pooling
# ---------------------------------------------------------------------------

class HttpClient:
    """HTTP client wrapper with connection pooling via requests.Session."""

    def __init__(self, headers: dict[str, str], dry_run: bool, logger: logging.Logger, log_payloads: bool = False):
        self.session = requests.Session()
        self.session.headers.update(headers)
        self.dry_run = dry_run
        self.logger = logger
        self.log_payloads = log_payloads

    def post(self, url: str, payload: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
        if self.dry_run:
            self.logger.info("DRY RUN POST %s", url)
            if self.log_payloads:
                self.logger.info("Payload:\n%s", json.dumps(payload, indent=2))
            return {}
        if self.log_payloads:
            self.logger.debug("POST %s payload:\n%s", url, json.dumps(payload, indent=2))
        resp = self.session.post(url, json=payload, timeout=timeout)
        if resp.status_code >= 300:
            payload_dump = json.dumps(payload, indent=2)
            headers_dump = dict(resp.headers)
            raise RuntimeError(
                f"HTTP {resp.status_code} from {url}\n"
                f"Response: {resp.text}\n"
                f"Response headers: {json.dumps(headers_dump, indent=2)}\n"
                f"Payload: {payload_dump}"
            )
        return resp.json()

    def get(self, url: str, timeout: int = 60) -> dict[str, Any]:
        if self.dry_run:
            self.logger.info("DRY RUN GET %s", url)
            return {}
        resp = self.session.get(url, timeout=timeout)
        if resp.status_code >= 300:
            raise RuntimeError(f"HTTP {resp.status_code} from {url}: {resp.text}")
        return resp.json()

    def close(self):
        self.session.close()


def post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
    client: HttpClient | None = None,
) -> dict[str, Any]:
    """Legacy wrapper - prefer using HttpClient directly."""
    if client:
        return client.post(url, payload)
    if dry_run:
        logger.info("DRY RUN POST %s", url)
        if log_payloads:
            logger.info("Payload:\n%s", json.dumps(payload, indent=2))
        return {}
    if log_payloads:
        logger.debug("POST %s payload:\n%s", url, json.dumps(payload, indent=2))
    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    if resp.status_code >= 300:
        payload_dump = json.dumps(payload, indent=2)
        headers_dump = dict(resp.headers)
        raise RuntimeError(
            f"HTTP {resp.status_code} from {url}\n"
            f"Response: {resp.text}\n"
            f"Response headers: {json.dumps(headers_dump, indent=2)}\n"
            f"Payload: {payload_dump}"
        )
    return resp.json()


def get_json(
    url: str,
    headers: dict[str, str],
    dry_run: bool,
    logger: logging.Logger,
    client: HttpClient | None = None,
) -> dict[str, Any]:
    """Legacy wrapper - prefer using HttpClient directly."""
    if client:
        return client.get(url)
    if dry_run:
        logger.info("DRY RUN GET %s", url)
        return {}
    resp = requests.get(url, headers=headers, timeout=60)
    if resp.status_code >= 300:
        raise RuntimeError(f"HTTP {resp.status_code} from {url}: {resp.text}")
    return resp.json()


def default_database_name(description: str) -> str:
    cleaned = " ".join(description.split()).strip()
    if not cleaned:
        return "Generated Database"
    if len(cleaned) > 60:
        cleaned = cleaned[:57].rstrip() + "..."
    return f"Generated - {cleaned}"


def create_database(
    base_url: str,
    headers: dict[str, str],
    workspace_id: str,
    name: str,
    description: str | None,
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
) -> str:
    url = base_url.rstrip("/") + "/databases"
    payload = {"workspaceId": workspace_id, "name": name, "description": description}
    logger.info("Creating database: %s", name)
    response = post_json(url, headers, payload, dry_run, logger, log_payloads)
    database_id = (
        response.get("data", {}).get("id")
        or response.get("id")
        or ("DRY_RUN_DATABASE_ID" if dry_run else None)
    )
    if not database_id:
        raise RuntimeError(f"Could not determine database id: {response}")
    return database_id


def fetch_table_fields(
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    dry_run: bool,
    logger: logging.Logger,
) -> list[dict[str, Any]]:
    endpoints = [
        base_url.rstrip("/") + f"/databases/{database_id}/tables/{table_id}",
        base_url.rstrip("/") + f"/tables/{table_id}",
        base_url.rstrip("/") + f"/databases/{database_id}/tables",
    ]
    for url in endpoints:
        try:
            response = get_json(url, headers, dry_run, logger)
        except Exception as exc:
            logger.debug("Failed to fetch table fields from %s: %s", url, exc)
            continue
        if not response:
            continue
        data = response.get("data")
        if isinstance(data, dict) and (data.get("id") == table_id or data.get("tableId") == table_id):
            fields = data.get("fields") or []
            if fields:
                return fields
        if isinstance(data, list):
            for table in data:
                if table.get("id") == table_id:
                    fields = table.get("fields") or []
                    if fields:
                        return fields
        fields = response.get("fields")
        if fields:
            return fields
    return []


def parse_option_keys(primary: str, fallback_csv: str) -> list[str]:
    keys = []
    if primary:
        keys.append(primary)
    for raw in (fallback_csv or "").split(","):
        key = raw.strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def add_or_update_linked_field(
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    field_id: str | None,
    field_name: str,
    linked_table_id: str,
    option_keys: list[str],
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
) -> str | None:
    if not option_keys:
        option_keys = ["linkedTableId"]
    last_error: Exception | None = None
    for key in option_keys:
        payload = {"name": field_name, "type": "LINKED_RECORD", "options": {key: linked_table_id}}
        if field_id:
            url = base_url.rstrip("/") + f"/databases/{database_id}/tables/{table_id}/fields/{field_id}"
            logger.info("Updating linked field '%s' on table %s using option '%s'", field_name, table_id, key)
        else:
            url = base_url.rstrip("/") + f"/databases/{database_id}/tables/{table_id}/fields"
            logger.info("Adding linked field '%s' on table %s using option '%s'", field_name, table_id, key)
        try:
            resp = post_json(url, headers, payload, dry_run, logger, log_payloads)
            if not dry_run:
                data = resp.get("data") or {}
                if data.get("type") and data.get("type") != "LINKED_RECORD":
                    logger.warning(
                        "Linked field '%s' created/updated with unexpected type '%s'",
                        field_name,
                        data.get("type"),
                    )
            if dry_run:
                return field_id or f"DRY_RUN_FIELD_{field_name}"
            return (resp.get("data") or {}).get("id")
        except Exception as exc:
            last_error = exc
            msg = str(exc)
            if "UNKNOWN_FIELD" in msg or "Invalid payload" in msg or "options" in msg:
                logger.warning("Linked field attempt with option '%s' failed: %s", key, exc)
                continue
            raise
    if last_error:
        raise last_error
    return None


def add_table_field(
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    field_name: str,
    field_type: str,
    options: dict[str, Any] | None,
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
) -> str | None:
    url = base_url.rstrip("/") + f"/databases/{database_id}/tables/{table_id}/fields"
    payload = {"name": field_name, "type": field_type, "options": options or {}}
    logger.info("Adding field '%s' (%s) on table %s", field_name, field_type, table_id)
    resp = post_json(url, headers, payload, dry_run, logger, log_payloads)
    if dry_run:
        return f"DRY_RUN_FIELD_{field_name}"
    return (resp.get("data") or {}).get("id")


def add_linked_field(
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    field_name: str,
    linked_table_id: str,
    option_keys: list[str],
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
) -> str | None:
    return add_or_update_linked_field(
        base_url,
        headers,
        database_id,
        table_id,
        None,
        field_name,
        linked_table_id,
        option_keys,
        dry_run,
        logger,
        log_payloads,
    )


def generate_reciprocal_field_name(source_table: str, existing: Iterable[str]) -> str:
    base = f"{source_table}_list"
    if base not in existing:
        return base
    alt = f"{source_table}_links"
    if alt not in existing:
        return alt
    alt2 = f"{source_table}_refs"
    if alt2 not in existing:
        return alt2
    idx = 2
    while True:
        name = f"{source_table}_list_{idx}"
        if name not in existing:
            return name
        idx += 1


def index_record_ids(
    table_name: str,
    records: list[dict[str, Any]],
    record_ids: list[str],
) -> dict[str, dict[Any, list[str]]]:
    index: dict[str, dict[Any, list[str]]] = {}
    for record, record_id in zip(records, record_ids):
        for col, value in record.items():
            index.setdefault(col, {}).setdefault(value, []).append(record_id)
    return index


def build_field_id_map(
    table: TableSpec,
    table_response: dict[str, Any],
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    dry_run: bool,
    logger: logging.Logger,
    allow_missing: bool = False,
) -> dict[str, str]:
    if dry_run:
        # Use column names as stand-ins during dry runs.
        return {col.name: col.name for col in table.schema}

    # Build mapping from Title Case field names to field IDs
    title_to_id: dict[str, str] = {}
    data = table_response.get("data") or {}
    for field in data.get("fields", []) or []:
        name = field.get("name")
        field_id = field.get("id")
        if name and field_id:
            title_to_id[name] = field_id

    # Map snake_case column names to field IDs (via Title Case conversion)
    field_id_by_name: dict[str, str] = {}
    for col in table.schema:
        title_name = snake_to_title(col.name)
        if title_name in title_to_id:
            field_id_by_name[col.name] = title_to_id[title_name]

    primary_field_id = data.get("primaryFieldId")
    primary_field_name = pick_primary_field(table)
    if primary_field_id and primary_field_name not in field_id_by_name:
        field_id_by_name[primary_field_name] = primary_field_id

    needed = {c.name for c in table.schema}
    missing = needed - set(field_id_by_name)
    if missing and not allow_missing:
        logger.warning("Missing field ids for %s, attempting to refetch table fields.", ", ".join(sorted(missing)))
        fields = fetch_table_fields(base_url, headers, database_id, table_id, dry_run, logger)
        for field in fields:
            name = field.get("name")
            field_id = field.get("id")
            if name and field_id:
                title_to_id[name] = field_id
        # Re-map after refetch
        for col in table.schema:
            if col.name in field_id_by_name:
                continue
            title_name = snake_to_title(col.name)
            if title_name in title_to_id:
                field_id_by_name[col.name] = title_to_id[title_name]

    missing = needed - set(field_id_by_name)
    if missing and not allow_missing:
        raise RuntimeError(f"Missing field ids for columns: {', '.join(sorted(missing))}")

    return field_id_by_name


def create_records(
    base_url: str,
    headers: dict[str, str],
    database_id: str,
    table_id: str,
    table_name: str,
    field_id_by_name: dict[str, str],
    records: list[dict[str, Any]],
    dry_run: bool,
    logger: logging.Logger,
    log_payloads: bool,
    sleep_seconds: float,
    endpoint_template: str | None,
    fk_map: dict[str, tuple[str, str]],
    record_id_index: dict[str, dict[str, dict[Any, list[str]]]],
    record_ids_by_table: dict[str, list[str]],
    linked_record_mode: str,
    rng: random.Random,
    select_columns: set[str] | None = None,
) -> list[str]:
    url_template = endpoint_template or (base_url.rstrip("/") + "/databases/{databaseId}/tables/{tableId}/records")
    url = url_template.format(databaseId=database_id, tableId=table_id)
    select_columns = select_columns or set()
    if select_columns:
        logger.info("SELECT columns for table %s: %s", table_name, select_columns)
    created_ids: list[str] = []
    for idx, record in enumerate(records, start=1):
        fields_payload = {}
        for name, value in record.items():
            field_id = field_id_by_name.get(name)
            if not field_id:
                raise RuntimeError(f"Missing field id for '{name}'")
            if name in fk_map:
                ref_table, ref_col = fk_map[name]
                value_map = record_id_index.get(ref_table, {}).get(ref_col, {})
                candidates = value_map.get(value) if value_map else None
                if not candidates:
                    logger.warning(
                        "FK lookup miss: %s.%s value %r not in index[%s][%s], "
                        "falling back to random from %d records",
                        table_name, name, value, ref_table, ref_col,
                        len(record_ids_by_table.get(ref_table, [])),
                    )
                    candidates = record_ids_by_table.get(ref_table, [])
                if not candidates:
                    raise RuntimeError(f"No record ids available for linked table '{ref_table}'")
                linked_id = candidates[0] if len(candidates) == 1 else rng.choice(candidates)
                fields_payload[field_id] = [linked_id] if linked_record_mode == "array" else linked_id
            elif name in select_columns:
                title_value = snake_to_title(value) if value else None
                logger.debug("SELECT field %s value: %r -> %r", name, value, {"label": title_value} if title_value else None)
                fields_payload[field_id] = {"label": title_value} if title_value else None
            else:
                fields_payload[field_id] = value
        payload = {"fields": fields_payload}
        logger.info("Creating record %d/%d on %s", idx, len(records), url)
        resp = post_json(url, headers, payload, dry_run, logger, log_payloads)
        if sleep_seconds:
            time.sleep(sleep_seconds)
        if not dry_run:
            record_id = (resp.get("data") or {}).get("id")
            if record_id:
                created_ids.append(record_id)
    if dry_run:
        created_ids = [f"DRY_RUN_RECORD_{i}" for i in range(1, len(records) + 1)]
    record_ids_by_table[table_name] = created_ids
    return created_ids


def generate_records(
    table: TableSpec,
    faker: Faker,
    rng: random.Random,
    pending_refs: list[tuple[str, int, str, str, bool]],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []

    for i in range(table.rows):
        row: dict[str, Any] = {}
        for col in table.schema:
            if col.name in table.manual_columns:
                row[col.name] = table.manual_columns[col.name][i]
                continue
            if col.name in table.manual_generators:
                expr = table.manual_generators[col.name]
                kind, params = parse_manual_generator(expr)
                if kind == "uuid":
                    row[col.name] = str(uuid.uuid4())
                elif kind == "now":
                    row[col.name] = format_datetime(datetime.now(timezone.utc))
                elif kind == "enum":
                    row[col.name] = rng.choice(list(params)) if params else None
                elif kind == "range":
                    row[col.name] = rng.randint(params[0], params[1])
                elif kind == "date":
                    days = int(params[0])
                    row[col.name] = (date.today() + timedelta(days=days)).isoformat()
                elif kind == "ref":
                    ref_table, ref_col, unique = params
                    pending_refs.append((table.name, i, col.name, f"{ref_table}.{ref_col}", unique))
                    row[col.name] = None
                else:
                    row[col.name] = None
                continue
            if col.name in table.faker_columns:
                row[col.name] = faker_value(table.faker_columns[col.name], faker, rng)
                continue

            row[col.name] = default_value_for_type(col.col_type, faker, rng)

        records.append(row)

    return records


def _resolve_junction_table_refs(
    records_by_table: dict[str, list[dict[str, Any]]],
    table_cols: dict[str, set[str]],
    jt_name: str,
    refs: list[tuple[str, int, str, str, bool]],
    rng: random.Random,
) -> None:
    """Resolve FK refs for a junction table, ensuring unique FK-tuple combinations."""
    # Group refs by column
    cols_info: dict[str, str] = {}  # col_name -> ref_target
    for _table_name, _row_idx, col_name, ref_target, _unique in refs:
        cols_info[col_name] = ref_target

    num_rows = len(records_by_table[jt_name])
    col_names = sorted(cols_info.keys())

    # Build value pools per FK column
    value_pools: list[list[Any]] = []
    for col_name in col_names:
        ref_target = cols_info[col_name]
        ref_table, ref_col = ref_target.split(".", 1)
        if ref_table not in table_cols or ref_col not in table_cols[ref_table]:
            raise SchemaValidationError(f"Ref target not found: {ref_target}")
        values = [row[ref_col] for row in records_by_table[ref_table]]
        if not values or any(v is None for v in values):
            raise SchemaValidationError(f"Ref target empty or unresolved: {ref_target}")
        value_pools.append(values)

    # Generate unique combinations, shuffle, take first num_rows
    combos = list(itertools_product(*value_pools))
    if len(combos) < num_rows:
        raise SchemaValidationError(
            f"Not enough unique FK combinations for junction table '{jt_name}': "
            f"need {num_rows}, have {len(combos)}"
        )
    rng.shuffle(combos)
    selected = combos[:num_rows]

    # Assign values
    for i in range(num_rows):
        for j, col_name in enumerate(col_names):
            records_by_table[jt_name][i][col_name] = selected[i][j]


def resolve_refs(
    records_by_table: dict[str, list[dict[str, Any]]],
    tables: list[TableSpec],
    pending_refs: list[tuple[str, int, str, str, bool]],
    rng: random.Random,
) -> None:
    table_cols = {t.name: {c.name for c in t.schema} for t in tables}
    junction_tables = detect_junction_tables(tables)

    # Separate junction-table refs from regular refs
    junction_refs: dict[str, list[tuple[str, int, str, str, bool]]] = {}
    regular_refs: list[tuple[str, int, str, str, bool]] = []
    for ref in pending_refs:
        table_name = ref[0]
        if table_name in junction_tables:
            junction_refs.setdefault(table_name, []).append(ref)
        else:
            regular_refs.append(ref)

    # Handle junction tables: coordinate all FK columns together for unique combos
    for jt_name, refs in junction_refs.items():
        _resolve_junction_table_refs(records_by_table, table_cols, jt_name, refs, rng)

    # Handle regular refs
    by_ref_key: dict[tuple[str, str, bool], list[tuple[str, int, str]]] = {}
    for table_name, row_idx, col_name, ref_target, unique in regular_refs:
        by_ref_key.setdefault((ref_target, table_name, unique), []).append(
            (table_name, row_idx, col_name)
        )

    for (ref_target, _table_name, unique), rows in by_ref_key.items():
        ref_table, ref_col = ref_target.split(".", 1)
        if ref_table not in table_cols or ref_col not in table_cols[ref_table]:
            raise SchemaValidationError(f"Ref target not found: {ref_target}")

        values = [row[ref_col] for row in records_by_table[ref_table]]
        if not values:
            raise SchemaValidationError(f"Ref target has no values: {ref_target}")
        if any(v is None for v in values):
            raise SchemaValidationError(f"Ref target contains unresolved values: {ref_target}")

        if unique:
            if len(values) < len(rows):
                raise SchemaValidationError(f"Not enough unique values for {ref_target}")
            rng.shuffle(values)
            for idx, (table_name, row_idx, col_name) in enumerate(rows):
                records_by_table[table_name][row_idx][col_name] = values[idx]
        else:
            # Shuffled round-robin for even distribution across parents
            pool = list(values)
            rng.shuffle(pool)
            for idx, (table_name, row_idx, col_name) in enumerate(rows):
                records_by_table[table_name][row_idx][col_name] = pool[idx % len(pool)]


@dataclass
class LLMResult:
    """Result from LLM schema generation."""
    tables: list[TableSpec]
    llm_time: float
    usage_totals: UsageDict


def generate_schema_from_llm(
    args: argparse.Namespace,
    description: str,
    logger: logging.Logger,
) -> LLMResult:
    """Generate and validate schema from LLM with retries."""
    system_prompt = load_system_prompt()
    usage_totals: UsageDict = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    llm_time = 0.0
    raw_schema = None
    last_error: str | None = None
    tables: list[TableSpec] | None = None

    for attempt in range(args.llm_retries + 1):
        llm_start = time.perf_counter()
        raw_schema, raw_text, usage = call_llm(
            args.anthropic_base_url,
            args.anthropic_api_key,
            args.anthropic_model,
            description,
            args.anthropic_timeout,
            system_prompt,
            args.anthropic_version,
            validation_error=last_error,
        )
        llm_time += time.perf_counter() - llm_start

        for key in usage_totals:
            usage_totals[key] += usage.get(key, 0)

        write_llm_json(
            args.llm_json_dir,
            f"llm_response_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}_a{attempt + 1}.json",
            raw_text,
            logger,
        )

        try:
            tables = validate_and_build_schema(raw_schema, logger)
            break
        except SchemaValidationError as exc:
            last_error = str(exc)
            logger.warning(
                "LLM schema validation failed (attempt %d/%d): %s",
                attempt + 1,
                args.llm_retries + 1,
                exc,
            )
            tables = None

    if not raw_schema or not tables:
        raise SystemExit(f"LLM failed to produce a valid schema after {args.llm_retries + 1} attempts.")

    return LLMResult(tables=tables, llm_time=llm_time, usage_totals=usage_totals)


def get_or_create_database(
    args: argparse.Namespace,
    description: str,
    client: HttpClient,
    logger: logging.Logger,
) -> str:
    """Get existing database ID or create a new one."""
    if args.use_existing_database:
        if not args.database_id:
            raise SystemExit("SOFTR_DATABASE_ID (or --database-id) is required with --use-existing-database.")
        logger.info("Using existing database id: %s", args.database_id)
        return args.database_id

    if not args.workspace_id:
        raise SystemExit("SOFTR_WORKSPACE_ID (or --workspace-id) is required to create a database.")

    db_name = args.database_name or default_database_name(description)
    db_description = args.database_description or description

    url = args.base_url.rstrip("/") + "/databases"
    payload = {"workspaceId": args.workspace_id, "name": db_name, "description": db_description}
    logger.info("Creating database: %s", db_name)
    response = client.post(url, payload)

    database_id = (
        response.get("data", {}).get("id")
        or response.get("id")
        or ("DRY_RUN_DATABASE_ID" if args.dry_run else None)
    )
    if not database_id:
        raise RuntimeError(f"Could not determine database id: {response}")
    return database_id


def create_all_tables(
    tables: list[TableSpec],
    database_id: str,
    args: argparse.Namespace,
    client: HttpClient,
    logger: logging.Logger,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Create all tables without linked fields. Returns (table_id_by_name, table_response_by_name)."""
    table_id_by_name: dict[str, str] = {}
    table_response_by_name: dict[str, dict[str, Any]] = {}

    for table in tables:
        primary_field = pick_primary_field(table)
        payload = build_table_payload(table, primary_field)
        create_url = args.base_url.rstrip("/") + f"/databases/{database_id}/tables"
        # Filter out linked_record fields (added later)
        payload["fields"] = [f for f in payload.get("fields", []) if f.get("type") != SOFTR_LINKED_RECORD]
        # Softr requires at least one field besides primary - add placeholder if empty
        if not payload["fields"]:
            payload["fields"] = [{"name": "Placeholder", "type": SOFTR_SINGLE_LINE_TEXT, "options": {}}]
            logger.warning("Table %s has no non-FK fields, adding placeholder field", table.name)

        logger.info("Creating table: %s", table.name)
        response = client.post(create_url, payload)

        table_id = (
            response.get("data", {}).get("id")
            or response.get("id")
            or ("DRY_RUN_TABLE_ID" if args.dry_run else None)
        )
        if not table_id:
            raise RuntimeError(f"Could not determine table id for '{table.name}': {response}")

        table_id_by_name[table.name] = table_id
        table_response_by_name[table.name] = response

        if args.sleep:
            time.sleep(args.sleep)

    return table_id_by_name, table_response_by_name


def setup_linked_fields(
    tables: list[TableSpec],
    database_id: str,
    table_id_by_name: dict[str, str],
    option_keys: list[str],
    args: argparse.Namespace,
    headers: dict[str, str],
    logger: logging.Logger,
) -> dict[str, set[str]]:
    """Add or update linked fields for FK columns. Returns field_names_by_table."""
    field_names_by_table: dict[str, set[str]] = {}

    for table in tables:
        table_id = table_id_by_name[table.name]
        existing_fields: set[str] = set()
        field_meta_by_name: dict[str, dict[str, Any]] = {}

        fields = fetch_table_fields(args.base_url, headers, database_id, table_id, args.dry_run, logger)
        for field in fields:
            name = field.get("name")
            if name:
                existing_fields.add(name)
                field_meta_by_name[name] = field

        for col in table.schema:
            if not col.fk:
                continue
            ref_table, _ref_col = col.fk
            if ref_table not in table_id_by_name:
                logger.warning("Skipping linked field %s.%s: target table not found", table.name, col.name)
                continue

            # Look up using Title Case since API returns field names in Title Case
            title_name = snake_to_title(col.name)
            meta = field_meta_by_name.get(title_name)
            if meta:
                if meta.get("type") == SOFTR_LINKED_RECORD:
                    continue
                field_id = meta.get("id")
                add_or_update_linked_field(
                    args.base_url, headers, database_id, table_id, field_id, snake_to_title(col.name),
                    table_id_by_name[ref_table], option_keys, args.dry_run, logger, args.log_payloads,
                )
            else:
                field_id = add_linked_field(
                    args.base_url, headers, database_id, table_id, snake_to_title(col.name),
                    table_id_by_name[ref_table], option_keys, args.dry_run, logger, args.log_payloads,
                )
                if field_id:
                    existing_fields.add(col.name)

        field_names_by_table[table.name] = existing_fields

    return field_names_by_table


def create_table_records(
    table: TableSpec,
    database_id: str,
    table_id: str,
    table_response: dict[str, Any],
    table_id_by_name: dict[str, str],
    option_keys: list[str],
    records: list[dict[str, Any]],
    record_id_index: dict[str, dict[str, dict[Any, list[str]]]],
    record_ids_by_table: dict[str, list[str]],
    args: argparse.Namespace,
    headers: dict[str, str],
    logger: logging.Logger,
    rng: random.Random,
) -> set[str]:
    """Create records for a single table, handling missing fields. Returns field names."""
    # First try with allow_missing=True to see what's in the cached table_response
    field_id_by_name = build_field_id_map(
        table, table_response, args.base_url, headers, database_id, table_id,
        args.dry_run, logger, allow_missing=True,
    )

    expected_fields = {c.name for c in table.schema}
    missing_fields = sorted(expected_fields - set(field_id_by_name))

    if missing_fields:
        # Linked fields may have been added after table creation - refetch to find them
        logger.info("Fields possibly missing: %s. Refetching table fields.", ", ".join(missing_fields))
        fields = fetch_table_fields(args.base_url, headers, database_id, table_id, args.dry_run, logger)
        title_to_id: dict[str, str] = {}
        for field in fields:
            name = field.get("name")
            field_id = field.get("id")
            if name and field_id:
                title_to_id[name] = field_id
        for col in table.schema:
            if col.name in field_id_by_name:
                continue
            title_name = snake_to_title(col.name)
            if title_name in title_to_id:
                field_id_by_name[col.name] = title_to_id[title_name]

        # Recalculate what's still missing after refetch
        missing_fields = sorted(expected_fields - set(field_id_by_name))

    if missing_fields:
        logger.warning("Still missing fields after refetch: %s. Attempting to add.", ", ".join(missing_fields))
        # Fetch current fields to check for existing linked fields pointing to same target
        current_fields = fetch_table_fields(
            args.base_url, headers, database_id, table_id, args.dry_run, logger,
        )
        for col in table.schema:
            if col.name not in missing_fields:
                continue
            try:
                if col.fk:
                    ref_table, _ref_col = col.fk
                    if ref_table in table_id_by_name:
                        target_table_id = table_id_by_name[ref_table]
                        # Check if any existing LINKED_RECORD already points to the same target
                        reused = False
                        for f in current_fields:
                            if f.get("type") != SOFTR_LINKED_RECORD:
                                continue
                            opts = f.get("options") or {}
                            if any(opts.get(k) == target_table_id for k in option_keys):
                                fid = f.get("id")
                                if fid:
                                    field_id_by_name[col.name] = fid
                                    logger.info(
                                        "Reusing existing linked field '%s' (id=%s) for %s.%s",
                                        f.get("name"), fid, table.name, col.name,
                                    )
                                    reused = True
                                    break
                        if reused:
                            continue
                        add_or_update_linked_field(
                            args.base_url, headers, database_id, table_id, None, snake_to_title(col.name),
                            target_table_id, option_keys, args.dry_run, logger, args.log_payloads,
                        )
                        continue
                fallback_type = SOFTR_TYPE_MAP.get(col.col_type, SOFTR_SINGLE_LINE_TEXT)
                if col.col_type == "linked_record":
                    fallback_type = SOFTR_SINGLE_LINE_TEXT
                add_table_field(
                    args.base_url, headers, database_id, table_id, snake_to_title(col.name),
                    fallback_type, {}, args.dry_run, logger, args.log_payloads,
                )
            except (RuntimeError, requests.RequestException) as exc:
                logger.warning("Failed to add missing field %s.%s: %s", table.name, col.name, exc)

        field_id_by_name = build_field_id_map(
            table, table_response, args.base_url, headers, database_id, table_id, args.dry_run, logger,
        )

    fk_map = {c.name: c.fk for c in table.schema if c.fk}
    select_columns = {c.name for c in table.schema if c.col_type == "select"}
    record_ids = create_records(
        args.base_url, headers, database_id, table_id, table.name, field_id_by_name, records,
        args.dry_run, logger, args.log_payloads, args.sleep, args.records_endpoint_template,
        fk_map, record_id_index, record_ids_by_table, args.linked_record_mode, rng,
        select_columns,
    )
    record_id_index[table.name] = index_record_ids(table.name, records, record_ids)

    return set(field_id_by_name.keys())


def log_run_summary(
    logger: logging.Logger,
    total_time: float,
    llm_time: float,
    usage_totals: UsageDict,
    model: str,
) -> None:
    """Log run summary including timing and cost information."""
    logger.info("Run summary: total_time=%.2fs, llm_time=%.2fs", total_time, llm_time)
    logger.info(
        "LLM tokens: input=%d output=%d cache_write=%d cache_read=%d",
        usage_totals["input_tokens"],
        usage_totals["output_tokens"],
        usage_totals["cache_creation_input_tokens"],
        usage_totals["cache_read_input_tokens"],
    )

    rates = cost_rates_for_model(model)
    cost = compute_cost(usage_totals, rates)
    if cost:
        logger.info(
            "Estimated cost: $%.6f (input=$%.6f, output=$%.6f, cache_write=$%.6f, cache_read=$%.6f)",
            cost["total"], cost["input"], cost["output"], cost["cache_write"], cost["cache_read"],
        )
    else:
        logger.info("Estimated cost: unavailable (set ANTHROPIC_COST_*_PER_M env vars).")


def main() -> None:
    start_time = time.perf_counter()

    load_dotenv()
    args = parse_args()
    logger = setup_logging(args.log_level, args.log_file)

    api_key = ensure_env("SOFTR_API_KEY")
    description = read_description(args)
    if not description:
        raise SystemExit("Description is empty.")

    if not args.anthropic_api_key or not args.anthropic_base_url or not args.anthropic_model:
        raise SystemExit("ANTHROPIC_API_BASE, ANTHROPIC_API_KEY, and ANTHROPIC_MODEL are required.")

    # Initialize RNG and Faker
    rng = random.Random(args.seed)
    faker = Faker()
    if args.seed is not None:
        Faker.seed(args.seed)

    # Generate schema from LLM
    llm_result = generate_schema_from_llm(args, description, logger)
    tables = llm_result.tables

    # Set up HTTP client with connection pooling
    headers = {"Softr-Api-Key": api_key, "Content-Type": "application/json"}
    client = HttpClient(headers, args.dry_run, logger, args.log_payloads)

    try:
        # Get or create database
        database_id = get_or_create_database(args, description, client, logger)

        # Generate fake records
        records_by_table: dict[str, list[dict[str, Any]]] = {}
        pending_refs: list[tuple[str, int, str, str, bool]] = []
        for table in tables:
            records_by_table[table.name] = generate_records(table, faker, rng, pending_refs)
        resolve_refs(records_by_table, tables, pending_refs, rng)

        # Create tables
        table_id_by_name, table_response_by_name = create_all_tables(tables, database_id, args, client, logger)

        # Set up linked fields
        option_keys = parse_option_keys(args.linked_record_option_key, args.linked_record_option_keys)
        field_names_by_table = setup_linked_fields(
            tables, database_id, table_id_by_name, option_keys, args, headers, logger,
        )

        # Refetch table fields to capture linked fields + Softr auto-reciprocals
        if not args.dry_run:
            for table in tables:
                tid = table_id_by_name[table.name]
                fresh_fields = fetch_table_fields(
                    args.base_url, headers, database_id, tid, args.dry_run, logger,
                )
                if fresh_fields:
                    data = table_response_by_name[table.name].get("data", {})
                    data["fields"] = fresh_fields
                    table_response_by_name[table.name]["data"] = data

        # Create records in dependency order
        ordered_tables = topological_sort_tables(tables, logger)
        record_id_index: dict[str, dict[str, dict[Any, list[str]]]] = {}
        record_ids_by_table: dict[str, list[str]] = {}

        for table in ordered_tables:
            table_id = table_id_by_name[table.name]
            field_names_by_table[table.name] = create_table_records(
                table, database_id, table_id, table_response_by_name[table.name],
                table_id_by_name, option_keys, records_by_table[table.name],
                record_id_index, record_ids_by_table, args, headers, logger, rng,
            )
            if args.sleep:
                time.sleep(args.sleep)



    finally:
        client.close()

    # Log summary
    total_time = time.perf_counter() - start_time
    log_run_summary(logger, total_time, llm_result.llm_time, llm_result.usage_totals, args.anthropic_model)


if __name__ == "__main__":
    main()
