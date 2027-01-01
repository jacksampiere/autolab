# CalCOFI data

CalCOFI (California Cooperative Oceanic Fisheries Investigations) has sent ships to
measure the ocean off California since 1949. Ships return to the same places year after
year, which makes it one of the longest records of its kind.

This guide explains what was measured, how to read the tables, and what to watch for.

## What happens on a survey

A **cruise** is one survey trip. The ship stops at a series of fixed locations called
**stations**. At a typical station, the crew collects two kinds of data used here:

- **Water samples.** A frame of bottles is lowered on a cable, and the bottles are
  closed at different depths to capture water. One lowering is called a **cast**. Since
  1993 the frame has also carried a **CTD**, an electronic instrument that measures
  conductivity (which gives salinity), temperature, and depth continuously.
- **Net tows.** A fine-mesh net is pulled through the water to catch **zooplankton**,
  the small animals that drift with the currents.

Stations sit on a grid. **Lines** run from the coast out to sea, and line numbers
increase from north to south. **Station** numbers increase with distance from shore. So
line 93.3, station 26.7 is close to the coast near San Diego, and line 93.3, station
120 is more than 300 nautical miles out. Most recent sampling is on lines 76.7 to 93.3,
which span roughly San Luis Obispo to San Diego.

A station is a place, not a parcel of water. The water there is always moving, so two
visits sample different water.

## The three tables

| Table | One row is | Rows | Dates | Unique ID |
|---|---|---|---|---|
| `cast` | One lowering of the bottles | 35,644 | 1949-02-28 to 2021-05-13 | `Cst_Cnt` |
| `bottle` | One depth on a cast | 895,371 | 1949-02-28 to 2021-05-13 | `Btl_Cnt` |
| `zooplankton` | One net on a tow | 76,777 | 1951-01-09 to 2025-01-17 | `NetId` |

