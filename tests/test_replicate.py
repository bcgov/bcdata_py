"""Tests for replicate/replicate.py, against a local destination folder and an
in-memory object store (obstore MemoryStore, which like S3 or Azure has no folders).

Downloads are faked: each test provides the GeoDataFrame a download returns, written
with the "bcdata" footer metadata that bcdata.to_parquet adds.
"""

import importlib.util
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import geopandas as gpd
import obstore
import pandas as pd
import pyarrow
import pyarrow.parquet as pq
import pytest
from shapely.geometry import Point

pytest.importorskip("fit_changedetector")

_spec = importlib.util.spec_from_file_location(
    "replicate", Path(__file__).resolve().parent.parent / "replicate" / "replicate.py"
)
replicate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replicate)

TABLE = "whse_test.keyed"
HASHED = "whse_test.hashed"
TABLE_METADATA = {TABLE: {"primary_key": "id"}, HASHED: {"sort_key": "id"}}
CONFIG = {
    TABLE: {"schedule": "weekly", "keep_change_records": True},
    HASHED: {"schedule": "weekly", "hash_columns": ["name", "geometry"], "ignore_columns": ["id"]},
}
NOW = datetime(2026, 11, 24, 6, 0, tzinfo=UTC)


def gdf(ids, names, geoms=None, values=None):
    data = {"id": ids, "name": names}
    if values is not None:
        data["value"] = values
    if geoms is None:
        geoms = [Point(1000000 + i, 1000000) for i in ids]
    return gpd.GeoDataFrame(data, geometry=geoms, crs="EPSG:3005")


class FakeDownload:
    """Stands in for bcdata.to_parquet, writing the GeoDataFrame set for each table"""

    def __init__(self):
        self.data = {}
        # catalogue metadata written to each table's footer, {table: {field: value}}
        self.metadata = {}
        # download time written to the footer
        self.downloaded = NOW.isoformat()

    def __call__(self, table, out_path):
        df = self.data[table]
        df.to_parquet(out_path)
        meta = pq.read_metadata(out_path).metadata
        table_ = pq.read_table(out_path)
        content_hash = "sha256:" + str(hash(df.to_json()))
        bcdata_meta = {
            "content_hash": content_hash,
            "schema_hash": "sha256:schema",
            "feature_count": len(df),
            "downloaded": self.downloaded,
            "bcdata_version": "test",
            "description": "a test table",
            "comments": None,
            "columns": {"id": "the id", "name": "a name"},
            "catalogue": {"title": "Test table", "license": {"title": "OGL-BC"}},
            **self.metadata.get(table, {}),
        }
        pq.write_table(
            table_.replace_schema_metadata({**meta, b"bcdata": json.dumps(bcdata_meta)}),
            out_path,
        )
        return out_path


@pytest.fixture(params=["local", "memory"])
def dest(request, tmp_path):
    if request.param == "memory":
        return replicate.Destination("memory://mirror", store=obstore.store.MemoryStore())
    return replicate.Destination(str(tmp_path / "mirror"))


@pytest.fixture
def download():
    return FakeDownload()


def run(dest, download, now=NOW, **kwargs):
    return replicate.run(
        dest, CONFIG, download=download, table_metadata=TABLE_METADATA, now=now, **kwargs
    )


def read_table(dest, *parts):
    return pq.read_table(io.BytesIO(dest.read_bytes(*parts)))


def read_gdf(dest, *parts):
    return gpd.read_parquet(io.BytesIO(dest.read_bytes(*parts)))


def listed(dest, *parts):
    """Paths of the files under a folder of the destination"""
    prefix = dest.key(*parts)
    return [o["path"] for o in obstore.list(dest.store, prefix=prefix).collect()]


def manifest_tables(dest):
    return dest.read_json("manifest.json")["tables"]


def changes(dest, table):
    """Rows of a table's change log"""
    return [{**r, "_table": table} for r in read_table(dest, table, "changes.parquet").to_pylist()]


def records(dest, record):
    """The changed records file of a change log row"""
    return read_gdf(dest, record["_table"], *record["records_file"].split("/"))


# ---- configuration ----


def test_bundled_config_is_valid():
    config = replicate.load_config()
    assert "whse_fish.pscis_assessment_svw" in config


@pytest.mark.parametrize(
    "toml, message",
    [
        ('["whse_test.keyed"]\nschedule = "hourly"', "schedule must be one of"),
        ('["whse_test.keyed"]\nschedule = "weekly"\nhash_columns = ["a"]', "remove hash_columns"),
        ('["whse_test.hashed"]\nschedule = "weekly"', "add hash_columns"),
        ('["whse_test.hashed"]\nschedule = "weekly"\nhash_columns = []', "list of column names"),
        ('["whse_test.hashed"]\nschedule = "weekly"\nhash_columns = ["A"]', "lowercase"),
        ('["whse_test.keyed"]\nschedule = "weekly"\nquery = "x"', "Unknown field"),
        ('["whse_test.keyed"]\nschedule = "weekly"\nkeep_change_records = "yes"', "true or false"),
        ('["whse_test.keyed"]\nschedule = "weekly"\nrekey = 1', "true or false"),
        ('["WHSE_TEST.KEYED"]\nschedule = "weekly"', "lowercase"),
        (
            '["whse_test.keyed"]\nschedule = "weekly"\nallow_duplicates = true',
            "only with hash_columns",
        ),
        (
            '["whse_test.hashed"]\nschedule = "weekly"\nhash_columns = ["a"]\nallow_duplicates = 1',
            "true or false",
        ),
        ('["whse_test.keyed"]\nschedule = "weekly"\nignore_columns = ["id"]', "primary key"),
        (
            '["whse_test.hashed"]\nschedule = "weekly"\nhash_columns = ["a"]\nignore_columns = ["a"]',
            "both hash_columns and ignore_columns",
        ),
    ],
)
def test_config_errors(toml, message):
    with pytest.raises(replicate.ConfigError, match=message):
        replicate.load_config(toml, table_metadata=TABLE_METADATA)


