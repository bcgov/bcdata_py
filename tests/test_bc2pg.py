import os

import pytest
from psycopg import errors as pg_errors

import bcdata
from bcdata.bc2pg import _log_deprecation
from bcdata.database import Database

DB_URL = os.environ.get("BCDATA_TEST_DATABASE_URL")
DB_CONNECTION = Database(url=DB_URL)
AIRPORTS_PACKAGE = "bc-airports"
AIRPORTS_TABLE = "whse_imagery_and_base_maps.gsr_airports_svw"
TERRACE_QUERY = "AIRPORT_NAME='Terrace (Northwest Regional) Airport'"
VICTORIA_QUERY = "Victoria Harbour (Camel Point) Heliport"
ASSESSMENTS_TABLE = "whse_fish.pscis_assessment_svw"
TENURES_TABLE = "whse_tantalis.ta_crown_tenures_svw"
STREAMS_TABLE = "whse_basemapping.fwa_stream_networks_sp"


def test_bc2pg():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL)
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    # ensure the data is defaulting to multipart
    r = DB_CONNECTION.query(
        """
        SELECT ST_geometrytype(geom) from whse_imagery_and_base_maps.gsr_airports_svw limit 1
        """
    )
    assert r[0][0] == "ST_MultiPoint"
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_50kgrid():
    bcdata.bc2pg("whse_basemapping.dbm_mof_50k_grid", DB_URL)
    assert "whse_basemapping.dbm_mof_50k_grid" in DB_CONNECTION.tables
    DB_CONNECTION.execute("drop table " + "whse_basemapping.dbm_mof_50k_grid")


def test_bc2pg_count():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, count=10)
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query("select airport_name from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 10
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_bounds():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, bounds=[1188000, 377051, 1207437, 390361])
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query("select airport_name from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 8
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_bounds_count():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, bounds=[1188000, 377051, 1207437, 390361], count=6)
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query("select airport_name from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 6
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_table():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, table="testtable")
    assert "whse_imagery_and_base_maps.testtable" in DB_CONNECTION.tables
    DB_CONNECTION.execute("drop table whse_imagery_and_base_maps.testtable")


def test_bc2pg_schema():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, schema="testschema")
    assert "testschema.gsr_airports_svw" in DB_CONNECTION.tables
    DB_CONNECTION.execute("drop schema testschema cascade")


def test_bc2pg_geometry_type():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, count=10, geometry_type="POINT")
    r = DB_CONNECTION.query(
        """
        SELECT ST_geometrytype(geom) from whse_imagery_and_base_maps.gsr_airports_svw limit 1
        """
    )
    assert r[0][0] == "ST_Point"
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_geometry_type_mismatch():
    with pytest.raises(pg_errors.InvalidParameterValue):
        bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, count=10, geometry_type="LINESTRING")


def test_bc2pg_geometry_type_invalid():
    with pytest.raises(ValueError):
        bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, count=10, geometry_type="MULTIPOLYGONZ")


def test_bc2pg_primary_key_invalid():
    with pytest.raises(ValueError):
        # geometry_type is supplied to skip the live fetch bc2pg would otherwise
        # make to auto-detect it - irrelevant to the primary_key check under test
        bcdata.bc2pg(
            AIRPORTS_TABLE,
            DB_URL,
            count=10,
            primary_key="airport_primary_key",
            geometry_type="POINT",
        )


def test_bc2pg_z():
    bcdata.bc2pg(STREAMS_TABLE, DB_URL, query="WATERSHED_GROUP_CODE='VICT'")
    assert STREAMS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query(
        """
        SELECT ST_NDims(geom) from whse_basemapping.fwa_stream_networks_sp limit 1
        """
    )
    assert r[0][0] == 3
    DB_CONNECTION.execute("drop table " + STREAMS_TABLE)


def test_bc2pg_primary_key():
    bcdata.bc2pg(ASSESSMENTS_TABLE, DB_URL, primary_key="stream_crossing_id", count=100)
    assert ASSESSMENTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query(
        """
        SELECT a.attname FROM pg_index i
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = any(i.indkey)
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE relname = 'pscis_assessment_svw'
        AND nspname = 'whse_fish'
        AND indisprimary
        """
    )
    assert r[0][0] == "stream_crossing_id"
    DB_CONNECTION.execute("drop table " + ASSESSMENTS_TABLE)


