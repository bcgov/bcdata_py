import copy
import json
import logging
import os
import re
import sys

import click

import bcdata
from bcdata.bc2pg import DEPRECATION_ADVICE as BC2PG_DEPRECATION_ADVICE
from bcdata.database import Database

LOG_FORMAT = "%(asctime)s:%(levelname)s:%(name)s: %(message)s"

# inlined from cligj (unmaintained), as per
# https://github.com/rasterio/rasterio/pull/3364
verbose_opt = click.option("--verbose", "-v", count=True, help="Increase verbosity.")

quiet_opt = click.option("--quiet", "-q", count=True, help="Decrease verbosity.")

indent_opt = click.option(
    "--indent", type=int, default=None, help="Indentation level for JSON output"
)

compact_opt = click.option(
    "--compact/--not-compact", default=False, help="Use compact separators (',', ':')."
)


def configure_logging(verbosity):
    log_level = max(10, 30 - 10 * verbosity)
    logging.basicConfig(stream=sys.stderr, level=log_level, format=LOG_FORMAT)


def complete_dataset_names(ctx, param, incomplete):
    return [k for k in bcdata.list_tables() if k.startswith(incomplete)]


# bounds handling direct from rasterio
# https://github.com/mapbox/rasterio/blob/master/rasterio/rio/options.py
# https://github.com/mapbox/rasterio/blob/master/rasterio/rio/clip.py


def from_like_context(ctx, param, value):
    """Return the value for an option from the context if the option
    or `--all` is given, else return None."""
    if ctx.obj and ctx.obj.get("like") and (value == "like" or ctx.obj.get("all_like")):
        return ctx.obj["like"][param.name]
    else:
        return None


def bounds_handler(ctx, param, value):
    """Handle different forms of bounds."""
    retval = from_like_context(ctx, param, value)
    if retval is None and value is not None:
        try:
            value = value.strip(", []")
            retval = tuple(float(x) for x in re.split(r"[,\s]+", value))
        except ValueError:
            raise click.BadParameter(f"{value!r} is not a valid bounding box representation")
        if len(retval) != 4:
            raise click.BadParameter(f"{value!r} is not a valid bounding box representation")
        return retval
    else:  # pragma: no cover
        return retval


# tab completion object names not currently supported
# def complete_object_names(ctx, param, incomplete):
#    return [k for k in bcdata.list_tables() if k.startswith(incomplete.upper())]


bounds_opt = click.option(
    "--bounds",
    default=None,
    callback=bounds_handler,
    help='Bounds: "left bottom right top" or "[left, bottom, right, top]". Coordinates are BC Albers (default) or --bounds_crs',
)


def columns_handler(ctx, param, value):
    """Split a comma-separated list of column names (None: every column)"""
    if value is None:
        return None
    return [c.strip() for c in value.split(",") if c.strip()]


# no short flag: -c is --count
columns_opt = click.option(
    "--columns",
    default=None,
    callback=columns_handler,
    help="Comma-separated names of the columns to request (default all). The geometry "
    "is always included",
)


lowercase_opt = click.option(
    "--lowercase", "-l", is_flag=True, help="Write column/properties names as lowercase"
)


@click.group()
@click.version_option(version=bcdata.__version__, message="%(version)s")
def cli():
    pass


@cli.command()
@click.option("--refresh", "-r", is_flag=True, help="Refresh the cached list")
@click.option("--lowercase", "-l", is_flag=True, help="Print table names as lowercase")
def list(refresh, lowercase):
    """List DataBC layers available via WFS"""
    # This works too, but is much slower:
    # ogrinfo WFS:http://openmaps.gov.bc.ca/geo/ows?VERSION=1.1.0
    for table in bcdata.list_tables(refresh):
        click.echo(table.lower() if lowercase else table)


