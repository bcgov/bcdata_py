import functools
import logging
import warnings

import numpy
from psycopg import sql
from shapely.geometry.linestring import LineString
from shapely.geometry.multilinestring import MultiLineString
from shapely.geometry.multipoint import MultiPoint
from shapely.geometry.multipolygon import MultiPolygon
from shapely.geometry.point import Point
from shapely.geometry.polygon import Polygon

import bcdata
from bcdata.database import Database
from bcdata.wfs import BCWFS

log = logging.getLogger(__name__)

# what to use instead of bc2pg - also shown by the CLI's help (see cli.py)
# the URL is printed by installed versions: keep postgresql.md at this path on main
DEPRECATION_ADVICE = (
    "Load data to PostgreSQL with ogr2ogr instead - see "
    "https://github.com/bcgov/bcdata_py/blob/main/postgresql.md"
)
DEPRECATION_MESSAGE = (
    f"bc2pg is deprecated and will be removed in a future release. {DEPRECATION_ADVICE}"
)


@functools.cache
def _log_deprecation():
    """Log the deprecation notice, once per process (not once per table loaded)"""
    log.warning(DEPRECATION_MESSAGE)


SUPPORTED_TYPES = [
    "POINT",
    "POINTZ",
    "MULTIPOINT",
    "MULTIPOINTZ",
    "LINESTRING",
    "LINESTRINGZ",
    "MULTILINESTRING",
    "MULTILINESTRINGZ",
    "POLYGON",
    "MULTIPOLYGON",
]


def _copy_insert(table, conn, keys, data_iter):
    """pandas.to_sql insert method that loads rows with COPY.

    Matches how geopandas.to_postgis loads rows, so postgres parses text values
    (e.g. dates) into the column types. A plain to_sql insert under psycopg 3
    casts object columns to VARCHAR and fails on DATE columns.
    """
    target = (
        sql.Identifier(table.schema, table.name) if table.schema else sql.Identifier(table.name)
    )
    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN").format(
        target, sql.SQL(", ").join(sql.Identifier(k) for k in keys)
    )
    with conn.connection.cursor() as cur, cur.copy(copy_sql) as copy:
        for row in data_iter:
            copy.write_row(row)