def test_key_config_generated_key_column():
    # a key of attribute columns is their values, readable; a key with the geometry is
    # hashed
    table = "whse_test.hashed"
    values = replicate.key_config(table, {"schedule": "weekly", "hash_columns": ["a", "b"]}, {})
    assert values == replicate.KeyConfig(replicate.VALUE_KEY, ["a", "b"], [])
    with_geometry = replicate.key_config(
        table, {"schedule": "weekly", "hash_columns": ["a", "geometry"]}, {}
    )
    assert with_geometry.column == replicate.HASH_KEY


def test_is_due():
    fields = {"schedule": "weekly"}
    assert replicate.is_due(fields, None, NOW)
    checked = {"checked": (NOW - timedelta(days=3)).isoformat()}
    assert not replicate.is_due(fields, checked, NOW)
    # checked a little after the start of last week's run: still due this week
    checked = {"checked": (NOW - timedelta(days=7) + timedelta(minutes=20)).isoformat()}
    assert replicate.is_due(fields, checked, NOW)


# ---- replication ----


def test_initial_unchanged_changed(dest, download):
    download.data = {
        TABLE: gdf([1, 2, 3], ["a", "b", "c"]),
        HASHED: gdf([1, 2], ["a", "b"]),
    }
    assert run(dest, download) == {}
    assert dest.exists(TABLE, f"{TABLE}.parquet")
    state = manifest_tables(dest)
    assert state[TABLE]["status"] == "initial"
    assert changes(dest, TABLE)[0]["kind"] == "initial"

    # not due again within the week
    later = NOW + timedelta(days=1)
    assert run(dest, download, now=later) == {}
    assert manifest_tables(dest)[TABLE]["checked"] == state[TABLE]["checked"]

    # due, same data: no new change record
    later = NOW + timedelta(days=7)
    assert run(dest, download, now=later) == {}
    assert manifest_tables(dest)[TABLE]["status"] == "unchanged"
    assert len(changes(dest, TABLE)) == 1

    # changed: 2 modified, 3 deleted, 4 added
    download.data[TABLE] = gdf([1, 2, 4], ["a", "B", "d"])
    later = NOW + timedelta(days=14)
    assert run(dest, download, now=later) == {}
    record = changes(dest, TABLE)[-1]
    assert record["kind"] == "changed"
    assert record["data_changed"]
    assert record["_commit_timestamp"] == later
    assert (record["key_column"], record["key_generated"]) == ("id", False)
    assert record["hash_columns"] is None
    assert not record["allow_duplicates"]
    assert (record["previous_feature_count"], record["current_feature_count"]) == (3, 3)
    assert (record["inserted"], record["deleted"], record["updated"]) == (1, 1, 1)
    assert record["unchanged"] == 1
    assert record["inserted_keys"] == [4]
    assert record["deleted_keys"] == [3]
    assert record["updated_keys"] == [2]
    assert record["records_file"] == "changes/20261208T060000Z.parquet"
    rows = records(dest, record)
    assert list(rows.columns) == ["id", "name", "geometry", "_change_type", "_commit_timestamp"]
    # ordered by type, then key, preimage before postimage
    assert list(zip(rows["_change_type"], rows["id"], rows["name"])) == [
        ("insert", 4, "d"),
        ("delete", 3, "c"),
        ("update_preimage", 2, "b"),
        ("update_postimage", 2, "B"),
    ]
    assert (rows["_commit_timestamp"] == later).all()
    # changes.json: the log without the keys, readable
    summary = dest.read_json(TABLE, "changes.json")
    assert summary["table"] == TABLE
    assert [c["kind"] for c in summary["changes"]] == ["initial", "changed"]
    last = summary["changes"][-1]
    assert last["_commit_timestamp"] == later.isoformat()
    assert (last["inserted"], last["deleted"], last["updated"]) == (1, 1, 1)
    assert last["records_file"] == "changes/20261208T060000Z.parquet"
    assert not any(k.endswith("_keys") or k.startswith("duplicate_keys") for k in last)
    assert list(last)[:2] == ["_commit_timestamp", "kind"]  # log column order
    # the mirror is the new download
    assert len(read_gdf(dest, TABLE, f"{TABLE}.parquet")) == 3


