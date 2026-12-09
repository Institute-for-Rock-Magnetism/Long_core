# IRM database: reverse-engineering notes

The LabVIEW program reads specimen records from the IRM database and can write
remanence results back. It uses the NI Database Connectivity Toolkit (ADO).

## Evidence

| Source | What it shows |
|---|---|
| `Labview_source/IRM Database/get_usernames.vi` (decompressed diagram constants) | `DB Tools Open Connec (String)` with the constants `irmdb` (data source), `user` (login) and a password constant; `DB Tools Select Data` on table `irm_users`, column `user`. The default data also holds a cached list of user names (not copied into the app). |
| `Labview_source/IRM Database/get_specimens.vi` | Same connection constants. SQL string constant: ``SELECT IRM_Specimens.* FROM `IRM_Specimens` WHERE IRM_Specimens.`Specimen_owner` LIKE '`` + user + ``%'``. Backtick quoting points to MySQL. Output columns as labelled in the VI: Specimen ID, Description, Azimuth, Plunge, Mass (g), Volume, User. |
| `html_reports/Extract_Input_Data.txt` (a later version) | `get_specimens.vi` returns 11 fields: Specimen ID, Specimen Description, Length (cm), Batch ID, Specimen Azimuth, Specimen Plunge, Site Azimuth, Site Plunge, Specimen Mass (g), Specimen Volume, Key. |
| same report | `DB_Info.vi`: User ID, DB Radio (DB Yes / DB No), Database, loginID, password. |
| same report | `Discrete Sample Selection_DB.vi` and `Section Information_DB.vi`: Get Spec, Limit Specimen, Limit Batch ID, Add2Batch, Update len/area, Apply Sample/Formation Correction. |
| same report | `assemble_and_write_DB.vi`, `write_to_IRM_DB2.vi` (DB Tools Insert Data: table, columns, data), `rem_prop_table.vi` with the cluster fields SpecOwner, SpecID, Date, Time, Mx, My, Mz, M_N, M_E, M_V, Moment, Dec, Inc, Drift ratio, N meas, Meas position, Run number, comment, Inst Code, J (Am2/kg or A/m), norm area or mass, Tmax or AF max, Num1 to Num7, core offset (cm), Meas Code, Meas Type. `convert_null.vi` turns database NULLs into a default. `find_ARM_type.vi` gives a Remanence Code. |
| `scan/Save_Yes-No`, `scan/Auto_Save_Data2` OCR | the DB Radio / "DB No" choice at save time. |

The write-side VIs (`assemble_and_write_DB`, `write_to_IRM_DB2`, `rem_prop_table`,
`DB_Info`, `Section Information_DB`) are **not** in `Labview_source/`; only their
connector labels survive in the HTML export. So the results table name and its
column names are unverified, and the numeric Meas Code mapping is unknown.

## In the app

- `long_core_gui/infrastructure/irm_database.py`: the two recovered queries
  (parameterised instead of concatenated), name-based matching of the
  `IRM_Specimens.*` columns, the `rem_prop` column list, ODBC connection
  (`pyodbc`, optional) and a SQLite practice database with the same tables.
- `long_core_gui/services/irm_database.py`: specimen to queue sample, Limit
  Specimen and Limit Batch ID filters, Update len/area, one `rem_prop` row per
  sample measurement and position, and a local log that prevents double writes.
- `long_core_gui/ui/database_page.py`: the Database page.
- `IrmDatabaseSettings` in `infrastructure/config.py`: data source `DSN=irmdb`,
  login `user`. The password is never stored; it is typed at connect time or
  read from `LONG_CORE_IRMDB_PASSWORD`. Writing to the IRM database is off by
  default, and results from simulated runs are never written to it.

## Before writing to the live database

1. Install `pyodbc` and a MySQL ODBC driver on the instrument PC, and create the
   `irmdb` data source (or set a full connection string in Connection settings).
2. Confirm the results table name and its column names with the database
   administrator; adjust `results_table` (and the column list in code if needed).
3. Run a measurement on real hardware, check the rows in Log results, then turn
   on writing in Connection settings.
