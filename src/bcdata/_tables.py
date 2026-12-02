"""Load the table metadata file"""

import tomllib
from importlib.resources import files

# fields a table entry may have - see the comments at the top of table_metadata.toml
FIELDS = {"primary_key", "sort_key", "bcdc_object_name"}


def key_columns(primary_key):
    """The columns of a primary key: [] for none, one column, or a composite key's list"""
    if not primary_key:
        return []
    if isinstance(primary_key, str):
        return [primary_key]
    return list(primary_key)


def _check_name(table, field, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{table}: {field} must be a non-empty string, got {value!r}")
    # consumers such as bc2pg compare values to lowercased names
    if value != value.lower():
        raise ValueError(f"{table}: {field} must be lowercase: {value}")


def load_table_metadata(text=None):
    """Parse and validate table metadata, returning {lowercase table name: {field: value}}.

    Reads the bundled table_metadata.toml unless toml text is provided.
    """
    if text is None:
        text = files("bcdata").joinpath("table_metadata.toml").read_text(encoding="utf-8")
    tables = tomllib.loads(text)
    for table, fields in tables.items():
        if table != table.lower():
            raise ValueError(f"Table names in table metadata must be lowercase: {table}")
        if not isinstance(fields, dict):
            # a malformed data file, reported like every other metadata error
            raise ValueError(  # noqa: TRY004
                f'Table metadata for {table} must be a table of fields, eg ["{table}"]'
            )
        unknown = set(fields) - FIELDS
        if unknown:
            raise ValueError(f"Unknown field(s) for {table} in table metadata: {sorted(unknown)}")
        for field, value in fields.items():
            # a primary key may be composite: a list of two or more columns
            if field == "primary_key" and isinstance(value, list):
                if len(value) < 2:
                    raise ValueError(
                        f"{table}: a primary_key list needs two or more columns, "
                        f"use a string for one: {value!r}"
                    )
                for column in value:
                    _check_name(table, field, column)
                if len(set(value)) != len(value):
                    raise ValueError(f"{table}: primary_key has duplicate columns: {value}")
            else:
                _check_name(table, field, value)
        if "sort_key" in fields and fields.get("sort_key") == fields.get("primary_key"):
            raise ValueError(
                f"{table}: sort_key and primary_key are the same column, use primary_key only"
            )
    return tables