def test_bc2pg_get_primary_keys():
    assert bcdata.primary_keys[ASSESSMENTS_TABLE] == "stream_crossing_id"


def test_bc2pg_primary_key_default():
    bcdata.bc2pg(ASSESSMENTS_TABLE, DB_URL, count=100)
    assert ASSESSMENTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query(
        """
        SELECT a.attname FROM pg_index i
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = any(i.indkey)
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE relname = 'pscis_assessment_svw'
        AND nspname = 'whse_fish'
        AND indisprimary
        """
    )
    assert r[0][0] == "stream_crossing_id"
    DB_CONNECTION.execute("drop table " + ASSESSMENTS_TABLE)


def test_bc2pg_filter():
    bcdata.bc2pg(
        AIRPORTS_TABLE,
        DB_URL,
        query="AIRPORT_NAME='Terrace (Northwest Regional) Airport'",
    )
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query("select airport_name from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 1
    assert r[0][0] == "Terrace (Northwest Regional) Airport"
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_schema_only():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, schema_only=True)
    assert AIRPORTS_TABLE in DB_CONNECTION.tables
    r = DB_CONNECTION.query("select * from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 0
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_append():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, schema_only=True)
    bcdata.bc2pg(
        AIRPORTS_TABLE,
        DB_URL,
        query="AIRPORT_NAME='Terrace (Northwest Regional) Airport'",
        append=True,
    )
    bcdata.bc2pg(
        AIRPORTS_TABLE,
        DB_URL,
        query="AIRPORT_NAME='Victoria International Airport'",
        append=True,
    )
    r = DB_CONNECTION.query("select * from whse_imagery_and_base_maps.gsr_airports_svw")
    assert len(r) == 2
    DB_CONNECTION.execute("drop table " + AIRPORTS_TABLE)


def test_bc2pg_append_to_other():
    bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, schema_only=True, table="arpt")
    bcdata.bc2pg(
        AIRPORTS_TABLE,
        DB_URL,
        table="arpt",
        query="AIRPORT_NAME='Terrace (Northwest Regional) Airport'",
        append=True,
    )
    bcdata.bc2pg(
        AIRPORTS_TABLE,
        DB_URL,
        table="arpt",
        query="AIRPORT_NAME='Victoria International Airport'",
        append=True,
    )
    r = DB_CONNECTION.query("select * from whse_imagery_and_base_maps.arpt")
    assert len(r) == 2
    DB_CONNECTION.execute("drop table whse_imagery_and_base_maps.arpt")


def test_bc2pg_copy_insert_date():
    # rows without geometry are loaded with to_sql; text dates must load into DATE columns
    # (a plain to_sql insert under psycopg 3 casts them to VARCHAR and fails)
    import pandas

    from bcdata.bc2pg import _copy_insert

    DB_CONNECTION.execute("drop table if exists public.bcdata_copy_test")
    DB_CONNECTION.execute("create table public.bcdata_copy_test (id numeric, d date, v varchar)")
    df = pandas.DataFrame({"id": [1.0, None], "d": ["2026-01-02", None], "v": ["a", None]})
    try:
        df.to_sql(
            "bcdata_copy_test",
            DB_CONNECTION.engine,
            if_exists="append",
            schema="public",
            index=False,
            method=_copy_insert,
        )
        r = DB_CONNECTION.query("select id, d::text, v from public.bcdata_copy_test order by id")
    finally:
        DB_CONNECTION.execute("drop table public.bcdata_copy_test")
    assert [tuple(row) for row in r] == [(1, "2026-01-02", "a"), (None, None, None)]


def test_bc2pg_deprecated(caplog):
    # the notice is logged (visible even though bcdata suppresses python warnings)
    # and raised as a DeprecationWarning, before anything else is done.
    # It is logged once per process, so reset that (earlier tests call bc2pg)
    _log_deprecation.cache_clear()
    for _ in range(2):
        with (
            pytest.warns(DeprecationWarning, match="bc2pg is deprecated"),
            pytest.raises(ValueError, match="not compatible"),
        ):
            bcdata.bc2pg(AIRPORTS_TABLE, DB_URL, schema_only=True, append=True)
    assert caplog.text.count("bc2pg is deprecated") == 1
    assert "postgresql.md" in caplog.text
