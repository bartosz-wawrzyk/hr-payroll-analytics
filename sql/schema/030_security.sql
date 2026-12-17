/*
    Least-privilege access for the ETL login (ADR-012).
    $(ETL_USER) is a sqlcmd-style variable, substituted by src/etl/setup_db.py (or sqlcmd -v ETL_USER=...).
    The server login itself is created by setup_db.py, because its password must not appear in a script.

    etl_writer may:
      - read and insert into stg (staging load),
      - read, insert and update etl (run log),
      - execute etl procedures (e.g. etl.usp_truncate_staging_table),
      - execute dwh procedures (warehouse loads). It has no direct SELECT/INSERT/UPDATE/DELETE on dwh tables:
        the procedures write them through ownership chaining (same owner dbo), so only their logic can change dwh.
    It may not create, alter or drop objects. Grants on a schema also cover objects created in it later.
*/

IF DATABASE_PRINCIPAL_ID(N'etl_writer') IS NULL
    CREATE ROLE etl_writer AUTHORIZATION dbo;
GO

GRANT SELECT, INSERT ON SCHEMA::stg TO etl_writer;
GRANT SELECT, INSERT, UPDATE ON SCHEMA::etl TO etl_writer;
GRANT EXECUTE ON SCHEMA::etl TO etl_writer;
GRANT EXECUTE ON SCHEMA::dwh TO etl_writer;
GO

IF DATABASE_PRINCIPAL_ID(N'$(ETL_USER)') IS NULL
    CREATE USER [$(ETL_USER)] FOR LOGIN [$(ETL_USER)];
GO

-- Re-map the user to the login: after the login is dropped and created again its SID changes (orphaned user).
ALTER USER [$(ETL_USER)] WITH LOGIN = [$(ETL_USER)];
ALTER ROLE etl_writer ADD MEMBER [$(ETL_USER)];
GO

/*
    Read-only access for Power BI (ADR-017): role report_reader may SELECT the views of schema rpt and nothing
    else. The views read dwh and etl through ownership chaining (same owner dbo), so the report login needs and
    has no permission on the tables themselves.
*/
IF DATABASE_PRINCIPAL_ID(N'report_reader') IS NULL
    CREATE ROLE report_reader AUTHORIZATION dbo;
GO

GRANT SELECT ON SCHEMA::rpt TO report_reader;
GO

IF DATABASE_PRINCIPAL_ID(N'$(REPORT_USER)') IS NULL
    CREATE USER [$(REPORT_USER)] FOR LOGIN [$(REPORT_USER)];
GO

ALTER USER [$(REPORT_USER)] WITH LOGIN = [$(REPORT_USER)];
ALTER ROLE report_reader ADD MEMBER [$(REPORT_USER)];
GO