def test_generated_key(dest, download):
    download.data = {HASHED: gdf([1, 2, 3], ["a", "b", "c"])}
    run(dest, download, tables=[HASHED])
    # ids regenerated, one record renamed (hash changes: deleted + new), one moved
    download.data[HASHED] = gdf(
        [11, 12, 13],
        ["a", "x", "c"],
        geoms=[Point(1000001, 1000000), Point(1000002, 1000000), Point(5, 5)],
    )
    assert run(dest, download, now=NOW + timedelta(days=7), tables=[HASHED]) == {}
    record = changes(dest, HASHED)[-1]
    assert record["key_generated"]
    assert record["key_column"] == replicate.HASH_KEY
    assert record["hash_columns"] == ["name", "geometry"]
    # a unchanged (only its regenerated id differs), b->x and c moved: deleted + new
    assert record["unchanged"] == 1
    assert (record["inserted"], record["deleted"]) == (2, 2)
    # the mirror file has no generated key
    assert replicate.HASH_KEY not in read_gdf(dest, HASHED, f"{HASHED}.parquet").columns
    # keep_change_records defaults to false: keys (hashes) recorded, but no changed records
    assert [len(record[f"{t}_keys"]) for t in ("inserted", "deleted", "updated")] == [2, 2, 0]
    assert all(isinstance(k, str) for k in record["inserted_keys"])
    assert record["records_file"] is None
    assert listed(dest, HASHED, "changes") == []
    assert record["duplicate_keys_previous"] is None
    # the log has a row for each change, the initial load first
    assert [r["kind"] for r in changes(dest, HASHED)] == ["initial", "changed"]
    assert changes(dest, HASHED)[0]["inserted_keys"] is None


def test_regenerated_id_not_ignored_by_default(dest, download):
    # without ignore_columns, a regenerated id is a real attribute change
    config = {HASHED: {"schedule": "weekly", "hash_columns": ["name", "geometry"]}}
    download.data = {HASHED: gdf([1, 2], ["a", "b"])}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA}
    replicate.run(dest, config, now=NOW, **kwargs)
    download.data[HASHED] = gdf(
        [11, 12], ["a", "b"], geoms=[Point(1000001, 1000000), Point(1000002, 1000000)]
    )
    replicate.run(dest, config, now=NOW + timedelta(days=7), **kwargs)
    assert changes(dest, HASHED)[-1]["updated"] == 2


def test_generated_key_null_geometry(dest, download):
    download.data = {HASHED: gdf([1, 2], ["a", "b"], geoms=[Point(1, 1), None])}
    run(dest, download, tables=[HASHED])
    download.data[HASHED] = gdf([1, 2], ["a", "c"], geoms=[Point(1, 1), None])
    run(dest, download, now=NOW + timedelta(days=7), tables=[HASHED])
    record = changes(dest, HASHED)[-1]
    assert record["dropped_null_geometry_previous"] == 1
    assert record["dropped_null_geometry_current"] == 1


def test_int_float_flip(dest, download):
    # bcdata writes a numeric column as int64 only when every value is whole
    download.data = {TABLE: gdf([1, 2], ["a", "b"], values=[1, 2])}
    run(dest, download, tables=[TABLE])
    download.data[TABLE] = gdf([1, 2], ["a", "b"], values=[1.0, 2.5])
    assert run(dest, download, now=NOW + timedelta(days=7), tables=[TABLE]) == {}
    record = changes(dest, TABLE)[-1]
    assert json.loads(record["columns_retyped"]) == {"value": ["int64", "double"]}
    retyped = dest.read_json(TABLE, "changes.json")["changes"][-1]["columns_retyped"]
    assert retyped == {"value": ["int64", "double"]}
    assert record["columns_added"] == record["columns_removed"] == []
    assert record["updated"] == 1
    assert record["unchanged"] == 1


@pytest.mark.parametrize("hash_columns", [["value"], ["name", "value"], ["id", "value"]])
def test_generated_key_ignores_inferred_type(dest, download, hash_columns):
    # bcdata infers int64 or double per download: a whole number hashes the same
    config = {HASHED: {"schedule": "weekly", "hash_columns": hash_columns}}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA, "tables": [HASHED]}
    # the first diff compares two int64 files, so 3 is logged with the key of an
    # integer column
    download.data = {HASHED: gdf([1, 2], ["a", "b"], values=[1, 2])}
    replicate.run(dest, config, now=NOW, **kwargs)
    download.data[HASHED] = gdf([1, 2], ["a", "b"], values=[1, 3])
    replicate.run(dest, config, now=NOW + timedelta(days=7), **kwargs)
    first = changes(dest, HASHED)[-1]
    assert (first["inserted"], first["deleted"], first["unchanged"]) == (1, 1, 1)
    # then int64 to double: 1 still matches 1.0, and 3 is deleted under the key it
    # was inserted with
    download.data[HASHED] = gdf([1, 2], ["a", "b"], values=[1.0, 2.5])
    replicate.run(dest, config, now=NOW + timedelta(days=14), **kwargs)
    second = changes(dest, HASHED)[-1]
    assert (second["inserted"], second["deleted"], second["unchanged"]) == (1, 1, 1)
    assert second["deleted_keys"] == first["inserted_keys"]