@cli.command()
@click.argument("dataset", type=click.STRING)
@indent_opt
# Options to pick out a single metadata item and print it as
# a string.
@click.option(
    "--count",
    "meta_member",
    flag_value="count",
    help="Print the count of features.",
)
@click.option(
    "--name",
    "meta_member",
    flag_value="name",
    help="Print the table name of the dateset.",
)
@click.option(
    "--description",
    "meta_member",
    flag_value="description",
    help="Print the description of the dateset.",
)
@click.option(
    "--primary-key",
    "meta_member",
    flag_value="primary_key",
    help="Print the primary key column of the dataset (empty if it has none).",
)
@click.option(
    "--lowercase",
    "-l",
    is_flag=True,
    help="Print the table name, primary key and column names as lowercase "
    "(as bcdata parquet and cat/dump --lowercase write them)",
)
@verbose_opt
@quiet_opt
def info(dataset, indent, meta_member, lowercase, verbose, quiet):
    """Print basic metadata about a DataBC WFS layer as JSON.

    Optionally print a single metadata item as a string.
    """
    verbosity = verbose - quiet
    configure_logging(verbosity)
    dataset = bcdata.validate_name(dataset)
    # a copy: the definition may be shared (eg cached by a caller), and is changed here
    info = copy.deepcopy(bcdata.get_table_definition(dataset))
    info["name"] = dataset
    info["count"] = bcdata.get_count(dataset)
    if lowercase:
        info["name"] = info["name"].lower()
        if info["primary_key"]:
            info["primary_key"] = info["primary_key"].lower()
        for column in info["schema"]:
            column["column_name"] = column["column_name"].lower()
    if meta_member:
        value = info[meta_member]
        # an empty line, not "None", for an item that has no value (eg no primary key)
        click.echo("" if value is None else value)
    else:
        click.echo(json.dumps(info, indent=indent))


@cli.command()
@click.argument("dataset", type=click.STRING)
@click.option(
    "--query",
    help="A valid CQL or ECQL query",
)
@click.option(
    "--count",
    "-c",
    default=None,
    type=int,
    help="Number of features to request and dump",
)
@bounds_opt
@click.option(
    "--bounds-crs",
    "--bounds_crs",
    help="CRS of provided bounds",
    default="EPSG:3005",
)
@click.option("--sortby", "-s", help="Name of sort field")
@columns_opt
@lowercase_opt
@click.option(
    "--promote-to-multi",
    "-m",
    help="Promote features to multipart",
    is_flag=True,
    default=False,
)
@click.option(
    "--typed",
    is_flag=True,
    help="Set property types from the table schema: dates as YYYY-MM-DD, whole numbers as integers",
)
@verbose_opt
@quiet_opt
def dump(
    dataset,
    query,
    count,
    bounds,
    bounds_crs,
    sortby,
    columns,
    lowercase,
    promote_to_multi,
    typed,
    verbose,
    quiet,
):
    """Write DataBC features to stdout as GeoJSON feature collection.

    \b
      $ bcdata dump whse_imagery_and_base_maps.gsr_airports_svw
      $ bcdata dump whse_imagery_and_base_maps.gsr_airports_svw --query "AIRPORT_NAME='Victoria Harbour (Shoal Point) Heliport'"
      $ bcdata dump whse_imagery_and_base_maps.gsr_airports_svw --bounds xmin ymin xmax ymax
      $ bcdata dump whse_imagery_and_base_maps.gsr_airports_svw --columns airport_name,locality
    """
    verbosity = verbose - quiet
    configure_logging(verbosity)
    table = bcdata.validate_name(dataset)
    data = bcdata.get_data(
        table,
        query=query,
        count=count,
        bounds=bounds,
        bounds_crs=bounds_crs,
        sortby=sortby,
        columns=columns,
        lowercase=lowercase,
        promote_to_multi=promote_to_multi,
        # if typed option is true, the data must be processed as_gdf prior to dumping
        as_gdf=typed,
    )
    if typed:
        # dates (datetime.date) are not JSON serializable, str() gives YYYY-MM-DD.
        # drop_id, as the GeoDataFrame index is only a row number
        click.echo(data.to_json(default=str, drop_id=True), nl=False)
    else:
        click.echo(json.dumps(data), nl=False)