Each `bottle` row belongs to one `cast`, linked by `Cst_Cnt`. Nothing links
`zooplankton` directly to the other two. See
[Relating zooplankton to casts](#relating-zooplankton-to-casts).

### What was measured

| Measurement | Columns | What it is |
|---|---|---|
| Temperature | `T_degC` | Water temperature |
| Salinity | `Salnty` | Saltiness, on a standard scale close to grams of salt per kilogram |
| Density | `STheta` | How heavy the water is, apart from the effect of pressure. Depends on temperature and salinity |
| Oxygen | `O2ml_L`, `Oxy_umol_kg`, `O2Sat` | Dissolved oxygen, in two units and as a percentage of saturation |
| Nutrients | `NO3uM`, `NO2uM`, `NH3uM`, `PO4uM`, `SiO3uM` | Nitrate, nitrite, ammonium, phosphate, and silicate, which phytoplankton use to grow |
| Chlorophyll | `ChlorA` | The green pigment in phytoplankton (microscopic algae), often used to estimate how much is present |
| Phaeopigment | `Phaeop` | What chlorophyll breaks down into |
| Primary productivity | `MeanAs`, `C14As1`, `C14As2`, `DarkAs` | How fast phytoplankton take up carbon, measured by adding a carbon-14 tracer to a water sample. `DarkAs` is a control kept in the dark |
| Carbon chemistry | `DIC1`, `TA1`, `pH1`, and their replicates | Dissolved inorganic carbon, alkalinity, and pH |
| Zooplankton volume | `TotalPlankton`, `SmallPlankton` | Displacement volume: how much liquid the catch displaces, a simple measure of its bulk |

Chlorophyll is an amount and productivity is a rate. The `cast` table also has both
totaled over depth (`IntChl`, `IntC14`), along with weather and position.

`calcofi.schema(name)` describes every column and its unit.

### An example

These are the first rows of one cast, made on 6 April 1995 at line 93.3, station 26.7:

| `Btl_Cnt` | `RecInd` | `Depthm` | `T_degC` | `Salnty` | `ChlorA` |
|---|---|---|---|---|---|
| 685719 | 7 | 0 | 16.67 | 33.020 | 1.77 |
| 685720 | 3 | 1 | 16.67 | 33.023 | 1.77 |
| 685721 | 3 | 6 | 14.06 | 33.024 | 0.96 |
| 685722 | 7 | 10 | 13.54 | 33.288 | 0.96 |
| 685723 | 3 | 14 | 13.02 | 33.425 | 0.96 |

Water was actually sampled at 1, 6, and 14 m (`RecInd` 3). The values at 0 and 10 m
were **calculated** from nearby samples (`RecInd` 7).

## Five things to know first

1. **More than a third of bottle rows are calculated, not measured.** Check `RecInd`.
2. **A blank quality code does not mean a value was checked.**
3. **Zooplankton volumes are per tow.** Tows filter different amounts of water, so the
   raw volumes are not directly comparable. The water volume is in `Vol`.
4. **Sampling changed over the decades**, in where, how often, and with what equipment.
   A difference between periods can come from the sampling.
5. **Some values are known to be wrong.** They are marked, not removed.

The package never fills in, changes, or removes values. A missing value here was missing
in the source.

## Getting data

```python
import calcofi

calcofi.query(
    "bottle",
    columns=["Depthm", "T_degC", "Salnty"],
    where="Cruise = '199504' AND Depthm <= 50",
)
```

| Call | Returns |
|---|---|
| `calcofi.datasets()` | The tables, with row counts, dates, and IDs |
| `calcofi.schema(dataset)` | Meaning, type, unit, source, and number of values for every column |
| `calcofi.coverage(dataset, columns, by, where)` | How many values exist, by any grouping, such as year |
| `calcofi.query(dataset, columns, where, limit)` | Rows, ordered by ID |
| `calcofi.issues(dataset)` | Known problems, with a filter for the affected rows |

Results are pandas DataFrames. `where` and `by` accept
[DuckDB SQL](https://duckdb.org/docs/stable/sql/introduction) expressions on any of the
table's columns. Bottle rows include the cruise, date, and position of their cast, so no
join is needed to filter by them. `help(calcofi.query)` gives the details.

`query` adds three things to what was requested:

- IDs, record types, and quality codes. For plankton volumes it also adds the net side,
  tow type, and water volume.
- A `known_issues` column naming the problems that affect the returned columns in each
  row. A warning summarizes them.
- `result.attrs["provenance"]`, with the query, source release, and checksums.

### Reading the files directly

The tables are also Parquet files in `data/prepared/`, or in the `prepared/` directory
of `CALCOFI_DATA_DIR` if that is set. They hold the same values, but **direct reads have
no `known_issues` column and give no warning**. They also return only the columns
selected, so include `RecInd` and the quality codes, and use `calcofi.issues()` to find
affected rows.

## Bottle and cast details

### Record types

`RecInd` says where a bottle row came from:

| `RecInd` | Meaning | Rows |
|---|---|---|
| 3 | Observed | 474,987 |
| 4 | Undefined, not to be used | 2 |
| 5 | Value from the CTD, or its predecessor the STD, in place of the bottle's | 81,177 |
| 6 | Extra bottle, usually at a depth already sampled | 4,202 |
| 7 | Interpolated: calculated from nearby depths, usually to give a value at a standard depth | 335,003 |

Interpolated rows hold 34% of chlorophyll values and 43% of `MeanAs` values.

### Quality codes

Most measurements have a matching code column, such as `T_qual` for `T_degC`.

| Code | Meaning |
|---|---|
| blank | No code |
| 4 | Set to zero because it was too low to detect, or negative |
| 6 | Good, but taken from the CTD |
| 8 | Suspect |
| 9 | Missing |

The data provider has said that 0 generally means good, 1 and 2 name the sensor used, 3
means observed, and 7 means interpolated, but that meanings vary by column. Code 5 is
undocumented. `P_qual` applies to pressure and depth. It is 9 on 75% of rows, although
every row has a depth.

### Columns that are easy to misread

- Columns starting with `R_` are values reported before quality control, and have no
  codes. `R_Sal` is a density-related quantity (specific volume anomaly), not salinity.
- An ammonium value of zero means too low to detect.
- Small negative values occur in phaeopigment (120), `MeanAs` (22), nitrate (5),
  chlorophyll (4), and oxygen (4). They are left as published.
- Cast times are UTC. Times related to the productivity experiment are Pacific Standard
  Time.
- 324 casts have a date but no time. Filter on `Date`, not `datetime_utc`, to keep them.
- `Data_Type` is a cast type code that the provider files do not define.

### What exists when

| Measurement | Years | Depths |
|---|---|---|
| Temperature, salinity, oxygen, phosphate | From 1949 | Full cast |
| Silicate, nitrite, nitrate | From 1959, sparse until the 1970s | Full cast |
| Chlorophyll, phaeopigment | From 1973 | Nearly all above 200 m |
| Primary productivity | 1984 to 2020 | Nearly all above 100 m |
| Ammonium | From 2008 | Full cast |
| Carbon chemistry | 2008 to 2015, sparse | Mostly above 515 m |

- There were 10,635 casts in the 1950s, and about 3,000 per decade since 1990.
- About 600 stations were sampled in 1950-54, over a much wider area than today. Since
  1990, each five-year period has covered about 100, nearly all on lines 76.7 to 93.3.
- Some periods have few cruises, and seasons are not evenly covered.

### How it was measured

- Before 1993, individual bottles were attached along a wire. Since then, a frame of 24
  bottles has been used with a CTD. Casts now reach 515 m where the sea floor allows
  ([bottle sampling](https://calcofi.org/cruises/methods/bottle-sampling)).
- Chlorophyll is extracted from filtered water and measured by its fluorescence
  ([protocol](https://calcofi.org/cruises/methods/chlorophyll-phaeopigment-protocol)).
- Productivity samples are kept in light from about midday to dusk, so values are per
  **half light day**, not per day
  ([protocol](https://calcofi.org/cruises/methods/primary-productivity-protocol)).

## Zooplankton details

- `TotalPlankton` and `SmallPlankton` are **milliliters per tow**. To express them per
  1,000 m³ of water, as NOAA's public data server does, divide by `Vol` and multiply by
  1,000. `SmallPlankton` counts only organisms under 5 mL.
- 45,425 nets have volumes. The other 31,352 do not, including every net used to sample
  fish eggs (`CV`, `PV`) or the surface (`MT`). No volume is zero.
- Volumes come from tows that sweep diagonally through the water (`C1` and `CB`). They
  describe a whole range of depths, while a bottle describes one.
- Some tows use two nets side by side. Normally only the starboard net has a volume. In
  January 1990, 33 tows have volumes for both, and those pairs are not independent.
- Some cruises used CalCOFI methods in other regions. Positions run from the equator to
  54°N, and it is unresolved whether a few are errors.
- Tow times are UTC.

### How it was measured

- In 1969 the target depth changed from 140 m to 210 m, and 0.55 mm silk mesh was
  replaced by 0.505 mm nylon.
- In 1977-78 a single 1 m net (`C1`) was replaced by a pair of 71 cm nets called a bongo
  (`CB`). Volumes end in July 1978 for `C1` and begin in December 1977 for `CB`.
- `NetDepth` is estimated from the length and angle of the cable, not measured. It can
  be deeper than the sea floor.

Source: [net tow methods](https://calcofi.org/cruises/sampling-information/bongo-net-tow).

## Relating zooplankton to casts

Tows and casts often happen during the same station visit, but the sources share no ID
for it. The same station number does not prove the same visit. This package does not
match them. Possible approaches:

| Approach | Limits |
|---|---|
| Station and time | Depends on the chosen time window. A tow can match several casts |
| Position and time | Tolerates differences in station labels. Depends on a distance and a time window |
| Cruise, ship, and station | The sources label some cruises and ships differently, so real pairs are missed |
| Cruise or season averages | Avoids matching, but the two sets of stations can differ |

For scale, this is the share of tows with a volume that have a cast at the same line and
station within 6 hours:

| Decade | Tows | All lines | Lines 76.7 to 93.3 |
|---|---|---|---|
| 1950s | 14,049 | 56% | 60% |
| 1960s | 11,270 | 34% | 44% |
| 1970s | 4,800 | 60% | 60% |
| 1980s | 4,001 | 63% | 73% |
| 1990s | 3,026 | 84% | 97% |
| 2000s | 4,396 | 62% | 85% |
| 2010s | 3,358 | 76% | 92% |

Across the record, 1,670 tows match more than one cast, so a join can duplicate tows.
Since 1984 many visits have a separate cast for productivity. No cast is available after
May 2021.

## Known issues

`calcofi.issues()` lists known problems. Each has a `where` filter that `query` accepts.

| Status | Meaning |
|---|---|
| `confirmed_error` | The provider confirmed it, or the value is impossible |
| `suspect` | Doubtful, but not confirmed |
| `caveat` | Valid, but easy to misread |

The list is not complete. It covers problems reported by the providers or found by
simple checks while preparing the data. Question numbers refer to the CalCOFI logs for
the
[bottle data](https://github.com/CalCOFI/workflows/blob/main/metadata/calcofi/bottle/questions.csv)
and the
[net tows](https://github.com/CalCOFI/workflows/blob/main/metadata/swfsc/ichthyo/questions.csv).

## Other data that exists

These are not included here, but could be added if there is a reason to:

- CTD profiles from 1993, which also carry the bottle measurements made after May 2021.
- Fish eggs and larvae, krill, zooplankton types, phytoplankton, seabirds, marine
  mammals, carbon chemistry, and continuous surface measurements from the same surveys.
- Primary productivity from separate research cruises (CCE-LTER), 2006 to 2021.

[CalCOFI.io](https://calcofi.io/datasets/) lists most of them. Many come from the same
cruises as the data here, which matters when judging whether evidence is independent.

## Sources, citation, and terms

- **Bottle and cast**: CalCOFI bottle database, release `194903-202105` (16 October
  2023). CC BY 4.0. Cite as: Scripps Institution of Oceanography, UC San Diego, 2026.
  CalCOFI Hydrographic CTD Bottle Data.
  https://calcofi.org/data/oceanographic-data/bottle-database/
- **Zooplankton**: net, tow, station, and cruise tables from NOAA's Southwest Fisheries
  Science Center (SWFSC), exported 19 December 2026. CalCOFI.io lists them as CC0, which
  SWFSC has not yet confirmed. Cite as: Southwest Fisheries Science Center, 2026: CalCOFI
  Database. NOAA National Centers for Environmental Information,
  https://www.fisheries.noaa.gov/inport/item/20691.