def test_failure_does_not_stop_other_tables(dest, download):
    download.data = {HASHED: gdf([1], ["a"])}  # no data for TABLE: its download fails
    failures = run(dest, download)
    assert list(failures) == [TABLE]
    state = manifest_tables(dest)
    assert state[HASHED]["status"] == "initial"
    # a failed table is listed with its error, but not checked (still due)
    assert state[TABLE]["last_failure"] == {
        "time": NOW.isoformat(),
        "error": failures[TABLE].splitlines()[0],
    }
    assert "checked" not in state[TABLE]
    assert "path" not in state[TABLE]

    # fixed: the failure is cleared
    download.data[TABLE] = gdf([1], ["a"])
    assert run(dest, download, now=NOW + timedelta(hours=1)) == {}
    assert "last_failure" not in manifest_tables(dest)[TABLE]


def test_failed_tables_file(tmp_path):
    # read back by the workflow's retry job as its --tables
    path = tmp_path / "failed.txt"
    replicate.write_failed_tables({TABLE: "error", HASHED: "error"}, path)
    assert path.read_text() == f"{HASHED},{TABLE}\n"


def test_download_check_error_retried(dest, download):
    calls = []

    def flaky(table, out_path):
        calls.append(table)
        if len(calls) == 1:
            raise replicate.DownloadCheckError("edited during download")
        return download(table, out_path)

    download.data = {TABLE: gdf([1], ["a"])}
    assert run(dest, flaky, tables=[TABLE]) == {}
    assert len(calls) == 2


def test_unknown_table(dest, download):
    with pytest.raises(replicate.ConfigError, match="Not in replication.toml"):
        run(dest, download, tables=["whse_test.other"])


def test_modified_geometry_keeps_previous(dest, download):
    download.data = {TABLE: gdf([1], ["a"], geoms=[Point(1, 1)])}
    run(dest, download, tables=[TABLE])
    download.data[TABLE] = gdf([1], ["a"], geoms=[Point(2, 2)])
    run(dest, download, now=NOW + timedelta(days=7), tables=[TABLE])
    rows = records(dest, changes(dest, TABLE)[-1]).set_index("_change_type")
    assert rows.loc["update_preimage", "geometry"] == Point(1, 1)
    assert rows.loc["update_postimage", "geometry"] == Point(2, 2)


def test_duplicates_allowed(dest, download):
    # two records with the same hashed values can't be paired between files:
    # the first is compared, the second only counted
    config = {HASHED: {**CONFIG[HASHED], "allow_duplicates": True, "keep_change_records": True}}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA, "tables": [HASHED]}
    download.data = {HASHED: gdf([1, 2, 3], ["a", "a", "b"], geoms=[Point(1, 1)] * 3)}
    assert replicate.run(dest, config, now=NOW, **kwargs) == {}
    download.data[HASHED] = gdf([1, 2, 3], ["a", "a", "c"], geoms=[Point(1, 1)] * 3)
    assert replicate.run(dest, config, now=NOW + timedelta(days=7), **kwargs) == {}
    record = changes(dest, HASHED)[-1]
    assert record["allow_duplicates"]
    counts = ("inserted", "deleted", "updated", "unchanged", "duplicates")
    assert [record[c] for c in counts] == [1, 1, 0, 1, 2]
    # each file's uncompared duplicate is listed by its key (the hash of "a")
    assert len(record["duplicate_keys_previous"]) == len(record["duplicate_keys_current"]) == 1
    assert record["duplicate_keys_previous"] == record["duplicate_keys_current"]
    # duplicates are counted, not written as changes
    rows = records(dest, record)
    assert sorted(rows["_change_type"]) == ["delete", "insert"]


def test_duplicates_not_allowed(dest, download):
    # by default a generated key that isn't unique fails the table - on any
    # download, including the first
    download.data = {HASHED: gdf([1, 2], ["a", "a"], geoms=[Point(1, 1)] * 2)}
    failures = run(dest, download, tables=[HASHED])
    assert "DuplicateKeyError" in failures[HASHED]
    assert "allow_duplicates" in failures[HASHED]
    assert not dest.exists(HASHED, f"{HASHED}.parquet")


def test_key_type_change_keeps_log(dest, download):
    # switching a table from its integer primary key to hash_columns: the earlier
    # rows' keys are converted to strings, and the history stays in one log
    download.data = {TABLE: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[TABLE])
    download.data[TABLE] = gdf([1, 2], ["a", "c"])
    run(dest, download, now=NOW + timedelta(days=7), tables=[TABLE])
    assert changes(dest, TABLE)[-1]["updated_keys"] == [2]

    config = {TABLE: {"schedule": "weekly", "hash_columns": ["name"], "rekey": True}}
    kwargs = {"download": download, "table_metadata": {TABLE: {}}, "tables": [TABLE]}
    download.data[TABLE] = gdf([1, 2], ["a", "d"])
    assert replicate.run(dest, config, now=NOW + timedelta(days=14), **kwargs) == {}
    rows = changes(dest, TABLE)
    assert [r["key_column"] for r in rows] == ["id", "id", replicate.VALUE_KEY]
    assert [r["rekeyed"] for r in rows] == [False, False, True]
    assert rows[1]["updated_keys"] == ["2"]
    assert (rows[2]["inserted_keys"], rows[2]["deleted_keys"]) == (['["d"]'], ['["c"]'])
    log_schema = read_table(dest, TABLE, "changes.parquet").schema
    assert log_schema.field("updated_keys").type == pyarrow.list_(pyarrow.string())