@cli.command()
@click.argument("dataset", type=click.STRING)
@click.option(
    "--query",
    help="A valid CQL or ECQL query",
)
@click.option(
    "--count",
    "-c",
    default=None,
    type=int,
    help="Number of features to request and dump",
)
@bounds_opt
@click.option(
    "--bounds-crs",
    "--bounds_crs",
    help="CRS of provided bounds",
    default="EPSG:3005",
)
@indent_opt
@compact_opt
@click.option("--sortby", "-s", help="Name of sort field")
@columns_opt
@lowercase_opt
@click.option(
    "--promote-to-multi",
    "-m",
    help="Promote features to multipart",
    is_flag=True,
    default=False,
)
@click.option(
    "--typed",
    is_flag=True,
    help="Set property types from the table schema: dates as YYYY-MM-DD. Numbers are "
    "written as DataBC sends them",
)
@verbose_opt
@quiet_opt
def cat(
    dataset,
    query,
    count,
    bounds,
    bounds_crs,
    indent,
    compact,
    sortby,
    columns,
    lowercase,
    promote_to_multi,
    typed,
    verbose,
    quiet,
):
    """Write DataBC features to stdout as GeoJSON feature objects."""
    # Note --typed does not attempt to cast integers (because cat
    # runs per page and the full dataset has to be in memory to
    # inspect integer columns correctly)
    verbosity = verbose - quiet
    configure_logging(verbosity)
    dump_kwds = {"sort_keys": True}
    if sortby:
        sortby = sortby.upper()
    if indent:
        dump_kwds["indent"] = indent
    if compact:
        dump_kwds["separators"] = (",", ":")
    table = bcdata.validate_name(dataset)
    WFS = bcdata.wfs.BCWFS()
    if typed:
        column_types = bcdata.wfs.Columns(WFS.get_schema(table, columns), lowercase=lowercase)
    for url in WFS.define_requests(
        table,
        query=query,
        count=count,
        bounds=bounds,
        bounds_crs=bounds_crs,
        sortby=sortby,
        columns=columns,
    ):
        featurecollection = WFS.request_features(
            url=url,
            # with --typed, column_types names the properties (lowercased if asked for)
            lowercase=lowercase and not typed,
            promote_to_multi=promote_to_multi,
        )
        for feat in featurecollection["features"]:
            if typed:
                feat["properties"] = column_types.json_properties(feat["properties"])
            click.echo(json.dumps(feat, **dump_kwds))


@cli.command()
@click.argument("dataset", type=click.STRING, shell_complete=complete_dataset_names)
@click.option(
    "--out",
    "-o",
    "out_path",
    help="Output path or URI (eg s3://bucket/key.parquet). Defaults to <object_name>.parquet",
)
@click.option(
    "--query",
    help="A valid CQL or ECQL query",
)
@click.option(
    "--count",
    "-c",
    default=None,
    type=int,
    help="Number of features to request",
)
@bounds_opt
@click.option(
    "--bounds-crs",
    "--bounds_crs",
    help="CRS of provided bounds",
    default="EPSG:3005",
)
@click.option("--sortby", "-s", help="Name of sort field (defaults to the table's sort key)")
@columns_opt
@click.option(
    "--row-group-size",
    default=50000,
    type=click.IntRange(min=1),
    show_default=True,
    help="Maximum rows per parquet row group",
)
@click.option(
    "--no-check",
    is_flag=True,
    help="Write even if the download fails consistency checks (feature count, "
    "duplicate primary keys)",
)
@verbose_opt
@quiet_opt
def parquet(
    dataset,
    out_path,
    query,
    count,
    bounds,
    bounds_crs,
    sortby,
    columns,
    row_group_size,
    no_check,
    verbose,
    quiet,
):
    """Write DataBC features to a GeoParquet 2.0 file.

    \b
      $ bcdata parquet whse_imagery_and_base_maps.gsr_airports_svw
      $ bcdata parquet whse_imagery_and_base_maps.gsr_airports_svw -o s3://my-bucket/airports.parquet

    Features are spatially sorted (Hilbert curve) and geometries are stored in
    BC Albers using the native Parquet GEOMETRY type, with GeoParquet metadata.
    Column names are written as lowercase. Files are zstd compressed (level 15).

    The download is checked before writing: if the number of features received
    differs from the WFS count, or the primary key has duplicates, nothing is
    written and the command fails.
    """
    verbosity = verbose - quiet
    configure_logging(verbosity)
    try:
        bcdata.to_parquet(
            dataset,
            out_path=out_path,
            query=query,
            bounds=bounds,
            bounds_crs=bounds_crs,
            count=count,
            sortby=sortby,
            columns=columns,
            row_group_size=row_group_size,
            check=not no_check,
        )
    except bcdata.parquet.DownloadCheckError as e:
        # an expected outcome (eg source edited during download), not a crash
        raise click.ClickException(str(e)) from e


