"""Synthetic source files with the real headers, prepared through the real code."""

import csv
from dataclasses import replace
from pathlib import Path

import pytest

from calcofi import prepare
from calcofi.catalog import columns

CASTS = [
    # A normal cast, one without a time, and the cast with a known bad position.
    {
        "Cst_Cnt": "1",
        "Cruise_ID": "1995-04-06-C-31JD",
        "Cruise": "199504",
        "Date": "04/06/1995",
        "Time": "18:49:00",
        "Lat_Dec": "32.95",
        "Lon_Dec": "-117.3",
        "Rpt_Line": "93.3",
        "Rpt_Sta": "26.7",
        "Data_Type": "MX",
    },
    {"Cst_Cnt": "2", "Cruise_ID": "1965-01-01-C-31CR", "Date": "01/02/1965"},
    {"Cst_Cnt": "24415", "Cruise_ID": "1986-03-01-C-32NM", "Date": "03/17/1986"},
    {"Cst_Cnt": "35600", "Cruise_ID": "2021-05-04-C-325S", "Date": "05/05/2021"},
]
BOTTLES = [
    # Observed, substituted, extra, and interpolated records on one cast.
    {
        "Btl_Cnt": "10",
        "Cst_Cnt": "1",
        "Depthm": "0",
        "RecInd": "3",
        "T_degC": "15.5",
        "Salnty": "33.4",
        "Oxy_µmol/Kg": "250.5",
    },
    {
        "Btl_Cnt": "11",
        "Cst_Cnt": "1",
        "Depthm": "10",
        "RecInd": "5",
        "T_degC": "15.1",
        "T_qual": "6",
        "NH3uM": "0",
    },
    {
        "Btl_Cnt": "12",
        "Cst_Cnt": "1",
        "Depthm": "10",
        "RecInd": "6",
        "NH3uM": "0",
        "NH3q": "4",
    },
    {
        "Btl_Cnt": "13",
        "Cst_Cnt": "1",
        "Depthm": "20",
        "RecInd": "7",
        "ChlorA": "1.2",
        "Chlqua": "9",
    },
    {"Btl_Cnt": "20", "Cst_Cnt": "2", "Depthm": "0", "RecInd": "3", "T_degC": "14.0"},
    {
        "Btl_Cnt": "30",
        "Cst_Cnt": "24415",
        "Depthm": "0",
        "RecInd": "3",
        "T_degC": "13.0",
    },
    {
        "Btl_Cnt": "40",
        "Cst_Cnt": "35600",
        "Depthm": "0",
        "RecInd": "3",
        "T_degC": "15.5",
        "Salnty": "24.9",
        "S_qual": "287",
    },
]
CRUISES = [{"CruiseId": "C1", "Cruise": "199504", "Ship": "JD"}]
STATIONS = [
    {
        "StationId": "S1",
        "CruiseId": "C1",
        "OrderOcc": "1",
        "latidude": "32.95",
        "longitude": "-117.3",
        "Line": "93.3",
        "Station": "26.7",
        "BottomDepth": "83064",
    }
]
TOWS = [
    {
        "TowId": "T1",
        "StationId": "S1",
        "TowType": "CB",
        "TowNumber": "1",
        "TowStartTime": "1995-04-06 20:20:00+00:00",
    }
]
NETS = [
    # Two nets on one tow, one of them without a volume.
    {
        "NetId": "N1",
        "TowId": "T1",
        "NetSide": "S",
        "Vol": "400",
        "SmallPlankton": "40",
        "TotalPlankton": "50",
    },
    {"NetId": "N2", "TowId": "T1", "NetSide": "P", "Vol": "390"},
]
FIXTURES = {
    "cast": ("Cast.csv", CASTS),
    "bottle": ("Bottle.csv", BOTTLES),
    "net": ("Net.csv", NETS),
    "tow": ("Tow.csv", TOWS),
    "station": ("Station.csv", STATIONS),
    "cruise": ("Cruise.csv", CRUISES),
}


def write_source(path: Path, file: str, rows: list[dict[str, str]], encoding: str):
    header = [
        column["source"].partition(": ")[2]
        for column in columns()
        if column["source"].partition(": ")[0] == file
    ]
    header = list(dict.fromkeys([*header, *(key for row in rows for key in row)]))
    with path.open("w", encoding=encoding, newline="") as output:
        writer = csv.DictWriter(output, header)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def upstream(tmp_path, monkeypatch) -> Path:
    """Serve synthetic source files and point the data directory at a temporary one."""
    directory = tmp_path / "upstream"
    directory.mkdir()
    sources = {}
    for name, (file, rows) in FIXTURES.items():
        source = prepare.SOURCES[name]
        path = directory / source.filename
        write_source(path, file, rows, source.encoding)
        sources[name] = replace(source, url=path.as_uri(), md5=prepare.file_md5(path))
    monkeypatch.setattr(prepare, "SOURCES", sources)
    monkeypatch.setenv("CALCOFI_DATA_DIR", str(tmp_path / "data"))
    return directory


@pytest.fixture
def prepared(upstream) -> Path:
    prepare.prepare()
    return upstream.parent / "data"
