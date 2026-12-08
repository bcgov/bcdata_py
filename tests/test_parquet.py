import json
from importlib.resources import files

import duckdb
import geopandas as gpd
import pyarrow.parquet as pq
import pytest
from click.testing import CliRunner

import bcdata
from bcdata.cli import cli

AIRPORTS_PACKAGE = "bc-airports"
AIRPORTS_TABLE = "WHSE_IMAGERY_AND_BASE_MAPS.GSR_AIRPORTS_SVW"
ASSESSMENTS_TABLE = "WHSE_FISH.PSCIS_ASSESSMENT_SVW"
TERRACE_QUERY = "AIRPORT_NAME='Terrace (Northwest Regional) Airport'"


@pytest.fixture(scope="module")
def airports(tmp_path_factory):
    out = tmp_path_factory.mktemp("pq") / "airports.parquet"
    bcdata.to_parquet(AIRPORTS_PACKAGE, str(out))
    return out


def test_geoparquet_metadata(airports):
    md = pq.read_metadata(airports)
    geo = json.loads(md.metadata[b"geo"])
    assert geo["version"] == "2.0.0"
    assert geo["primary_column"] == "geometry"
    col = geo["columns"]["geometry"]
    assert col["encoding"] == "WKB"
    assert col["geometry_types"] == ["Point"]
    assert col["crs"]["id"] == {"authority": "EPSG", "code": 3005}
    assert len(col["bbox"]) == 4


def test_native_geometry_type(airports):
    md = pq.read_metadata(airports)
    schema = pq.read_schema(airports)
    i = schema.get_field_index("geometry")
    assert str(md.schema.column(i).logical_type).startswith("Geometry")
    # row group bbox statistics are written for the native type
    assert md.row_group(0).column(i).geo_statistics.xmin is not None


def test_provenance_metadata(airports):
    meta = json.loads(pq.read_metadata(airports).metadata[b"bcdata"])
    assert meta["source"] == AIRPORTS_TABLE.lower()
    assert meta["feature_count"] == bcdata.get_count(AIRPORTS_TABLE)
    assert meta["columns"]["airport_name"]
    assert meta["catalogue"]["url"].startswith("https://catalogue.data.gov.bc.ca/dataset/")
    assert meta["catalogue"]["license"]["title"]
    assert "number_of_runways" in meta["integer_columns_inferred"]
    assert "sequence_id" in meta["integer_columns_inferred"]
    assert "elevation" not in meta["integer_columns_inferred"]


def test_column_types(airports):
    schema = pq.read_schema(airports)
    assert str(schema.field("number_of_runways").type) == "int64"
    assert str(schema.field("elevation").type) == "double"
    assert str(schema.field("date_updated").type) == "date32[day]"
    assert str(schema.field("airport_name").type) == "string"


def test_readers(airports):
    df = gpd.read_parquet(airports)
    assert df.crs.to_epsg() == 3005
    assert len(df) == bcdata.get_count(AIRPORTS_TABLE)
    n = duckdb.sql(f"SELECT count(*) FROM '{airports}' WHERE geometry IS NOT NULL").fetchall()
    assert n[0][0] == len(df)


def test_query(tmp_path):
    # column names are always written as lowercase
    out = tmp_path / "terrace.parquet"
    bcdata.to_parquet(AIRPORTS_TABLE, str(out), query=TERRACE_QUERY)
    df = gpd.read_parquet(out)
    assert len(df) == 1
    assert df["airport_name"].iloc[0] == "Terrace (Northwest Regional) Airport"


def test_paged_row_groups(tmp_path, small_pages):
    """multiple WFS pages are combined, sorted and split into row groups"""
    out = tmp_path / "pscis.parquet"
    # 3 requests, and row groups that do not line up with the pages
    count = small_pages * 2 + 5
    bcdata.to_parquet(ASSESSMENTS_TABLE, str(out), count=count, row_group_size=12)
    md = pq.read_metadata(out)
    assert md.num_rows == count
    assert [md.row_group(i).num_rows for i in range(md.num_row_groups)] == [12, 12, 1]
    df = gpd.read_parquet(out)
    assert df["assessment_id"].is_unique


