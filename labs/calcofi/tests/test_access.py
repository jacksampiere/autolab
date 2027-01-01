import json
import warnings
from datetime import date

import pandas as pd
import pytest

import calcofi

pytestmark = pytest.mark.filterwarnings("ignore::calcofi.KnownIssueWarning")


def test_datasets_reports_rows_and_dates(prepared):
    listed = calcofi.datasets().set_index("dataset")
    assert listed.loc["cast", "rows"] == 4
    assert listed.loc["bottle", "first_date"] == date(1965, 1, 2)
    assert listed.loc["zooplankton", "last_date"] == date(1995, 4, 6)


def test_schema_describes_columns(prepared):
    schema = calcofi.schema("bottle").set_index("column")
    assert schema.loc["Salnty", "non_missing"] == 2
    assert schema.loc["Salnty", "accompanied_by"] == "S_qual"
    assert schema.loc["Oxy_umol_kg", "source"] == "Bottle.csv: Oxy_µmol/Kg"


def test_measurements_carry_identifiers_record_type_and_flags(prepared):
    result = calcofi.query("bottle", ["T_degC"])
    assert list(result.columns) == [
        "Btl_Cnt",
        "Cst_Cnt",
        "RecInd",
        "T_degC",
        "T_qual",
        "known_issues",
    ]
    assert result["RecInd"].tolist() == [3, 5, 6, 7, 3, 3, 3]


def test_volume_carries_effort_and_gear(prepared):
    result = calcofi.query("zooplankton", ["TotalPlankton"])
    assert {"NetId", "TowId", "NetSide", "TowType", "Vol"} <= set(result.columns)
    assert result["TotalPlankton"].tolist()[0] == 50
    assert pd.isna(result["TotalPlankton"].tolist()[1])


@pytest.mark.parametrize(
    ("dataset", "where", "keys"),
    [
        ("bottle", "Cruise_ID = '1995-04-06-C-31JD'", [10, 11, 12, 13]),
        ("bottle", "Date BETWEEN '1965-01-01' AND '1965-12-31'", [20]),
        ("bottle", "Rpt_Line = 93.3 AND Rpt_Sta = 26.7 AND Depthm < 10", [10]),
        ("bottle", "RecInd IN (3, 5) AND Cst_Cnt = 1 -- observed", [10, 11]),
        ("cast", "datetime_utc IS NULL AND Date < '1970-01-01'", [2]),
        ("zooplankton", "Cruise = '199504' AND TotalPlankton IS NOT NULL", ["N1"]),
    ],
)
def test_filters(prepared, dataset, where, keys):
    key = calcofi.datasets().set_index("dataset").loc[dataset, "key"]
    assert calcofi.query(dataset, where=where)[key].tolist() == keys


def test_times_and_original_values_are_preserved(prepared):
    cast = calcofi.query("cast", ["datetime_utc"], where="Cst_Cnt = 1").iloc[0]
    assert cast["datetime_utc"] == pd.Timestamp("1995-04-06 18:49")
    tow = calcofi.query("zooplankton", ["TowStartTime"]).iloc[0]
    assert tow["TowStartTime"] == pd.Timestamp("1995-04-06 20:20")
    bottle = calcofi.query("bottle", ["Salnty"], where="Btl_Cnt = 40").iloc[0]
    assert (bottle["Salnty"], bottle["S_qual"]) == (24.9, 287)


def test_empty_result_keeps_columns(prepared):
    result = calcofi.query("bottle", ["T_degC"], where="Depthm > 9000")
    assert result.empty
    assert "T_qual" in result.columns


def test_limit_follows_key_order(prepared):
    assert calcofi.query("bottle", ["Depthm"], limit=2)["Btl_Cnt"].tolist() == [10, 11]
    assert calcofi.query("bottle", ["Depthm"], limit=0).empty


def test_invalid_requests_are_explained(prepared):
    with pytest.raises(ValueError, match="Unknown dataset"):
        calcofi.query("ctd")
    with pytest.raises(ValueError, match="Did you mean T_degC"):
        calcofi.query("bottle", ["T_degX"])
    with pytest.raises(TypeError, match="list of names"):
        calcofi.query("bottle", "T_degC")
    with pytest.raises(ValueError, match="Invalid filter"):
        calcofi.query("bottle", where="Salinity > 33")
    with pytest.raises(ValueError, match="Invalid filter"):
        calcofi.query("bottle", where="Depthm = 'deep'")
    with pytest.raises(ValueError, match="limit"):
        calcofi.query("bottle", limit=-1)


def test_unprepared_or_outdated_data_is_explained(prepared):
    manifest = prepared / "prepared" / "manifest.json"
    content = json.loads(manifest.read_text())
    manifest.write_text(json.dumps(content | {"preparation_version": 0}))
    with pytest.raises(RuntimeError, match="version 0"):
        calcofi.query("cast")
    manifest.unlink()
    with pytest.raises(FileNotFoundError, match="calcofi.prepare"):
        calcofi.datasets()


def test_coverage_counts_missing_values(prepared):
    result = calcofi.coverage("bottle", ["T_degC", "Salnty"], ["year(Date)", "RecInd"])
    row = result[(result["year(Date)"] == 1995) & (result["RecInd"] == 6)].iloc[0]
    assert (row["rows"], row["T_degC"], row["Salnty"]) == (1, 0, 0)
    observed = calcofi.coverage("bottle", ["T_degC"], "Cruise_ID", where="RecInd = 3")
    assert observed["rows"].sum() == 4


def test_issues_mark_only_affected_rows_and_columns(prepared):
    def marked(columns):
        result = calcofi.query("bottle", columns).set_index("Btl_Cnt")
        return result["known_issues"].dropna().to_dict()

    # Cast 24415 has a bad position, which affects every measurement on it.
    everywhere = {30: "cast-24415-position"}
    assert marked(["T_degC"]) == everywhere
    assert marked(["Salnty"]) == everywhere | {
        40: "salinity-is-density-2021-05;salinity-code-above-9"
    }
    assert marked(["ChlorA"]) == everywhere | {13: "chlorophyll-coded-missing"}
    assert marked(["NH3uM"]) == everywhere | {11: "ammonium-zero-unflagged"}


def test_issue_filter_retrieves_affected_rows(prepared):
    issue = calcofi.issues("bottle").set_index("id").loc["salinity-code-above-9"]
    assert issue["status"] == "confirmed_error"
    result = calcofi.query("bottle", issue["columns"], where=issue["where"])
    assert result["Btl_Cnt"].tolist() == [40]


def test_warning_names_issues_only_when_present(prepared):
    with pytest.warns(calcofi.KnownIssueWarning, match="confirmed_error, 1 rows"):
        calcofi.query("bottle", ["Salnty"])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        calcofi.query("bottle", ["T_degC"], where="Cst_Cnt = 1")


def test_provenance_identifies_query_and_release(prepared):
    result = calcofi.query("bottle", ["T_degC"], where="Cst_Cnt = 1", limit=1)
    provenance = result.attrs["provenance"]
    assert provenance["where"] == "Cst_Cnt = 1"
    assert set(provenance["sources"]) == {"bottle", "cast"}
    json.dumps(provenance)
