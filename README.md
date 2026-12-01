# bcdata 

[![Actions Status](https://github.com/smnorris/bcdata/actions/workflows/tests.yml/badge.svg)](https://github.com/smnorris/bcdata/actions?query=workflow%3Atests)
[![pypi](https://img.shields.io/pypi/v/bcdata.svg)](https://pypi.python.org/pypi/bcdata/)

Python and command line tools for quick access to DataBC geo-data available via WFS.

There is a [wealth of British Columbia geographic information available as open
data](https://catalogue.data.gov.bc.ca/dataset?download_audience=Public),
but most sources are available only via WFS - and the syntax to download WFS data via `ogr2ogr` and/or `curl/wget` can be awkward.

This tool attempts to simplify downloads of BC geographic data and smoothly integrate with PostGIS and Python GIS tools like `geopandas` and `fiona`. The tool only accesses geographic data [avialable via WFS](https://bcgov.github.io/data-publication/pages/tips_tricks_webservices.html) - for other BC open data, download the files directly with `requests` / `curl` / `ogr2ogr` / etc (or the [bcdata R package](https://github.com/bcgov/bcdata)).


If downloads are failing, consult the [BCGov Data Systems and Services status monitor](https://catalogue-status.data.gov.bc.ca) - this tool depends on BC Open Geospatial Web Services API at [openmaps.gov.bc.ca](https://openmaps.gov.bc.ca/geo/pub/ows?service=WFS&request=Getcapabilities) and the [BC Data Catalogue API](https://catalogue.data.gov.bc.ca/dataset/bc-data-catalogue-api).

**Disclaimer**  
*Data are generally licensed as [OGL-BC](http://www2.gov.bc.ca/gov/content/governments/about-the-bc-government/databc/open-data/open-government-license-bc), but it is the user's responsibility to check the licensing for any downloads.*

## Installation and dependencies

Install with `pip`:

    $ pip install bcdata

Note that `bcdata` requires `gdal` to already be installed to a known location.
If this is not the case on your system, the [GeoPandas guide](https://geopandas.org/en/stable/getting_started/install.html) is useful for setting up a stand alone environment with `conda`.

## Configuration

### Default PostgreSQL database

The default target database connection (used by `bc2pg`, which is [deprecated](https://github.com/bcgov/bcdata_py/issues/270)) can be set via the `DATABASE_URL` environment variable (the password parameter should not be required if using a [.pgpass file](https://www.postgresql.org/docs/current/libpq-pgpass.html))

Linux/Mac: `export DATABASE_URL=postgresql://{username}:{password}@{hostname}:{port}/{database}`

Windows:   `SET DATABASE_URL=postgresql://{username}:{password}@{hostname}:{port}/{database}`


### Layer list cache

To reduce the volume of requests, the list of layers available via WFS (the WFS GetCapabilities response) is cached locally.
Layer schemas are not cached, they are requested once each time bcdata runs.
Location of the cache defaults to `~/.bcdata` but can be modified by setting the `BCDATA_CACHE` environment variable:

`export BCDATA_CACHE=/path/to/bcdata_cache`

The cache will automatically refresh after 30 days - force a cache refresh by deleting the files in the cache or the entire cache folder.

## Usage

Typical usage will involve a manual search of the [DataBC Catalogue](https://catalogue.data.gov.bc.ca/dataset?download_audience=Public) to find a layer of interest. Once a dataset of interest is found, note the key with which to retreive it. This can be either the `id`/`package name` (the last portion of the url) or the `Object Name` (Under `Object Description`).

For example, for [BC Airports]( https://catalogue.data.gov.bc.ca/dataset/bc-airports), either of these keys will work:

- id/package name: `bc-airports`
- object name: `WHSE_IMAGERY_AND_BASE_MAPS.GSR_AIRPORTS_SVW`

Note that some packages [may have more than one layer](https://catalogue.data.gov.bc.ca/dataset/forest-development-units) - if you request a package like this, `bcdata` will prompt you with a list of valid object/table names to use instead of the package name.


### Python module

```python
import bcdata

# get a feature as geojson
geojson = bcdata.get_data(
    'bc-airports',
    query="AIRPORT_NAME='Terrace (Northwest Regional) Airport'"
)
geojson
{'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'id': 'WHSE_IMAGERY_AND_BASE_MAPS.GSR_AIRPORTS_SVW.fid-f0cdbe4_16811fe142b_-6f34', 'geometry': {'type': 'Point', ...

# optionally, load data as a geopandas GeoDataFrame. Column types are set from the
# table schema, as for GeoParquet output: integers are pandas' nullable Int64 (they
# stay integers when there are nulls) and dates are datetime.date values
gdf = bcdata.get_data(
    'bc-airports',
    query="AIRPORT_NAME='Terrace (Northwest Regional) Airport'",
    as_gdf=True
)
gdf.head()
AERODROME_STATUS AIRCRAFT_ACCESS_IND                          AIRPORT_NAME                ...                TC_LID_CODE WEBSITE_URL                          geometry
0        Certified                   Y  Terrace (Northwest Regional) Airport                ...                       None        None  POINT (-128.5783333 54.46861111)
```

### CLI
Commands available via the bcdata command line interface are documented with the --help option

```

$ bcdata --help

Usage: bcdata [OPTIONS] COMMAND [ARGS]...

Options:
  --version  Show the version and exit.
  --help     Show this message and exit.

Commands:
  bc2pg    Load a DataBC WFS layer to a postgres db (DEPRECATED: Load data to
           PostgreSQL with ogr2ogr instead (eg from bcdata cat, or from
           GeoParquet files written by bcdata parquet) - see
           https://github.com/bcgov/bcdata_py/issues/270)
  cat      Write DataBC features to stdout as GeoJSON feature objects.
  dump     Write DataBC features to stdout as GeoJSON feature collection.
  info     Print basic metadata about a DataBC WFS layer as JSON.
  list     List DataBC layers available via WFS
  parquet  Write DataBC features to a GeoParquet 2.0 file.
```

#### bc2pg

```
$ bcdata bc2pg --help

Usage: bcdata bc2pg [OPTIONS] DATASET

  Load a DataBC WFS layer to a postgres db (DEPRECATED: Load data to
  PostgreSQL with ogr2ogr instead (eg from bcdata cat, or from GeoParquet
  files written by bcdata parquet) - see
  https://github.com/bcgov/bcdata_py/issues/270)

Options:
  -db, --db_url TEXT              Target database url, defaults to
                                  $DATABASE_URL environment variable if set
  --table TEXT                    Destination table name
  --schema TEXT                   Destination schema name
  --geometry_type TEXT            Spatial type of geometry column
  --query TEXT                    A valid CQL or ECQL query
  --bounds TEXT                   Bounds: "left bottom right top" or "[left,
                                  bottom, right, top]". Coordinates are BC
                                  Albers (default) or --bounds_crs
  --bounds-crs, --bounds_crs TEXT
                                  CRS of provided bounds
  -c, --count INTEGER             Total number of features to load
  -k, --primary_key TEXT          Primary key of dataset
  -s, --sortby TEXT               Name of sort field
  -e, --schema_only               Create empty table from catalogue schema
  -a, --append                    Append to existing table
  -r, --refresh                   Truncate from existing table before load
  -t, --no_timestamp              Do not log download to bcdata.log
  -v, --verbose                   Increase verbosity.
  -q, --quiet                     Decrease verbosity.
  --help                          Show this message and exit.
```

#### cat

```
$ bcdata cat --help

Usage: bcdata cat [OPTIONS] DATASET

  Write DataBC features to stdout as GeoJSON feature objects.

Options:
  --query TEXT                    A valid CQL or ECQL query
  -c, --count INTEGER             Number of features to request and dump
  --bounds TEXT                   Bounds: "left bottom right top" or "[left,
                                  bottom, right, top]". Coordinates are BC
                                  Albers (default) or --bounds_crs
  --bounds-crs, --bounds_crs TEXT
                                  CRS of provided bounds
  --indent INTEGER                Indentation level for JSON output
  --compact / --not-compact       Use compact separators (',', ':').
  -s, --sortby TEXT               Name of sort field
  -l, --lowercase                 Write column/properties names as lowercase
  -m, --promote-to-multi          Promote features to multipart
  --typed                         Set property types from the table schema:
                                  dates as YYYY-MM-DD. Numbers are written as
                                  DataBC sends them
  -v, --verbose                   Increase verbosity.
  -q, --quiet                     Decrease verbosity.
  --help                          Show this message and exit.
```

#### dump 

```
$ bcdata dump --help

Usage: bcdata dump [OPTIONS] DATASET

  Write DataBC features to stdout as GeoJSON feature collection.

    $ bcdata dump bc-airports
    $ bcdata dump bc-airports --query "AIRPORT_NAME='Victoria Harbour (Shoal Point) Heliport'"
    $ bcdata dump bc-airports --bounds xmin ymin xmax ymax

  It can also be combined to read bounds of a feature dataset using Fiona:

    $ bcdata dump bc-airports --bounds $(fio info aoi.shp --bounds)

Options:
  --query TEXT                    A valid CQL or ECQL query
  -c, --count INTEGER             Number of features to request and dump
  --bounds TEXT                   Bounds: "left bottom right top" or "[left,
                                  bottom, right, top]". Coordinates are BC
                                  Albers (default) or --bounds_crs
  --bounds-crs, --bounds_crs TEXT
                                  CRS of provided bounds
  -s, --sortby TEXT               Name of sort field
  -l, --lowercase                 Write column/properties names as lowercase
  -m, --promote-to-multi          Promote features to multipart
  --typed                         Set property types from the table schema:
                                  dates as YYYY-MM-DD, whole numbers as
                                  integers
  -v, --verbose                   Increase verbosity.
  -q, --quiet                     Decrease verbosity.
  --help                          Show this message and exit.
```

#### info

```
$ bcdata info --help

Usage: bcdata info [OPTIONS] DATASET

  Print basic metadata about a DataBC WFS layer as JSON.

  Optionally print a single metadata item as a string.

Options:
  --indent INTEGER  Indentation level for JSON output
  --count           Print the count of features.
  --name            Print the table name of the dateset.
  --description     Print the description of the dateset.
  --primary-key     Print the primary key column of the dataset (empty if it
                    has none).
  -l, --lowercase   Print the table name, primary key and column names as
                    lowercase (as bcdata parquet and cat/dump --lowercase
                    write them)
  -v, --verbose     Increase verbosity.
  -q, --quiet       Decrease verbosity.
  --help            Show this message and exit.
```

#### list

```
$ bcdata list --help

Usage: bcdata list [OPTIONS]

  List DataBC layers available via WFS

Options:
  -r, --refresh    Refresh the cached list
  -l, --lowercase  Print table names as lowercase
  --help           Show this message and exit.
```

#### parquet

```
$ bcdata parquet --help

Usage: bcdata parquet [OPTIONS] DATASET

  Write DataBC features to a GeoParquet 2.0 file.

    $ bcdata parquet bc-airports
    $ bcdata parquet bc-airports -o s3://my-bucket/airports.parquet

  Features are spatially sorted (Hilbert curve) and geometries are stored in
  BC Albers using the native Parquet GEOMETRY type, with GeoParquet metadata.
  Column names are written as lowercase. Files are zstd compressed (level 15).

  The download is checked before writing: if the number of features received
  differs from the WFS count, or the primary key has duplicates, nothing is
  written and the command fails.

Options:
  -o, --out TEXT                  Output path or URI (eg
                                  s3://bucket/key.parquet). Defaults to
                                  <object_name>.parquet
  --query TEXT                    A valid CQL or ECQL query
  -c, --count INTEGER             Number of features to request
  --bounds TEXT                   Bounds: "left bottom right top" or "[left,
                                  bottom, right, top]". Coordinates are BC
                                  Albers (default) or --bounds_crs
  --bounds-crs, --bounds_crs TEXT
                                  CRS of provided bounds
  -s, --sortby TEXT               Name of sort field (defaults to the table's
                                  sort key)
  --row-group-size INTEGER RANGE  Maximum rows per parquet row group
                                  [default: 50000; x>=1]
  --no-check                      Write even if the download fails consistency
                                  checks (feature count, duplicate primary
                                  keys)
  -v, --verbose                   Increase verbosity.
  -q, --quiet                     Decrease verbosity.
  --help                          Show this message and exit.
```

#### CLI notes

Note that `bc2pg` creates `bcdata.log` and logs the most recent download date for each table downloaded.
Disable with the switch `--no_timestamp` if you do not wish to create this table.

Example of a record in `bcdata.log`:

```
mydb=# select * from bcdata.log;
                 table_name                  |        latest_download
---------------------------------------------+-------------------------------
 whse_imagery_and_base_maps.gsr_airports_svw | 2021-02-17 11:50:34.044481-08
```


#### CLI examples

Search the data listing for airports:

      $ bcdata list | grep AIRPORTS
      WHSE_IMAGERY_AND_BASE_MAPS.GSR_AIRPORTS_SVW

Describe a dataset. Note that if we know the id of a dataset, we can use that rather than the object name:

    $ bcdata info bc-airports --indent 2
    {
      "name": "WHSE_IMAGERY_AND_BASE_MAPS.GSR_AIRPORTS_SVW",
      "count": 455,
      "schema": {
        "properties": {
          "CUSTODIAN_ORG_DESCRIPTION": "string",
          "BUSINESS_CATEGORY_CLASS": "string",
          "BUSINESS_CATEGORY_DESCRIPTION": "string",
          "OCCUPANT_TYPE_DESCRIPTION": "string",
          ...etc...
        },
        "geometry": "GeometryCollection",
        "geometry_column": "SHAPE"
      }
    }

The JSON output can be manipulated with [jq](https://stedolan.github.io/jq/). For example, to show only the fields available in the dataset:

    $ bcdata info bc-airports | jq '.schema'
    {
      "CUSTODIAN_ORG_DESCRIPTION": "string",
      "BUSINESS_CATEGORY_CLASS": "string",
      "BUSINESS_CATEGORY_DESCRIPTION": "string",
      "OCCUPANT_TYPE_DESCRIPTION": "string",
      etc...
    }

Dump data as supplied by server (BC Albers):

    $ bcdata dump bc-airports > bc-airports.geojson

Dump data to geojson that conforms to [RFC7946](https://tools.ietf.org/html/rfc7946#section-4)):

    $ bcdata dump bc-airports | \
        ogr2ogr -f GeoJSON -lco RFC7946=YES /vsistdout/ /vsistdin/ > bc-airports-4326.geojson

Dump to Parquet on S3:

    $ bcdata dump bc-airports | \
        ogr2ogr -f Parquet /vsis3/$BUCKET/airports.parquet /vsistdin/

Load data to postgres (`bc2pg` is [deprecated](https://github.com/bcgov/bcdata_py/issues/270)):
write a GeoParquet file with `bcdata parquet`, load it with `ogr2ogr`, and run a spatial query:

    $ export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgis

    $ psql $DATABASE_URL -c "CREATE SCHEMA IF NOT EXISTS whse_imagery_and_base_maps;
        CREATE SCHEMA IF NOT EXISTS whse_legal_admin_boundaries"

    $ bcdata parquet bc-airports -o airports.parquet

    $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO \
        -f PostgreSQL PG:$DATABASE_URL airports.parquet \
        -nln whse_imagery_and_base_maps.gsr_airports_svw \
        -lco GEOMETRY_NAME=geom

    $ bcdata parquet WHSE_LEGAL_ADMIN_BOUNDARIES.ABMS_MUNICIPALITIES_SP -o municipalities.parquet

    $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO \
        -f PostgreSQL PG:$DATABASE_URL municipalities.parquet \
        -nln whse_legal_admin_boundaries.abms_municipalities_sp \
        -lco GEOMETRY_NAME=geom -nlt PROMOTE_TO_MULTI

    $ psql $DATABASE_URL -c \
      "SELECT airport_name
       FROM whse_imagery_and_base_maps.gsr_airports_svw a
       INNER JOIN whse_legal_admin_boundaries.abms_municipalities_sp m
       ON ST_Intersects(a.geom, m.geom)
       WHERE admin_area_name LIKE '%Victoria%'"
                               airport_name
    ------------------------------------------------------------------
     Victoria Harbour (Camel Point) Heliport
     Victoria Inner Harbour Airport (Victoria Harbour Water Airport)
     Victoria Harbour (Shoal Point) Heliport
    (3 rows)

Notes:

- This needs GDAL with the Parquet driver, to read GeoParquet 2.0 (tested with GDAL 3.13;
  check with `ogrinfo --formats | grep Parquet`).
- The CRS (EPSG:3005) and column types (eg dates, integers) are read from the file.
- The table and column descriptions from the BC Data Catalogue are written as the
  table and column comments. Column comments need `--config OGR2OGR_USE_ARROW_API NO`:
  without it, `ogr2ogr` copies GeoParquet with a faster method that drops them.
- Where a table has an integer primary key (in bcdata's table metadata), the file names
  it as the feature id, and `ogr2ogr` makes it the table's primary key. GDAL feature ids
  must be integers, so other tables get a generated `ogc_fid` key. To use a non-integer
  key instead (eg `map_tile` of the map grids), replace `ogc_fid` once the table is loaded,
  with a closing statement (`-doo` options apply only with `-update`). `bcdata info
  --primary-key --lowercase` prints a table's key:

      $ TABLE=whse_basemapping.bcgs_20k_grid

      $ PK=$(bcdata info $TABLE --primary-key --lowercase)

      $ bcdata parquet $TABLE -o $TABLE.parquet

      $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO \
          -update -f PostgreSQL PG:$DATABASE_URL $TABLE.parquet \
          -nln $TABLE -lco GEOMETRY_NAME=geom -nlt PROMOTE_TO_MULTI \
          -doo CLOSING_STATEMENTS="ALTER TABLE $TABLE
            DROP COLUMN ogc_fid, ADD PRIMARY KEY ($PK)"

- For tables that mix single and multipart geometries (eg the municipalities, `Polygon`
  and `MultiPolygon`), add `-nlt PROMOTE_TO_MULTI`.
- `bcdata parquet` checks the download before writing: if features are missed or
  repeated, it fails without writing a file.

Data can also be streamed to postgres with `bcdata cat`, with no file written. GeoJSON
carries no CRS, primary key or comments, so set the CRS with `-a_srs`, and for an integer
primary key pass it as the FID column. The download is not checked, and the table and
columns get no comments.

    $ TABLE=whse_fish.pscis_remediation_svw

    $ bcdata cat $TABLE --lowercase | \
        ogr2ogr -f PostgreSQL PG:$DATABASE_URL GeoJSONSeq:/vsistdin/ \
          -nln $TABLE -a_srs EPSG:3005 -lco GEOMETRY_NAME=geom \
          -lco FID=$(bcdata info $TABLE --primary-key --lowercase)

Tables in the [GeoParquet mirror](replicate/README.md) can be loaded straight from it,
without querying DataBC: `ogr2ogr` reads the file over https. The mirror's
[manifest](https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/manifest.json) lists its tables,
their geometry types, and when each was last checked.

    $ MIRROR=https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata

    $ psql $DATABASE_URL -c "CREATE SCHEMA IF NOT EXISTS whse_fish"

    $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO -f PostgreSQL PG:$DATABASE_URL \
        /vsicurl/$MIRROR/whse_fish.pscis_assessment_svw/whse_fish.pscis_assessment_svw.parquet \
        -nln whse_fish.pscis_assessment_svw \
        -lco GEOMETRY_NAME=geom

The notes above apply. Mirror files replicated before the primary key and comments were
recorded for GDAL get an `ogc_fid` key and no comments instead, until their data next
changes.

## Projections / CRS

All data are as supplied from the server by default: BC Albers / `EPSG:3005`. 
Use some other tool to reproject the data as required.

## Development and testing

Clone the repo:

    $ git clone git@github.com:bcgov/bcdata_py.git
    $ cd bcdata_py

`bc2pg` tests require a PostGIS database, referenced via the `BCDATA_TEST_DATABASE_URL` environment variable.
Start one locally with docker (after editing the `docker-compose.yml` as needed):

    $ docker compose build  # default to building the postgis image since official pre-built images are not available for all platforms
    $ docker compose up -d
    $ export BCDATA_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:8080/postgres



install `bcdata` in development mode with [`uv`](https://docs.astral.sh/uv/):

    $ uv sync --extra test
    $ uv run pytest


## Other implementations
- [bcdata R package](https://github.com/bcgov/bcdata) - official BC Open Data R client
- [OWSLib](https://github.com/geopython/OWSLib) - Python client for OGC web services, including WFS
- [pgsql-ogr-fdw](https://github.com/pramsey/pgsql-ogr-fdw) - read WFS data directly into with postgres foreign data wrapper
- general purpose command line tools [(`ogr2ogr`/`curl`/`wget`)](ogr2ogr.md) 