def test_cli(tmp_path):
    out = tmp_path / "terrace.parquet"
    runner = CliRunner()
    result = runner.invoke(
        cli, ["parquet", AIRPORTS_TABLE, "--query", TERRACE_QUERY, "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert len(gpd.read_parquet(out)) == 1


def test_cli_columns(tmp_path):
    out = tmp_path / "terrace.parquet"
    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "parquet",
            AIRPORTS_TABLE,
            "--query",
            TERRACE_QUERY,
            "--columns",
            "airport_name, locality",
            "-o",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert list(gpd.read_parquet(out).columns) == ["airport_name", "locality", "geometry"]


NO_MATCH_QUERY = "AIRPORT_NAME='no such airport'"


def test_no_features(tmp_path):
    """a filter matching nothing still writes a valid, empty file with the full schema"""
    out = tmp_path / "empty.parquet"
    bcdata.to_parquet(AIRPORTS_TABLE, str(out), query=NO_MATCH_QUERY)
    md = pq.read_metadata(out)
    assert md.num_rows == 0
    geo = json.loads(md.metadata[b"geo"])
    assert geo["columns"]["geometry"]["geometry_types"] == []
    # bbox must have 4 values if present, so it is omitted when there are no geometries
    assert "bbox" not in geo["columns"]["geometry"]
    meta = json.loads(md.metadata[b"bcdata"])
    assert meta["feature_count"] == 0
    assert meta["integer_columns_inferred"] == []
    schema = pq.read_schema(out)
    # with no values to infer from, numeric columns are not assumed to be integers
    assert str(schema.field("number_of_runways").type) == "double"
    assert str(schema.field("sequence_id").type) == "double"
    assert "airport_name" in schema.names
    assert str(md.schema.column(schema.get_field_index("geometry")).logical_type).startswith(
        "Geometry"
    )
    df = gpd.read_parquet(out)
    assert len(df) == 0
    assert df.crs.to_epsg() == 3005
    assert duckdb.sql(f"SELECT count(*) FROM '{out}'").fetchall()[0][0] == 0


def test_integer_inference():
    """integer columns need at least one value, and only whole numbers"""

    from bcdata.wfs import Columns

    schema = {
        "properties": {"ID": "decimal", "MEASURE": "decimal", "EMPTY": "decimal", "NAME": "string"}
    }
    columns = Columns(schema)
    columns.arrays(
        [
            {"ID": 1, "MEASURE": 2, "EMPTY": None, "NAME": "a"},
            {"ID": 2, "MEASURE": 2.5, "EMPTY": None, "NAME": "b"},
            {"ID": None, "MEASURE": None, "EMPTY": None, "NAME": None},
        ]
    )
    assert columns.integral & columns.has_values == {"ID"}


def test_string_values_coerced():
    """non-string JSON values in a string column are written as strings"""

    from bcdata.wfs import Columns

    columns = Columns({"properties": {"CODE": "string"}})
    (arr,) = columns.arrays([{"CODE": "a"}, {"CODE": 5}, {"CODE": None}, {"CODE": True}])
    assert arr.to_pylist() == ["a", "5", None, "true"]


def test_row_group_size_invalid(tmp_path):
    with pytest.raises(ValueError):
        bcdata.to_parquet(AIRPORTS_TABLE, str(tmp_path / "x.parquet"), row_group_size=0)
    result = CliRunner().invoke(cli, ["parquet", AIRPORTS_TABLE, "--row-group-size", "0"])
    assert result.exit_code == 2


def test_check_download(tmp_path):
    """count mismatches and duplicated primary keys fail the check"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from bcdata.parquet import DownloadCheckError, _check_download

    path = str(tmp_path / "staging.parquet")
    pq.write_table(pa.table({"ID": [1, 2, 2, None]}), path)
    with duckdb.connect() as con:
        with pytest.raises(DownloadCheckError, match="expected 5"):
            _check_download(con, path, "T", 4, 5, None)
        with pytest.raises(DownloadCheckError, match="1 duplicated"):
            _check_download(con, path, "T", 4, 4, "ID")
        # no primary key known - only the count is checked
        _check_download(con, path, "T", 4, 4, None)


def test_check_failure_writes_nothing(tmp_path, monkeypatch):
    """a failed check raises before anything is written, --no-check overrides"""
    from bcdata.parquet import DownloadCheckError
    from bcdata.wfs import BCWFS

    get_count = BCWFS.get_count
    # report one more feature than will be received, as if one was added mid-download
    monkeypatch.setattr(BCWFS, "get_count", lambda self, *a, **k: get_count(self, *a, **k) + 1)
    out = tmp_path / "terrace.parquet"
    with pytest.raises(DownloadCheckError):
        bcdata.to_parquet(AIRPORTS_TABLE, str(out), query=TERRACE_QUERY)
    assert list(tmp_path.iterdir()) == []

    runner = CliRunner()
    args = ["parquet", AIRPORTS_TABLE, "--query", TERRACE_QUERY, "-o", str(out)]
    result = runner.invoke(cli, args)
    # reported as a one line error, not a traceback
    assert result.exit_code == 1
    assert result.output.startswith("Error: ")
    assert "expected 2 features, downloaded 1" in result.output
    assert "Traceback" not in result.output
    result = runner.invoke(cli, args + ["--no-check"])
    assert result.exit_code == 0, result.output
    assert len(gpd.read_parquet(out)) == 1


# --- schema and content hashes ---


def _hash_table():
    import geoarrow.pyarrow as ga
    import pyarrow as pa

    from bcdata.wfs import GEOMETRY_COLUMN

    geom = ga.wkb()
    n = 300
    schema = pa.schema(
        [
            pa.field("ID", pa.int64()),
            pa.field("NAME", pa.string()),
            pa.field("UPDATED", pa.date32()),
            pa.field("AREA", pa.float64()),
            pa.field(GEOMETRY_COLUMN, geom),
        ]
    )
    table = pa.Table.from_arrays(
        [
            pa.array(range(n), pa.int64()),
            pa.array([None if i % 7 == 0 else f"name {i}" for i in range(n)]),
            pa.array([None if i % 5 == 0 else i for i in range(n)], pa.int32()).cast(pa.date32()),
            pa.array([i / 3 if i % 11 else None for i in range(n)]),
            pa.ExtensionArray.from_storage(
                geom, pa.array([bytes([i % 256]) * (i % 13) for i in range(n)], pa.binary())
            ),
        ],
        schema=schema,
    )
    return pa, schema, table


def _content_hash(chunks, schema):

    from bcdata.parquet import ContentHasher, schema_hash

    hasher = ContentHasher(schema_hash(schema), list(schema))
    for chunk in chunks:
        hasher.update(chunk)
    return hasher.hexdigest()


def test_content_hash_independent_of_chunking():
    _, schema, table = _hash_table()
    whole = _content_hash([table], schema)
    assert whole.startswith("sha256:")
    assert whole == _content_hash(
        [table.slice(0, 100), table.slice(100, 77), table.slice(177)], schema
    )
    assert whole == _content_hash([table.slice(i, 1) for i in range(len(table))], schema)


def test_content_hash_detects_changes():
    pa, schema, table = _hash_table()
    whole = _content_hash([table], schema)
    names = table.column("NAME").to_pylist()
    # null and empty string are different values
    empty = table.set_column(1, "NAME", pa.array(["" if v is None else v for v in names]))
    assert _content_hash([empty], schema) != whole
    # one changed value
    areas = table.column("AREA").to_pylist()
    areas[150] = 1.0
    assert _content_hash([table.set_column(3, "AREA", pa.array(areas))], schema) != whole
    # same rows in a different order
    assert _content_hash([table.take(list(range(len(table)))[::-1])], schema) != whole


def test_schema_hash():
    import pyarrow as pa

    from bcdata.parquet import schema_hash

    _, schema, _ = _hash_table()
    assert schema_hash(schema) == schema_hash(pa.schema(list(schema)))
    assert schema_hash(schema) != schema_hash(
        pa.schema([pa.field("ID", pa.float64())] + list(schema)[1:])
    )
    assert schema_hash(schema) != schema_hash(pa.schema(list(schema)[:-2] + list(schema)[-1:]))


def test_hashes_unchanged():
    """the hashes of the types WFS tables have are those earlier releases computed, so
    existing files keep their content_hash (a change here changes every file's hash)"""
    from bcdata.parquet import schema_hash

    _, schema, table = _hash_table()
    assert schema_hash(schema) == (
        "sha256:70609fb8a8d833e33fd06e1d7889630b1096db1a1e14623aaac3dfd0780e3500"
    )
    assert _content_hash([table], schema) == (
        "sha256:d8d93009c38335796f383d68a1a2c03797e67a36b6c5a92a8ba889713daa3011"
    )


def test_content_hash_temporal_and_boolean():
    """timestamp, time, date64 and boolean columns are hashed as their integer values"""
    import datetime

    import pyarrow as pa

    n = 50
    ts = [
        None if i % 4 == 0 else datetime.datetime(2020, 1, 1, i % 24, tzinfo=datetime.UTC)
        for i in range(n)
    ]
    arrays = {
        "ts": pa.array(ts, pa.timestamp("ms")),
        "ts_tz": pa.array(ts, pa.timestamp("us", tz="UTC")),
        "t32": pa.array([None if i % 3 == 0 else i * 1000 for i in range(n)], pa.time32("ms")),
        "t64": pa.array([None if i % 3 == 0 else i * 10**6 for i in range(n)], pa.time64("us")),
        "d64": pa.array([None if i % 5 == 0 else i * 86400000 for i in range(n)], pa.date64()),
        "flag": pa.array([None if i % 6 == 0 else i % 2 == 0 for i in range(n)]),
    }
    table = pa.table(arrays)
    whole = _content_hash([table], table.schema)
    assert whole == _content_hash([table.slice(0, 17), table.slice(17)], table.schema)
    flags = table.column("flag").to_pylist()
    flags[1] = not flags[1]
    changed = table.set_column(5, "flag", pa.array(flags))
    assert _content_hash([changed], table.schema) != whole
    # a null is not the same as the fill value (False / 0)
    flags[1], flags[0] = False, False
    assert _content_hash([table.set_column(5, "flag", pa.array(flags))], table.schema) != whole


def test_content_hash_unsupported_type():
    import pyarrow as pa

    table = pa.table({"l": pa.array([[1], [2]])})
    with pytest.raises(TypeError):
        _content_hash([table], table.schema)


# --- footer JSON Schema ---

FOOTER_SCHEMA = files("bcdata") / "schemas" / "footer.schema.json"


def _footer_schema():
    return json.loads(FOOTER_SCHEMA.read_text(encoding="utf-8"))


def _validate_footer(footer):
    import jsonschema

    jsonschema.validate(
        footer,
        _footer_schema(),
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )


def _footer(**changes):
    footer = {
        "source": "whse_example.example_table",
        "feature_count": 2,
        "downloaded": "2026-01-01T00:00:00+00:00",
        "primary_key": "id",
        "columns_selected": None,
        "description": "A table",
        "comments": None,
        "columns": {"id": "The id", "name": None},
        "catalogue": {
            "title": "Example",
            "url": "https://catalogue.data.gov.bc.ca/dataset/example",
            "license": {"title": "Open Government Licence - British Columbia", "url": None},
            "publisher": "Example publisher",
        },
        "schema_hash": "sha256:" + "0" * 64,
        "content_hash": "sha256:" + "f" * 64,
    }
    footer.update(changes)
    return footer


def test_footer_schema():
    import jsonschema

    assert FOOTER_SCHEMA.is_file()
    jsonschema.Draft202012Validator.check_schema(_footer_schema())
    _validate_footer(_footer())
    # other writers' fields are allowed
    _validate_footer(_footer(source_table="FWA_STREAM_NETWORKS_SP", partition="BULK"))
    _validate_footer(_footer(catalogue=None, columns={}, primary_key=None))
    for bad in (
        {"content_hash": "abc"},
        {"feature_count": -1},
        {"bounds": [1, 2, 3]},
        {"catalogue": {"title": "no license"}},
    ):
        with pytest.raises(jsonschema.ValidationError):
            _validate_footer(_footer(**bad))
    footer = _footer()
    del footer["schema_hash"]
    with pytest.raises(jsonschema.ValidationError):
        _validate_footer(footer)


def test_footer_valid(airports):
    # live: the footer to_parquet writes matches the schema
    _validate_footer(json.loads(pq.read_metadata(airports).metadata[b"bcdata"]))


def test_footer_valid_filtered(tmp_path):
    # live: with every optional to_parquet field set, and no features
    out = tmp_path / "filtered.parquet"
    bcdata.to_parquet(
        AIRPORTS_TABLE,
        str(out),
        query=NO_MATCH_QUERY,
        bounds=(1000000, 400000, 1200000, 600000),
        count=5,
        columns=["AIRPORT_NAME"],
    )
    footer = json.loads(pq.read_metadata(out).metadata[b"bcdata"])
    assert footer["bounds"] and footer["query"] and footer["columns_selected"]
    _validate_footer(footer)


def test_hashes_in_metadata(airports, tmp_path):
    # live: hashes are recorded, and do not depend on how the file is encoded
    meta = json.loads(pq.read_metadata(airports).metadata[b"bcdata"])
    out = tmp_path / "airports_again.parquet"
    bcdata.to_parquet(AIRPORTS_PACKAGE, str(out), row_group_size=50, compression="snappy")
    again = json.loads(pq.read_metadata(out).metadata[b"bcdata"])
    assert meta["schema_hash"].startswith("sha256:")
    assert again["schema_hash"] == meta["schema_hash"]
    assert again["content_hash"] == meta["content_hash"]
    assert pq.read_metadata(out).num_row_groups > pq.read_metadata(airports).num_row_groups


def test_single_request_is_sorted(tmp_path, monkeypatch):
    # live: a download that fits in one request is still sorted, so features
    # arrive in the same order every time (keeping content_hash stable)
    from bcdata.wfs import BCWFS

    urls = []
    request = BCWFS._request_featurecollection

    def record(self, url, silent=False):
        urls.append(url)
        return request(self, url, silent=silent)

    monkeypatch.setattr(BCWFS, "_request_featurecollection", record)
    bcdata.to_parquet(AIRPORTS_TABLE, str(tmp_path / "airports.parquet"))
    assert len(urls) == 1
    assert "sortby=" in urls[0]


def test_columns(airports, tmp_path):
    # live: only the selected columns are written and hashed, and recorded
    out = tmp_path / "airport_names.parquet"
    bcdata.to_parquet(AIRPORTS_TABLE, str(out), columns=["AIRPORT_NAME", "locality"])
    assert pq.read_schema(out).names == ["airport_name", "locality", "geometry"]
    meta = json.loads(pq.read_metadata(out).metadata[b"bcdata"])
    assert meta["columns_selected"] == ["airport_name", "locality"]
    every = json.loads(pq.read_metadata(airports).metadata[b"bcdata"])
    assert every["columns_selected"] is None
    assert meta["feature_count"] == every["feature_count"]
    assert meta["schema_hash"] != every["schema_hash"]


def test_count_zero(tmp_path):
    # live: count=0 is a request for no features, not a failed download
    out = tmp_path / "zero.parquet"
    bcdata.to_parquet(AIRPORTS_TABLE, str(out), count=0)
    assert pq.read_metadata(out).num_rows == 0


def test_output_permissions(tmp_path):
    # the output gets the permissions of a normally created file, not mkstemp's 0600
    import os
    import stat

    from bcdata.parquet import _write_output

    src = tmp_path / "src.parquet"
    src.write_bytes(b"x")
    out = tmp_path / "sub" / "out.parquet"
    _write_output(str(src), str(out))
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o666 & ~umask
    assert out.read_bytes() == b"x"


def test_object_store_output_creates_no_directories(tmp_path, monkeypatch):
    from pyarrow import fs

    from bcdata.parquet import _write_output

    class FakeS3:
        type_name = "s3"

        def create_dir(self, *args, **kwargs):
            raise AssertionError("create_dir should not be called for object stores")

    copied = {}

    class FakeFileSystem:
        @staticmethod
        def from_uri(uri):
            return FakeS3(), uri.split("://")[1]

    monkeypatch.setattr(fs, "FileSystem", FakeFileSystem)
    monkeypatch.setattr(
        fs, "copy_files", lambda src, dst, destination_filesystem: copied.update(dst=dst)
    )
    src = tmp_path / "src.parquet"
    src.write_bytes(b"x")
    _write_output(str(src), "s3://bucket/top_level.parquet")
    _write_output(str(src), "s3://bucket/a/b/nested.parquet")
    assert copied["dst"] == "bucket/a/b/nested.parquet"


def test_integers_beyond_float64_fail():
    """numbers are read as float64, which holds whole numbers exactly only up to 2**53"""
    from bcdata.wfs import MAX_INTEGER, Columns

    assert MAX_INTEGER == 2**53 == 9_007_199_254_740_992
    # the largest is accepted, and is an integer column
    columns = Columns({"properties": {"BIG": "decimal"}})
    columns.arrays([{"BIG": MAX_INTEGER}, {"BIG": -MAX_INTEGER}, {"BIG": None}])
    assert "big" in columns.integer_columns()
    # one more fails the download, with the column and value named
    for value in (MAX_INTEGER + 1, -(MAX_INTEGER + 1)):
        with pytest.raises(ValueError, match=f"column big holds the whole number {value}"):
            Columns({"properties": {"BIG": "decimal"}}).arrays([{"BIG": value}])


def test_compression_level():
    from bcdata.parquet import ZSTD_LEVEL, _compression_level

    assert _compression_level("zstd", None) == ZSTD_LEVEL == 15
    assert _compression_level("ZSTD", None) == ZSTD_LEVEL
    assert _compression_level("zstd", 3) == 3
    # other codecs keep their default (snappy takes no level)
    assert _compression_level("snappy", None) is None
    assert _compression_level("lz4", None) is None


def test_gdal_metadata():
    import pyarrow as pa

    from bcdata.parquet import _gdal_metadata

    fields = [pa.field("id", pa.int64()), pa.field("code", pa.string())]
    # an integer primary key is named as GDAL's feature id (FID) column
    assert _gdal_metadata(fields, "id") == {"gdal:schema": json.dumps({"fid": "id"})}
    # GDAL FIDs are integers: no fid for other keys, or no key
    assert _gdal_metadata(fields, "code") == {}
    assert _gdal_metadata(fields, None) == {}
    assert _gdal_metadata(fields, "missing") == {}
    # column comments (empty ones and unknown columns left out), and the table comment
    meta = _gdal_metadata(
        fields,
        "code",
        {"id": "the id", "code": None, "other": "not a column"},
        "a table",
    )
    assert json.loads(meta["gdal:schema"]) == {"columns": {"id": {"comment": "the id"}}}
    assert json.loads(meta["gdal:metadata"]) == {"": {"DESCRIPTION": "a table"}}


def test_gdal_fid_and_comments(tmp_path):
    # live: a table with an integer primary key names it as the GDAL FID column, and
    # the table and column comments are recorded for GDAL
    out = tmp_path / "parks.parquet"
    bcdata.to_parquet("whse_admin_boundaries.clab_national_parks", str(out), count=2)
    meta = pq.read_metadata(out).metadata
    bcdata_meta = json.loads(meta[b"bcdata"])
    gdal_schema = json.loads(meta[b"gdal:schema"])
    assert gdal_schema["fid"] == "national_park_id" == bcdata_meta["primary_key"]
    commented = {k: v for k, v in bcdata_meta["columns"].items() if v}
    assert commented
    assert gdal_schema["columns"] == {k: {"comment": v} for k, v in commented.items()}
    description = json.loads(meta[b"gdal:metadata"])[""]["DESCRIPTION"]
    assert description == (bcdata_meta["comments"] or bcdata_meta["description"])
