# Loading BC data to PostgreSQL

`bcdata` writes data that GDAL's `ogr2ogr` can load to PostgreSQL/PostGIS. This replaces
`bcdata bc2pg`, which is deprecated and will be removed (see
[#270](https://github.com/bcgov/bcdata_py/issues/270)).

Write a GeoParquet file with `bcdata parquet`, load it with `ogr2ogr`, and run a spatial query:

    $ export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgis

    $ psql $DATABASE_URL -c "CREATE SCHEMA IF NOT EXISTS whse_imagery_and_base_maps;
        CREATE SCHEMA IF NOT EXISTS whse_legal_admin_boundaries"

    $ bcdata parquet whse_imagery_and_base_maps.gsr_airports_svw -o airports.parquet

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
  or composite key instead (eg `map_tile` of the map grids), replace `ogc_fid` once the
  table is loaded, with a closing statement (`-doo` options apply only with `-update`).
  `bcdata info --primary-key --lowercase` prints a table's key (the columns of a composite
  key comma separated, as `ADD PRIMARY KEY` takes them):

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

The notes above apply to this method as well.

## Generate the DDL only

To write the SQL that creates a table, without loading any data, use GDAL's `PGDump` driver
with `-limit 0`. The SQL includes the primary key, the geometry column and spatial index,
and the table and column comments:

    $ bcdata parquet WHSE_LEGAL_ADMIN_BOUNDARIES.ABMS_MUNICIPALITIES_SP -o municipalities.parquet

    $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO \
        -f PGDump abms_municipalities_sp.sql municipalities.parquet \
        -nln abms_municipalities_sp -lco SCHEMA=whse_legal_admin_boundaries \
        -lco CREATE_SCHEMA=OFF -lco DROP_TABLE=OFF \
        -lco GEOMETRY_NAME=geom -nlt PROMOTE_TO_MULTI -limit 0

The table still has to be downloaded: some column types are only known from the data.
WFS and the BC Data Catalogue describe numeric columns only as numbers, and every geometry
column as `GeometryCollection`, so `bcdata parquet` decides which columns are integers,
and the geometry type, from the values it downloads. (A file written with `--count 0` has
no data: its integer columns, including any integer primary key, become `FLOAT8`, and the
geometry is a generic `GEOMETRY`.)

For a table in the [GeoParquet mirror](replicate/README.md), read the mirror file instead
of downloading the table. GDAL fetches only the parts of the file that describe it (eg about
90 KB of the 1.8 MB national parks file):

    $ ogr2ogr --config OGR2OGR_USE_ARROW_API NO \
        -f PGDump pscis_assessment_svw.sql \
        /vsicurl/$MIRROR/whse_fish.pscis_assessment_svw/whse_fish.pscis_assessment_svw.parquet \
        -nln pscis_assessment_svw -lco SCHEMA=whse_fish \
        -lco CREATE_SCHEMA=OFF -lco DROP_TABLE=OFF \
        -lco GEOMETRY_NAME=geom -limit 0

Without `-lco DROP_TABLE=OFF`, the SQL starts with `DROP TABLE IF EXISTS ... CASCADE`.
Column comments need `--config OGR2OGR_USE_ARROW_API NO`, as when loading.
