# replicate

Optional tooling (not part of the bcdata package) that keeps a GeoParquet mirror of the
tables listed in `replication.toml`, and logs what changed in each table between checks.

- `replication.toml`: the tables to replicate, and how to detect changes in each
- `replicate.py`: the script, run on a schedule by `.github/workflows/replicate.yml`

The public mirror is at `https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata`. If you're using
its data rather than running the script, start at [Destination layout](#destination-layout).

## Running

The script needs the `replicate` dependency group (fit_changedetector, obstore):

    uv sync --group replicate
    export BCDATA_REPLICATION_DEST=s3://bucket/prefix
    uv run python replicate/replicate.py [--tables a,b] [--force]

`BCDATA_REPLICATION_DEST` (or `--dest`, which overrides it) is the mirror location: the
full URL of an object store prefix, including the bucket or container, or a local folder.
For example:

| Destination | Example |
|---|---|
| S3 (or S3 compatible, see credentials below) | `s3://bucket/prefix` |
| Azure Blob Storage | `az://container/prefix` |
| Google Cloud Storage | `gs://bucket/prefix` |
| local folder | `/tmp/mirror` or `file:///tmp/mirror` |

A value without a scheme is always a local folder. The bucket is never read from
other environment variables. Everything the script writes goes under this location
(see [Destination layout](#destination-layout)). Use a separate prefix for trial runs.

| Option | |
|---|---|
| `--dest` | the destination, overriding `$BCDATA_REPLICATION_DEST` (one of the two is required) |
| `--tables` | comma separated tables to check (default: all in `replication.toml`) |
| `--force` | check tables even if they aren't due |
| `--report` | write a markdown report to this file: the failed tables and their errors, or with `--validate` the problems found. Written only if there is something to report |
| `--failed-tables` | on failure, write the failed tables to this file, comma separated (as `--tables` takes them) |
| `-v` | debug logging |
| `--validate` | check `replication.toml` against the live WFS instead of replicating (see [Configuration](#configuration)) |

Files are transferred with obstore. Credentials and endpoints (but not the destination) come from each service's
standard environment variables, eg `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and
`AWS_ENDPOINT_URL` for S3 (plus `AWS_ALLOW_HTTP=true` for a plain http endpoint), or
`AZURE_STORAGE_ACCOUNT_NAME` and `AZURE_STORAGE_ACCOUNT_KEY` for Azure.

Exit codes (replication): `0` every due table was checked, `1` one or more tables failed.

### Public access (S3)

The script uploads without ACLs, so the files are only as public as the bucket allows.
It sets each file's `Content-Type` (`application/json` or `application/vnd.apache.parquet`)
so that browsers display the JSON files instead of downloading them.
To publish the mirror, add a bucket policy that grants anonymous read on the
destination prefix only. The rest of the bucket stays private. For a destination
`s3://<bucket>/<prefix>`, save this as `policy.json`:

```json
{"Version": "2012-10-17",
 "Statement": [{
   "Sid": "PublicReadMirror",
   "Effect": "Allow",
   "Principal": "*",
   "Action": "s3:GetObject",
   "Resource": "arn:aws:s3:::<bucket>/<prefix>/*"
 }]}
```

Then apply it:

    aws s3api get-bucket-policy --bucket <bucket>   # check for an existing policy first
    aws s3api put-bucket-policy --bucket <bucket> --policy file://policy.json

- `put-bucket-policy` replaces the whole policy. If the bucket already has one, add
  the statement to its `Statement` list instead.
- This allows reading files but not listing the bucket. `manifest.json` is the index of
  the mirror, so listing isn't needed. To allow listing anyway, add an `s3:ListBucket`
  statement on `arn:aws:s3:::<bucket>` with a condition
  `{"StringLike": {"s3:prefix": "<prefix>/*"}}`.
- Check anonymously (no credentials): `curl -sI <endpoint>/<bucket>/<prefix>/manifest.json`
  should return `200`.
- Trial runs under the public prefix are public too. Use a separate prefix for them.
- Dell ECS (eg the NRS objectstore) rejects the checksum headers that AWS CLI 2.23+
  sends. Use an older CLI for `put-bucket-policy`:
  `uvx --from 'awscli<1.37' aws s3api put-bucket-policy ...`.

## Configuration

Each table in `replication.toml` has a `schedule` (`daily`, `weekly`, `monthly` or
`quarterly`) and optional fields controlling change detection. The comments at the top of
the file describe every field.

Records are matched between checks by the table's `primary_key` in
`src/bcdata/table_metadata.toml`. A table with no primary key needs `hash_columns`: a key is
generated from those columns. Each table has one or the other, never both. A generated
key is:

- the values of its columns, as a compact JSON array (eg `["W0010","D",9]`, column
  `_bcdata_key`), when the columns are attributes only: readable in the change log, and
  the same as DuckDB's `json_array()` of the columns, so records can be looked up in the
  mirror file
- a fit_changedetector hash of the columns (column `_bcdata_hash_key`) when they include
  `geometry`

After editing, check the file against the live services:

    uv run python replicate/replicate.py --validate [--report report.md]

This checks that the file is valid, that every table is available via WFS, and that every
`hash_columns` / `ignore_columns` column exists in its table. It doesn't need the
`replicate` dependency group.

Exit codes (`--validate`): `0` valid, `3` problems found (listed in the log, and in
`--report` if given), anything else: the check could not run (eg the services could not be
reached).

`.github/workflows/validate-tables.yml` runs it on pull requests that change this folder,
and weekly alongside the `src/bcdata/table_metadata.toml` check (`scripts/validate_tables.py`),
opening an issue if either finds problems.

## Behaviour

Each run reads `manifest.json` from the destination and checks the tables that are due: those
never checked, or last checked at least one schedule interval ago. Schedules have 12 hours'
slack, because a table is checked partway through a run: a weekly table checked at 09:40 is
due again at the 09:17 run seven days later, not the day after.

For each due table:

1. Download the whole table with `bcdata.to_parquet` to a temp file (no filters). The
   download is checked for missing or repeated records: the record count must match the
   count the WFS reported, and the primary key (if any) must be unique. Paging through a
   table that is edited during the download can skip or repeat records, so a download that
   fails this check is retried once.
2. For `hash_columns` tables without `allow_duplicates`: fail if any records share
   `hash_columns` values. Checked on every download, so a key that stops being unique is
   reported the first time it happens.
3. Compare the download's footer metadata with the mirror file's (reading only the
   mirror file's footer):
   - **initial**: no mirror file yet. A change log row is added and the file uploaded.
   - **unchanged**: same `content_hash` and the same catalogue metadata (`description`,
     `comments`, `columns`, `catalogue`). Only the table's `checked` time and `status` in
     `manifest.json` are updated (the mirror file isn't replaced).
   - **metadata**: same `content_hash`, but the catalogue metadata changed. A change log
     row is added and the file uploaded (no diff: the records are the same).
   - **changed**: different `content_hash`. The previous mirror file is downloaded and the
     two are diffed with fit_changedetector. A change log row is added (and, with
     `keep_change_records`, a change records file) and the file uploaded.
4. Before logging a change, the table's key (`key_column` and `hash_columns`) is compared
   with the last change log row's. If it differs, the table fails unless `rekey = true` is
   set for it - once keys have been logged. Before then (eg after only the initial load),
   a key change needs no rekey, as no logged keys refer to records by the old key.
5. Uploads are ordered so that every uploaded mirror file has a change log row: the change
   records file (with `keep_change_records` only), then `changes.parquet`, `changes.json`,
   and the mirror file last.
6. `manifest.json` is written after each table, so progress survives a failed or
   cancelled run.

A table that fails (download error, duplicate key, unaccepted key change, ...) is logged
and skipped; the other tables are still checked, and the script exits `1`. The failure is
recorded in the table's `last_failure` in `manifest.json` (cleared by its next successful
check), and the table is still due on the next run.

Tables removed from `replication.toml` stay in `manifest.json`, marked
`"replicated": false`: their files are still in the mirror, but no longer updated.

If the BC Data Catalogue lookup fails, `bcdata.to_parquet` still writes the file, but
without catalogue metadata. If the mirror file has catalogue metadata and the download
doesn't:

- records unchanged: the check is recorded as unchanged, without comparing the metadata
- records changed: the table fails, rather than replace the mirror file with one that is
  missing its metadata

### Diffing

- Records are matched on the key column. An updated record is counted once, in
  `updated`, whether its attributes, geometry or both changed.
- `ignore_columns` are left out of the comparison (but are kept in the mirror file).
- bcdata infers integer vs float per download, so a numeric column whose type flips
  between int64 and double is compared as float. A column whose type changed in any
  other way can't be compared: it is ignored (and listed in `ignored_columns`), or fails
  the table if it is the primary key or a `hash_columns` column.
- Single to multipart geometry is a change (the mirror is a faithful copy).
- Generated keys: numeric key columns give the same key whether bcdata wrote the column
  as integer or float (whole numbers are written as integers, `9` not `9.0`). When
  `geometry` is in `hash_columns`, records without a geometry can't be hashed: they are
  dropped from the comparison and counted (`dropped_null_geometry_*`).
- With `allow_duplicates`, only the first record with each generated key is compared.
  The others are counted (`duplicates`) and their keys listed (`duplicate_keys_*`).

### Concurrency

The change log is rewritten (downloaded, appended to and uploaded) on each change, as S3
has no append. Runs must not overlap: two runs changing the same table would each drop
the other's change log row. The workflow uses a concurrency group for this.

## Destination layout

A folder per table, plus a manifest:

    <dest>/manifest.json                            index of the tables, and their last check
    <dest>/<table>/<table>.parquet                  latest copy of the table
    <dest>/<table>/changes.parquet                  change log, one row per change
    <dest>/<table>/changes.json                     the change log without the key lists
    <dest>/<table>/changes/<timestamp>.parquet      optional: changed records (keep_change_records only)

`<table>` is the lowercase table name, eg `whse_fish.pscis_assessment_svw`. `<timestamp>`
is the run's start time, `YYYYMMDDTHHMMSSZ` (UTC). Every parquet file is zstd compressed
(level 15).

Every table has the first three files. The `changes/` folder is optional: it exists only for
tables with `keep_change_records = true` in `replication.toml` (default false), and only
once such a table has changed. Don't expect it for other tables.

### The public mirror

The public mirror's `<dest>` is `https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata`. Anyone
can read its files over https, with no credentials needed. Listing is not allowed, so start
from the manifest. For example:

- https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/manifest.json
- https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/whse_fish.pscis_remediation_svw/whse_fish.pscis_remediation_svw.parquet
- https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/whse_fish.pscis_remediation_svw/changes.json

To list the tables and when each last changed:

    curl -s https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/manifest.json \
      | jq -r '.tables | to_entries[] | select(.value.replicated) | "\(.key)  \(.value.changed)"'

To query a table with DuckDB, reading straight from the mirror (only the parts of the file
needed are downloaded):

```sql
INSTALL spatial;
LOAD spatial;
SELECT count(*), ST_AsText(ST_Extent_Agg(geometry))
FROM 'https://nrs.objectstore.gov.bc.ca/pksfbm/bcdata/whse_fish.pscis_remediation_svw/whse_fish.pscis_remediation_svw.parquet';
```

With geopandas, `gpd.read_parquet(url)` reads a https URL if fsspec and aiohttp are
installed. Otherwise, download the file first.

### `<table>.parquet`

The file written by `bcdata.to_parquet`, unmodified: GeoParquet, lowercase column names,
geometry in `geometry`, in EPSG:3005 (BC Albers). Keys generated from `hash_columns` are not
added to it. Rows are sorted along a Hilbert curve, in row groups of up to 50,000 rows,
zstd compressed (level 15), following the
[GeoParquet distribution best practices](https://github.com/opengeospatial/geoparquet/blob/main/format-specs/distributing-geoparquet.md).
For GDAL (eg QGIS, ogr2ogr), the parts of the `bcdata` metadata that GDAL uses are repeated
in GDAL's own metadata keys: an integer primary key as each feature's FID and the column
comments (`gdal:schema`, `{"fid": "<column>", "columns": {"<column>": {"comment": ...}}}`),
and the table comment as the layer description (`gdal:metadata`,
`{"": {"DESCRIPTION": ...}}`). `ogr2ogr` to PostgreSQL then sets the primary key and table
comment; column comments need `--config OGR2OGR_USE_ARROW_API NO`.

The file footer has a `bcdata` metadata key, a JSON object describing the download. It is
added after the rows are written, so read it from the file metadata, not the schema:

```python
import json
import pyarrow.parquet as pq

meta = json.loads(pq.read_metadata("whse_fish.pscis_assessment_svw.parquet").metadata[b"bcdata"])
```

```sql
-- DuckDB
SELECT decode(value) FROM parquet_kv_metadata('whse_fish.pscis_assessment_svw.parquet')
WHERE decode(key) = 'bcdata';
```

Its fields include:

| Field | |
|---|---|
| `source` | the table name |
| `feature_count` | number of records |
| `downloaded` | download time (UTC, ISO 8601) |
| `bcdata_version` | bcdata version that wrote the file |
| `primary_key` | the table's primary key, if any |
| `schema_hash` | hash of the column names and types |
| `content_hash` | hash of the schema and every value of every row |
| `description`, `comments`, `columns` | the BC Data Catalogue description, comments and column descriptions |
| `catalogue` | the BC Data Catalogue record's title, url, license and publisher |
| `integer_columns_inferred` | columns written as int64 because every value in this download was whole |

See `src/bcdata/parquet.py` for the full list and how the hashes are computed.

### `manifest.json`

The index of the mirror, also the script's state (it schedules checks from `checked`). One
entry per table, sorted by name:

```json
{
  "manifest_version": 1,
  "updated": "2026-11-30T09:17:00+00:00",
  "tables": {
    "whse_fish.pscis_assessment_svw": {
      "title": "PSCIS Assessments",
      "catalogue_url": "https://catalogue.data.gov.bc.ca/dataset/…",
      "license": {"title": "…", "url": "…"},
      "publisher": "…",
      "path": "whse_fish.pscis_assessment_svw/whse_fish.pscis_assessment_svw.parquet",
      "size": 4812345,
      "etag": "\"…\"",
      "changes": "whse_fish.pscis_assessment_svw/changes.json",
      "feature_count": 21154,
      "geometry_types": ["Point"],
      "bbox": [ … ],
      "primary_key": "stream_crossing_id",
      "schema_hash": "…",
      "content_hash": "…",
      "downloaded": "2026-11-23T09:20:41+00:00",
      "replicated": true,
      "status": "unchanged",
      "checked": "2026-11-30T09:17:00+00:00",
      "changed": "2026-11-23T09:17:00+00:00"
    }
  }
}
```

| Field | |
|---|---|
| `manifest_version` | format version of this file (currently 1). The script refuses to update a manifest of another version |
| `updated` | when the manifest was last written |

Each table's entry:

| Field | |
|---|---|
| `title`, `catalogue_url`, `license`, `publisher` | from the BC Data Catalogue record (`catalogue` in the mirror file's footer); null if the file has none |
| `path` | the mirror file, relative to the manifest |
| `size` | the mirror file's size in bytes |
| `etag` | the mirror file's ETag as the store returned it on upload, quoted as in an HTTP `ETag` header. Compare it with a HEAD request's to tell whether a copy is current without downloading the file. It is not necessarily an MD5 of the file: S3-compatible stores give multipart uploads (files over 5 MB) a different form of ETag |
| `changes` | the readable change log (`changes.json`), relative to the manifest |
| `feature_count` | from the mirror file's `bcdata` footer metadata |
| `geometry_types`, `bbox` | from the mirror file's GeoParquet `geo` metadata. `bbox` is `[xmin, ymin, xmax, ymax]` in EPSG:3005 (BC Albers), not longitude/latitude, and is absent when the table has no geometries |
| `primary_key`, `schema_hash`, `content_hash`, `downloaded` | from the mirror file's `bcdata` footer metadata |
| `replicated` | false if the table has been removed from `replication.toml` (its files are kept, but no longer updated) |
| `status` | result of the last successful check: `unchanged`, `initial`, `metadata` or `changed` |
| `checked` | time of the last successful check |
| `changed` | time of the last change (the last change log row) |
| `last_failure` | `{"time": …, "error": …}` if the last check failed; absent otherwise |

Every field except `replicated`, `status`, `checked`, `changed` and `last_failure` describes
the mirror file, and changes only when the file is replaced. A table that has failed every
check so far has only `replicated` and `last_failure`.

The manifest is written after each table's files are uploaded, so for a moment after a
table changes the manifest still describes the previous file. To be sure which version you
have, compare the `content_hash` in the parquet file's own footer.

### `changes.parquet`

The table's change log: one row per `initial`, `metadata` or `changed` check (unchanged
checks are not logged). A row's `kind` is the check's result, the same value the manifest's
`status` takes after that check. Key lists are list columns, so reading only the summary
columns doesn't read them.

| Column | Type | |
|---|---|---|
| `_commit_timestamp` | timestamp[s, UTC] | the run's start time (the same for every table in a run) |
| `kind` | string | `initial`, `changed` or `metadata` |
| `data_changed` | bool | records inserted, deleted or updated, or columns added or removed (true for `initial`) |
| `metadata_changed` | list\<string\> | catalogue metadata fields that changed (`description`, `comments`, `columns`, `catalogue`); null for `initial` |
| `previous_content_hash`, `current_content_hash` | string | from the two files' footers. The `previous_*` columns are null for `initial` |
| `previous_schema_hash`, `current_schema_hash` | string | |
| `previous_feature_count`, `current_feature_count` | int64 | |
| `previous_downloaded`, `current_downloaded` | string | |
| `inserted`, `deleted`, `updated`, `unchanged` | int64 | record counts; null unless `changed` |
| `duplicates` | int64 | records not compared (`allow_duplicates`) |
| `inserted_keys`, `deleted_keys`, `updated_keys` | list\<key\> | keys of the changed records, sorted |
| `duplicate_keys_previous`, `duplicate_keys_current` | list\<key\> | keys of the records not compared, by file (`allow_duplicates` only) |
| `columns_added`, `columns_removed` | list\<string\> | |
| `columns_retyped` | string | JSON: `{column: [previous type, new type]}` |
| `key_column` | string | the primary key, or the generated key: `_bcdata_key` (key column values) or `_bcdata_hash_key` (a hash, for keys including the geometry) |
| `key_generated` | bool | true for a generated key |
| `hash_columns` | list\<string\> | columns the key is generated from |
| `allow_duplicates` | bool | |
| `rekeyed` | bool | the key changed since the previous row (accepted with `rekey`): keys before and after don't refer to the same records |
| `ignored_columns` | list\<string\> | `ignore_columns`, plus columns whose type changed in a way that can't be compared |
| `dropped_null_geometry_previous`, `dropped_null_geometry_current` | int64 | records without geometry left out of a geometry-hashed comparison |
| `records_file` | string | path of the change records file, relative to the table's folder (`keep_change_records` only) |
| `bcdata_version`, `fit_changedetector_version` | string | |

`key` is the primary key column's type, or string for a generated key: a JSON array of the
key column values (`_bcdata_key`), or a fit_changedetector hash (`_bcdata_hash_key`). If a
table is rekeyed between an integer
primary key and a generated key, the key columns of every row are converted to strings;
each row's `key_column` says what its keys are.

#### Example: finding changed records

With DuckDB, in the table's folder (a URL works in place of each file name). The counts of
each change:

```sql
SELECT _commit_timestamp, kind, inserted, deleted, updated
FROM 'changes.parquet'
ORDER BY _commit_timestamp;
```

Every changed key, one row each:

```sql
SELECT _commit_timestamp, 'inserted' AS change, unnest(inserted_keys) AS id FROM 'changes.parquet'
UNION ALL
SELECT _commit_timestamp, 'deleted', unnest(deleted_keys) FROM 'changes.parquet'
UNION ALL
SELECT _commit_timestamp, 'updated', unnest(updated_keys) FROM 'changes.parquet'
ORDER BY _commit_timestamp, change, id;
```

Records deleted since a date. `_commit_timestamp` is in UTC, so give the date with its time
zone (DuckDB reads a plain date string in your local time zone):

```sql
SELECT unnest(deleted_keys) AS stream_crossing_id
FROM 'changes.parquet'
WHERE _commit_timestamp >= TIMESTAMPTZ '2026-12-01 00:00:00+00';
```

The current version of records updated since then, from the mirror file:

```sql
SELECT *
FROM 'whse_fish.pscis_assessment_svw.parquet'
WHERE stream_crossing_id IN (
    SELECT unnest(updated_keys)
    FROM 'changes.parquet'
    WHERE _commit_timestamp >= TIMESTAMPTZ '2026-12-01 00:00:00+00'
);
```

Deleted records aren't in the current mirror file. Their previous rows are only kept in
change records files (`keep_change_records`). For a table with a generated key of
attribute columns (`key_column` is `_bcdata_key`), look records up with DuckDB's
`json_array()` of the `hash_columns`, eg:

```sql
SELECT *
FROM 'whse_forest_tenure.ften_managed_licence_poly_svw.parquet'
WHERE json_array(forest_file_id, map_block_id, amendment_id, ml_type_code, life_cycle_status_code)
  IN (SELECT unnest(updated_keys) FROM 'changes.parquet');
```

Where the key includes the geometry (`key_column` is `_bcdata_hash_key`), the keys are
hashes that aren't stored in the mirror file, so they can be counted and compared between
changes but not looked up there. Before
comparing keys across changes, check `rekeyed`: keys logged before a rekey don't refer to
the same records as keys logged after it.

With pyarrow, the keys of the most recent change:

```python
import pyarrow.parquet as pq

log = pq.read_table("changes.parquet").to_pylist()
last = log[-1]
print(last["_commit_timestamp"], last["inserted_keys"], last["deleted_keys"], last["updated_keys"])
```

### `changes.json`

The change log without the key list columns, as readable JSON, rebuilt from
`changes.parquet` on each change:

```json
{"table": "whse_fish.pscis_assessment_svw", "changes": [{"_commit_timestamp": "…", "kind": "initial", …}]}
```

`columns_retyped` is an object here, not a JSON string.

### `changes/<timestamp>.parquet` (optional)

Written only for tables with `keep_change_records = true` (default false), one file per
`changed` check. For other tables, the change log has the counts and keys of the changed
records but not the records themselves.

The records that changed, as full rows from the
previous and current files, laid out as a Delta Lake change data feed: the table's
columns plus

| Column | |
|---|---|
| `_change_type` | `insert` (the current row), `delete` (the previous row), `update_preimage` and `update_postimage` (the previous and current rows of an updated record) |
| `_commit_timestamp` | matches the change log row |

Rows are ordered by change type, then key, with each update's preimage before its
postimage. Columns are the current file's, then any found only in the previous file.
Columns whose type changed in a way that can't be compared are written as strings, so
both files' rows fit one schema. A generated key is included as its column
(`_bcdata_key` or `_bcdata_hash_key`).
The file is GeoParquet 2.0 with the native geometry type, like the mirror files, but is not
spatially sorted and is written as a single row group.