def test_rekey(dest, download, caplog):
    # editing hash_columns changes every generated key: once keys are logged, refused
    # without rekey
    download.data = {HASHED: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[HASHED])
    download.data[HASHED] = gdf([1, 2], ["a", "x"])
    run(dest, download, now=NOW + timedelta(days=7), tables=[HASHED])
    assert changes(dest, HASHED)[-1]["inserted_keys"]
    edited = {HASHED: {**CONFIG[HASHED], "hash_columns": ["name"]}}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA, "tables": [HASHED]}
    download.data[HASHED] = gdf([1, 2], ["a", "c"])
    failures = replicate.run(dest, edited, now=NOW + timedelta(days=14), **kwargs)
    assert "RekeyError" in failures[HASHED]
    assert "rekey = true" in failures[HASHED]
    assert len(changes(dest, HASHED)) == 2
    assert read_gdf(dest, HASHED, f"{HASHED}.parquet")["name"].tolist() == ["a", "x"]

    # accepted with rekey: the diff uses the new key for both files
    edited[HASHED]["rekey"] = True
    assert replicate.run(dest, edited, now=NOW + timedelta(days=14), **kwargs) == {}
    row = changes(dest, HASHED)[-1]
    assert row["rekeyed"]
    assert row["hash_columns"] == ["name"]
    assert (row["inserted"], row["deleted"], row["unchanged"]) == (1, 1, 1)

    # left set once the key is logged: a warning, not a rekey
    download.data[HASHED] = gdf([1, 2], ["a", "d"])
    assert replicate.run(dest, edited, now=NOW + timedelta(days=21), **kwargs) == {}
    assert not changes(dest, HASHED)[-1]["rekeyed"]
    assert "rekey is set but the key is unchanged" in caplog.text


def test_failed_log_leaves_no_records_file(dest, download, monkeypatch):
    download.data = {TABLE: gdf([1], ["a"])}
    run(dest, download, tables=[TABLE])
    download.data[TABLE] = gdf([1], ["b"])

    def fail(*args):
        raise OSError("log failed")

    monkeypatch.setattr(replicate, "append_change_log", fail)
    assert "log failed" in run(dest, download, now=NOW + timedelta(days=7), tables=[TABLE])[TABLE]
    assert listed(dest, TABLE, "changes") == []
    assert len(changes(dest, TABLE)) == 1
    # the mirror is unchanged
    assert read_gdf(dest, TABLE, f"{TABLE}.parquet")["name"].tolist() == ["a"]


def test_metadata_changed(dest, download):
    download.data = {TABLE: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[TABLE])
    assert changes(dest, TABLE)[0]["metadata_changed"] is None

    # the catalogue record is edited, the records are not
    later = NOW + timedelta(days=7)
    download.metadata[TABLE] = {
        "catalogue": {"title": "Test table", "license": {"title": "Access Only"}},
        "columns": {"id": "the id", "name": "the name"},
    }
    assert run(dest, download, now=later, tables=[TABLE]) == {}
    state = manifest_tables(dest)[TABLE]
    assert state["status"] == "metadata"
    assert state["changed"] == later.isoformat()
    record = changes(dest, TABLE)[-1]
    assert record["kind"] == "metadata"
    assert not record["data_changed"]
    assert record["metadata_changed"] == ["columns", "catalogue"]
    assert record["previous_content_hash"] == record["current_content_hash"]
    assert record["inserted"] is None
    assert record["records_file"] is None
    assert listed(dest, TABLE, "changes") == []
    # the mirror's footer is the new one
    footer = dest.read_bcdata_metadata(TABLE, f"{TABLE}.parquet")
    assert footer["catalogue"]["license"]["title"] == "Access Only"
    assert dest.read_json(TABLE, "changes.json")["changes"][-1]["metadata_changed"] == [
        "columns",
        "catalogue",
    ]

    # checked again, nothing new
    run(dest, download, now=later + timedelta(days=7), tables=[TABLE])
    assert manifest_tables(dest)[TABLE]["status"] == "unchanged"
    assert len(changes(dest, TABLE)) == 2

    # data and metadata changed together: one changed row naming both
    download.data[TABLE] = gdf([1, 2], ["a", "B"])
    download.metadata[TABLE]["description"] = "edited"
    run(dest, download, now=later + timedelta(days=14), tables=[TABLE])
    record = changes(dest, TABLE)[-1]
    assert record["kind"] == "changed"
    assert record["metadata_changed"] == ["description"]
    assert record["updated_keys"] == [2]