@cli.command(deprecated=BC2PG_DEPRECATION_ADVICE)
@click.argument("dataset", type=click.STRING, shell_complete=complete_dataset_names)
@click.option(
    "--db_url",
    "-db",
    help="Target database url, defaults to $DATABASE_URL environment variable if set",
    default=os.environ.get("DATABASE_URL"),
)
@click.option("--table", help="Destination table name")
@click.option("--schema", help="Destination schema name")
@click.option("--geometry_type", help="Spatial type of geometry column")
@click.option(
    "--query",
    help="A valid CQL or ECQL query",
)
@bounds_opt
@click.option(
    "--bounds-crs",
    "--bounds_crs",
    help="CRS of provided bounds",
    default="EPSG:3005",
)
@click.option(
    "--count",
    "-c",
    default=None,
    type=int,
    help="Total number of features to load",
)
@click.option("--primary_key", "-k", default=None, help="Primary key of dataset")
@click.option("--sortby", "-s", help="Name of sort field")
@click.option(
    "-e",
    "--schema_only",
    is_flag=True,
    help="Create empty table from catalogue schema",
)
@click.option(
    "--append",
    "-a",
    is_flag=True,
    help="Append to existing table",
)
@click.option(
    "--refresh",
    "-r",
    is_flag=True,
    help="Truncate from existing table before load",
)
@click.option(
    "--no_timestamp",
    "-t",
    is_flag=True,
    help="Do not log download to bcdata.log",
)
@verbose_opt
@quiet_opt
def bc2pg(
    dataset,
    db_url,
    table,
    schema,
    geometry_type,
    query,
    bounds,
    bounds_crs,
    count,
    primary_key,
    sortby,
    no_timestamp,
    schema_only,
    append,
    refresh,
    verbose,
    quiet,
):
    """Load a DataBC WFS layer to a postgres db"""
    # (no example in the docstring: click appends the deprecation notice to its last
    # paragraph, which would join an example line)
    # for this command, default to INFO level logging
    verbosity = verbose - quiet
    log_level = max(10, 20 - 10 * verbosity)
    logging.basicConfig(stream=sys.stderr, level=log_level, format=LOG_FORMAT)
    log = logging.getLogger(__name__)
    if no_timestamp:
        timestamp = False
    else:
        timestamp = True
    if refresh and append:
        raise ValueError("Options append and refresh are not compatible")
    if refresh and (schema == "bcdata"):
        raise ValueError("Refreshing tables in bcdata schema is not supported, use another schema")
    elif refresh and schema:
        schema_target = schema
    elif refresh and not schema:
        schema_target, table = bcdata.validate_name(dataset).lower().split(".")
    if refresh:
        db = Database(db_url)
        schema = "bcdata"
        if not table:
            table = bcdata.validate_name(dataset).lower().split(".")[1]
        if schema_target + "." + table not in db.tables:
            raise ValueError(f"Cannot refresh, {schema_target}.{table} not found in database")
    out_table = bcdata.bc2pg(
        dataset,
        db_url,
        table=table,
        schema=schema,
        query=query,
        bounds=bounds,
        bounds_crs=bounds_crs,
        geometry_type=geometry_type,
        count=count,
        primary_key=primary_key,
        sortby=sortby,
        timestamp=timestamp,
        schema_only=schema_only,
        append=append,
        refresh=refresh,
    )

    # if refreshing, flush from temp bcdata schema to target schema
    if refresh:
        db = Database(db_url)
        _, table = out_table.split(".")
        db.refresh(schema_target, table)
        out_table = schema_target + "." + table
        if timestamp:
            db.log(schema_target, table)

    # do not notify of data load completion when no data load has occurred
    if not schema_only:
        log.info(f"Load of {dataset} to {out_table} in {db_url} complete")