def bc2pg(
    dataset,
    db_url,
    table=None,
    schema=None,
    geometry_type=None,
    query=None,
    bounds=None,
    bounds_crs="EPSG:3005",
    count=None,
    sortby=None,
    primary_key=None,
    timestamp=True,
    schema_only=False,
    append=False,
    refresh=False,
):
    """Request table definition from bcdc and replicate in postgres

    Deprecated, see https://github.com/bcgov/bcdata_py/blob/main/postgresql.md
    """
    # log the notice so it is visible (bcdata suppresses python warnings on import),
    # and also raise a DeprecationWarning for tools that look for one
    _log_deprecation()
    warnings.warn(DEPRECATION_MESSAGE, DeprecationWarning, stacklevel=2)
    if schema_only and append:
        raise ValueError("Options schema_only and append are not compatible")

    dataset = bcdata.validate_name(dataset)
    schema_name, table_name = dataset.lower().split(".")
    if schema:
        schema_name = schema.lower()
    if table:
        table_name = table.lower()

    # take note if geometry type is specified as option
    geometry_type_opt = geometry_type

    # do not promote to multi if singlepart specified,
    # otherwise default to always promoting to multipart in case mixed types are returned
    if geometry_type_opt and geometry_type_opt.upper() in ["POINT", "LINE", "POLYGON"]:
        promote_to_multi = False
    else:
        promote_to_multi = True

    # connect to target db
    db = Database(db_url)

    # create wfs service interface instance
    WFS = BCWFS()

    # define requests
    urls = WFS.define_requests(
        dataset, query=query, bounds=bounds, bounds_crs=bounds_crs, count=count, sortby=sortby
    )

    df = None  # just for tracking if first download is done by geometry type check

    # if appending, get column names from db, make sure table exists
    if append:
        if schema_name + "." + table_name not in db.tables:
            raise ValueError(f"{schema_name}.{table_name} does not exist")
        column_names = db.get_columns(schema_name, table_name)

    # if not appending, define and create table
    if not append:
        # get info about the table from catalogue
        table_definition = bcdata.get_table_definition(dataset)

        if not table_definition["schema"]:
            raise ValueError("Cannot create table, schema details not found via bcdc api")

        # if geometry type is not provided, determine type by making the first request
        if not geometry_type:
            df = WFS.request_features(url=urls[0], as_gdf=True, lowercase=True)
            geometry_type = df.geom_type.unique()[0]  # keep only the first type
            if numpy.any(df.has_z.unique()[0]):  # geopandas does not include Z in geom_type string
                geometry_type = geometry_type + "Z"

        # if geometry type is still not populated try the last request
        # (in case all entrys with geom are near the bottom)
        if not geometry_type and urls[-1] != urls[0]:
            df_temp = WFS.request_features(
                url=urls[-1],
                as_gdf=True,
                lowercase=True,
                silent=True,
            )
            geometry_type = df_temp.geom_type.unique()[0]  # keep only the first type
            if numpy.any(
                df_temp.has_z.unique()[0]
            ):  # geopandas does not include Z in geom_type string
                geometry_type = geometry_type + "Z"
            # drop the last request dataframe to free up memory
            del df_temp

        # ensure geom type is valid
        geometry_type = geometry_type.upper()
        if geometry_type not in SUPPORTED_TYPES:
            raise ValueError(f"Geometry type {geometry_type} is not supported")

        # if primary key is not supplied, use default (if present in list)
        if not primary_key and dataset.lower() in bcdata.primary_keys:
            primary_key = bcdata.primary_keys[dataset.lower()]
            # bc2pg (deprecated) creates single column primary keys only
            if not isinstance(primary_key, str):
                log.warning(
                    f"{dataset} has a composite primary key {primary_key}, which bc2pg does "
                    "not support: loading without a primary key"
                )
                primary_key = None

        # fail if specified primary key is not in the table
        if primary_key and primary_key.upper() not in [
            c["column_name"].upper() for c in table_definition["schema"]
        ]:
            raise ValueError(
                f"Column {primary_key} specified as primary_key does not exist in source"
            )

        # build the table definition and create table
        table = db.define_table(
            schema_name,
            table_name,
            table_definition["schema"],
            geometry_type,
            promote_to_multi,
            table_definition["comments"],
            primary_key,
        )
        column_names = [c.name for c in table.columns]

    # check if column provided in sortby option is present in dataset
    if sortby and sortby.lower() not in column_names:
        raise ValueError(f"Specified sortby column {sortby} is not present in {dataset}")

    # load the data
    if not schema_only:
        # loop through the requests
        for n, url in enumerate(urls):
            # if first url not downloaded above when checking geom type, do now
            if df is None:
                df = WFS.request_features(url=url, as_gdf=True, lowercase=True)
            # tidy the resulting dataframe
            df = df.rename_geometry("geom")
            # lowercasify
            df.columns = df.columns.str.lower()
            # retain only columns matched in table definition
            df = df[column_names]
            # extract features with no geometry
            df_nulls = df[df["geom"].isna()]
            # keep this df for loading with pandas
            df_nulls = df_nulls.drop(columns=["geom"])
            # remove rows with null geometry from geodataframe
            df = df[df["geom"].notna()]
            # promote to multipart
            if promote_to_multi:
                df["geom"] = [
                    MultiPoint([feature]) if isinstance(feature, Point) else feature
                    for feature in df["geom"]
                ]
                df["geom"] = [
                    MultiLineString([feature]) if isinstance(feature, LineString) else feature
                    for feature in df["geom"]
                ]
                df["geom"] = [
                    MultiPolygon([feature]) if isinstance(feature, Polygon) else feature
                    for feature in df["geom"]
                ]

            # run the load in two parts, one with geoms, one with no geoms
            log.info(f"Writing {dataset} to database as {schema_name}.{table_name}")
            df.to_postgis(table_name, db.engine, if_exists="append", schema=schema_name)
            df_nulls.to_sql(
                table_name,
                db.engine,
                if_exists="append",
                schema=schema_name,
                index=False,
                method=_copy_insert,
            )
            df = None

        # once load complete, note date/time of load completion in bcdata.log
        # do not log refreshes here, they called by cli once loaded to target table
        if timestamp and not refresh:
            db.log(schema_name, table_name)

    return schema_name + "." + table_name