def test_catalogue_unavailable(dest, download):
    download.data = {TABLE: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[TABLE])

    # the catalogue lookup fails: to_parquet writes the file without its metadata
    download.metadata[TABLE] = {"description": None, "columns": {}, "catalogue": None}
    later = NOW + timedelta(days=7)
    assert run(dest, download, now=later, tables=[TABLE]) == {}
    assert manifest_tables(dest)[TABLE]["status"] == "unchanged"
    assert len(changes(dest, TABLE)) == 1

    # the records changed too: fail rather than replace the mirror's metadata
    download.data[TABLE] = gdf([1, 2], ["a", "B"])
    failures = run(dest, download, now=later + timedelta(days=7), tables=[TABLE])
    assert failures[TABLE].startswith("CatalogueMissingError")
    assert len(changes(dest, TABLE)) == 1
    footer = dest.read_bcdata_metadata(TABLE, f"{TABLE}.parquet")
    assert footer["catalogue"]["title"] == "Test table"
    assert read_gdf(dest, TABLE, f"{TABLE}.parquet")["name"].tolist() == ["a", "b"]

    # catalogue back: the change is logged
    del download.metadata[TABLE]
    assert run(dest, download, now=later + timedelta(days=8), tables=[TABLE]) == {}
    assert changes(dest, TABLE)[-1]["updated_keys"] == [2]


def test_metadata_change_checks_key(dest, download):
    # a metadata row records the key too, so a key edit still needs rekey
    download.data = {HASHED: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[HASHED])
    download.data[HASHED] = gdf([1, 2], ["a", "x"])
    run(dest, download, now=NOW + timedelta(days=7), tables=[HASHED])
    download.metadata[HASHED] = {"description": "edited"}
    edited = {HASHED: {**CONFIG[HASHED], "hash_columns": ["name"]}}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA, "tables": [HASHED]}
    failures = replicate.run(dest, edited, now=NOW + timedelta(days=14), **kwargs)
    assert "RekeyError" in failures[HASHED]
    assert len(changes(dest, HASHED)) == 2


def test_key_change_before_keys_logged(dest, download):
    # a key change with only the initial row logged (no keys) needs no rekey
    download.data = {HASHED: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[HASHED])
    edited = {HASHED: {**CONFIG[HASHED], "hash_columns": ["name"]}}
    kwargs = {"download": download, "table_metadata": TABLE_METADATA, "tables": [HASHED]}
    download.data[HASHED] = gdf([1, 2], ["a", "c"])
    assert replicate.run(dest, edited, now=NOW + timedelta(days=7), **kwargs) == {}
    row = changes(dest, HASHED)[-1]
    assert not row["rekeyed"]
    assert (row["key_column"], row["hash_columns"]) == (replicate.VALUE_KEY, ["name"])
    assert (row["inserted_keys"], row["deleted_keys"]) == (['["c"]'], ['["b"]'])


def test_value_keys(dest, download):
    # a key generated from attribute columns is logged as readable values: a JSON array
    # of the key columns, the same as DuckDB's json_array()
    table = "whse_test.values"
    config = {table: {"schedule": "weekly", "hash_columns": ["id", "name"]}}
    kwargs = {"download": download, "table_metadata": {table: {}}, "tables": [table]}
    download.data = {table: gdf([1, 2, 3], ["a", "b", "c"], values=[1.0, 2.0, 3.0])}
    assert replicate.run(dest, config, now=NOW, **kwargs) == {}
    download.data[table] = gdf([1, 2, 4], ["a", "b", 'd "q"'], values=[1.0, 2.5, 4.0])
    assert replicate.run(dest, config, now=NOW + timedelta(days=7), **kwargs) == {}
    row = changes(dest, table)[-1]
    assert row["key_column"] == replicate.VALUE_KEY
    assert row["updated_keys"] == ['[2,"b"]']
    assert row["deleted_keys"] == ['[3,"c"]']
    assert row["inserted_keys"] == ['[4,"d \\"q\\""]']
    with duckdb.connect() as con:
        assert (
            con.sql("SELECT json_array(4, 'd \"q\"')").fetchall()[0][0] == (row["inserted_keys"][0])
        )


def test_key_values():
    # the same JSON whatever type bcdata inferred for a numeric column, and dates as ISO
    import datetime

    ints = pd.Series([1, 2, None], dtype="Int64")
    floats = pd.Series([1.0, 2.0, None])
    assert replicate._key_values(ints) == replicate._key_values(floats) == [1, 2, None]
    assert replicate._key_values(pd.Series([2.5])) == [2.5]
    dates = pd.Series([datetime.date(2026, 12, 1), None], dtype=object)
    assert replicate._key_values(dates) == ["2026-12-01", None]
    df = gdf([1, 1], ["a", "a"])
    with pytest.raises(ValueError, match="repeat the key values"):
        replicate.add_value_key(df, ["id", "name"], allow_duplicates=False)
    keys = replicate.add_value_key(df, ["id", "name"], allow_duplicates=True)[replicate.VALUE_KEY]
    assert keys.tolist() == ['[1,"a"]', '[1,"a"]']


