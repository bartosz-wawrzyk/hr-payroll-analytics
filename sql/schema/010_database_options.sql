/*
    Database options. Runs inside the target database (created by src/etl/setup_db.py).
    Idempotent: options are changed only when they differ.
*/

-- SIMPLE recovery: the warehouse is rebuilt from source files, point-in-time restore has no value (ADR-011).
IF (SELECT recovery_model_desc FROM sys.databases WHERE database_id = DB_ID()) <> N'SIMPLE'
    ALTER DATABASE CURRENT SET RECOVERY SIMPLE;
GO

-- Row versioning for READ COMMITTED: Power BI refreshes are not blocked by a running ETL load (ADR-011).
-- Needs exclusive access to the database, hence ROLLBACK IMMEDIATE; runs only when the option is off.
IF (SELECT is_read_committed_snapshot_on FROM sys.databases WHERE database_id = DB_ID()) = 0
    ALTER DATABASE CURRENT SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;
GO