def test_hash_changed_data_unchanged(dest, download):
    # eg a bcdata upgrade changes how files are written: every hash changes once
    download.data = {TABLE: gdf([1], ["a"])}
    run(dest, download, tables=[TABLE])
    data = dest.read_bytes(TABLE, f"{TABLE}.parquet")
    t = pq.read_table(io.BytesIO(data))
    meta = pq.read_metadata(io.BytesIO(data)).metadata
    bcdata_meta = json.loads(meta[b"bcdata"])
    bcdata_meta["content_hash"] = "sha256:other"
    buf = io.BytesIO()
    pq.write_table(t.replace_schema_metadata({**meta, b"bcdata": json.dumps(bcdata_meta)}), buf)
    obstore.put(dest.store, f"{TABLE}/{TABLE}.parquet", buf.getvalue())
    run(dest, download, now=NOW + timedelta(days=7), tables=[TABLE])
    record = changes(dest, TABLE)[-1]
    assert record["kind"] == "changed"
    assert not record["data_changed"]
    assert record["records_file"] is None


def test_destination_footer_only(dest):
    # the footer is read with range requests, not a download of the whole file
    buf = io.BytesIO()
    pq.write_table(
        pyarrow.table({"a": range(1000)}).replace_schema_metadata({"bcdata": '{"x": 1}'}), buf
    )
    obstore.put(dest.store, "t.parquet", buf.getvalue())
    assert dest.read_bcdata_metadata("t.parquet") == {"x": 1}
    assert dest.read_bcdata_metadata("missing.parquet") is None
    # not parquet, shorter than the footer, and a footer longer than the file
    for data in (b"not a parquet file", b"PAR1", b"PAR1" + (999).to_bytes(4, "little") + b"PAR1"):
        obstore.put(dest.store, "not.parquet", data)
        with pytest.raises(ValueError, match="not a parquet file"):
            dest.read_bcdata_metadata("not.parquet")


# ---- validation ----


class FakeWFS:
    """list_tables and _get_schemas of bcdata.wfs.BCWFS (uppercase names)"""

    def __init__(self, schemas):
        self.schemas = schemas

    def list_tables(self):
        return list(self.schemas)

    def _get_schemas(self, tables):
        return {t: self.schemas[t] for t in tables}


VALIDATE_WFS = FakeWFS(
    {
        TABLE.upper(): {"properties": {"ID": {}, "NAME": {}}},
        HASHED.upper(): {"properties": {"ID": {}, "NAME": {}}},
    }
)


def test_find_config_problems_valid():
    toml = (
        f'["{TABLE}"]\nschedule = "weekly"\n'
        f'["{HASHED}"]\nschedule = "weekly"\nhash_columns = ["name", "geometry"]\n'
        'ignore_columns = ["id"]'
    )
    problems = replicate.find_config_problems(toml, TABLE_METADATA, VALIDATE_WFS)
    assert problems == []


def test_find_config_problems():
    toml = (
        f'["{HASHED}"]\nschedule = "weekly"\nhash_columns = ["name", "missing"]\n'
        'ignore_columns = ["gone"]\n'
        '["whse_test.removed"]\nschedule = "weekly"'
    )
    metadata = {**TABLE_METADATA, "whse_test.removed": {"primary_key": "id"}}
    problems = replicate.find_config_problems(toml, metadata, VALIDATE_WFS)
    assert problems == [
        (HASHED, "hash_columns `missing` not found in table"),
        (HASHED, "ignore_columns `gone` not found in table"),
        ("whse_test.removed", "table not available via WFS"),
    ]


def test_find_config_problems_invalid_config():
    toml = f'["{TABLE}"]\nschedule = "hourly"'
    problems = replicate.find_config_problems(toml, TABLE_METADATA, VALIDATE_WFS)
    assert len(problems) == 1
    assert problems[0][0] == "replicate/replication.toml"
    assert "schedule must be one of" in problems[0][1]


def test_write_problems_report(tmp_path):
    path = tmp_path / "report.md"
    replicate.write_problems_report([(TABLE, "table not available via WFS")], path)
    text = path.read_text()
    assert "1 problem(s)" in text
    assert f"| `{TABLE}` | table not available via WFS |" in text


# ---- manifest ----


def test_content_types(download):
    # a local folder has no content types; an object store gets them
    dest = replicate.Destination("memory://mirror", store=obstore.store.MemoryStore())
    download.data = {TABLE: gdf([1, 2, 3], ["a", "b", "c"])}
    run(dest, download, tables=[TABLE])
    for path, content_type in [
        ("manifest.json", "application/json"),
        (f"{TABLE}/changes.json", "application/json"),
        (f"{TABLE}/changes.parquet", "application/vnd.apache.parquet"),
        (f"{TABLE}/{TABLE}.parquet", "application/vnd.apache.parquet"),
    ]:
        attributes = obstore.get(dest.store, path).attributes
        assert attributes["Content-Type"] == content_type, path


def test_manifest(dest, download):
    download.data = {TABLE: gdf([1, 2, 3], ["a", "b", "c"]), HASHED: gdf([1], ["a"])}
    run(dest, download)
    manifest = dest.read_json("manifest.json")
    assert manifest["manifest_version"] == replicate.MANIFEST_VERSION
    assert manifest["updated"] == NOW.isoformat()
    assert list(manifest["tables"]) == sorted([TABLE, HASHED])
    entry = manifest["tables"][TABLE]
    # paths are relative to the manifest
    assert entry["path"] == f"{TABLE}/{TABLE}.parquet"
    assert entry["changes"] == f"{TABLE}/changes.json"
    assert dest.exists(*entry["path"].split("/"))
    head = obstore.head(dest.store, entry["path"])
    assert entry["size"] == head["size"]
    assert entry["etag"] == head["e_tag"]
    assert dest.exists(*entry["changes"].split("/"))
    footer = dest.read_bcdata_metadata(TABLE, f"{TABLE}.parquet")
    assert entry["content_hash"] == footer["content_hash"]
    assert entry["downloaded"] == footer["downloaded"]
    assert entry["feature_count"] == 3
    assert entry["title"] == "Test table"
    assert entry["license"] == {"title": "OGL-BC"}
    assert entry["geometry_types"] == ["Point"]
    assert entry["bbox"] == [1000001.0, 1000000.0, 1000003.0, 1000000.0]
    assert entry["replicated"] is True
    assert entry["status"] == "initial"
    assert entry["checked"] == entry["changed"] == NOW.isoformat()


def test_manifest_unchanged_keeps_file_fields(dest, download):
    download.data = {TABLE: gdf([1, 2], ["a", "b"])}
    run(dest, download, tables=[TABLE])
    first = manifest_tables(dest)[TABLE]
    # same records, downloaded later: the mirror file isn't replaced, so its fields
    # (eg downloaded) stay those of the file in the mirror
    download.downloaded = (NOW + timedelta(days=7)).isoformat()
    later = NOW + timedelta(days=7)
    run(dest, download, now=later, tables=[TABLE])
    entry = manifest_tables(dest)[TABLE]
    assert entry["status"] == "unchanged"
    assert entry["checked"] == later.isoformat()
    assert entry["changed"] == first["changed"]
    assert entry["downloaded"] == first["downloaded"]
    assert entry["etag"] == first["etag"]


def test_manifest_retired_table(dest, download):
    download.data = {TABLE: gdf([1], ["a"]), HASHED: gdf([1], ["a"])}
    run(dest, download)
    # HASHED is removed from replication.toml: still listed, marked not replicated
    config = {TABLE: CONFIG[TABLE]}
    replicate.run(
        dest, config, download=download, table_metadata=TABLE_METADATA, now=NOW + timedelta(days=1)
    )
    tables = manifest_tables(dest)
    assert tables[HASHED]["replicated"] is False
    assert tables[HASHED]["path"] == f"{HASHED}/{HASHED}.parquet"
    assert tables[TABLE]["replicated"] is True
    # added back
    run(dest, download, now=NOW + timedelta(days=7))
    assert manifest_tables(dest)[HASHED]["replicated"] is True


def test_manifest_version_mismatch(dest):
    dest.write_json({"manifest_version": 99, "tables": {}}, "manifest.json")
    with pytest.raises(ValueError, match="manifest_version 99"):
        replicate.run(dest, CONFIG, table_metadata=TABLE_METADATA, now=NOW)


def test_change_files_compression(dest, download):
    # the change log and change records files are zstd, like the mirror files
    download.data = {TABLE: gdf([1, 2, 3], ["a", "b", "c"])}
    run(dest, download)
    download.data[TABLE] = gdf([1, 2, 4], ["a", "B", "d"])
    run(dest, download, now=NOW + timedelta(days=14))
    record = changes(dest, TABLE)[-1]
    for parts in [(TABLE, "changes.parquet"), (TABLE, *record["records_file"].split("/"))]:
        meta = pq.read_metadata(io.BytesIO(dest.read_bytes(*parts)))
        assert meta.row_group(0).column(0).compression == "ZSTD", parts


def test_change_records_geoparquet(dest, download):
    # change records files are GeoParquet 2.0 with the native geometry type, like
    # the mirror files (geopandas' to_parquet would write GeoParquet 1.1)
    download.data = {TABLE: gdf([1, 2, 3], ["a", "b", "c"])}
    run(dest, download)
    download.data[TABLE] = gdf([1, 2, 4], ["a", "B", "d"])
    run(dest, download, now=NOW + timedelta(days=14))
    record = changes(dest, TABLE)[-1]
    f = pq.ParquetFile(io.BytesIO(dest.read_bytes(TABLE, *record["records_file"].split("/"))))
    geo = json.loads(f.metadata.metadata[b"geo"])
    assert geo["version"] == "2.0.0"
    assert geo["primary_column"] == "geometry"
    column = geo["columns"]["geometry"]
    assert column["geometry_types"] == ["Point"]
    assert column["crs"]["id"] == {"authority": "EPSG", "code": 3005}
    assert len(column["bbox"]) == 4
    geometry = f.schema.column(f.schema.names.index("geometry"))
    assert str(geometry.logical_type).startswith("Geometry(")
    # column order is kept, and the file reads back with geopandas
    assert f.schema.names == ["id", "name", "geometry", "_change_type", "_commit_timestamp"]
    rows = records(dest, record)
    assert rows.crs.to_epsg() == 3005
    assert len(rows) == 4
