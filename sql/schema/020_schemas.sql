/*
    Layer schemas (docs/03_architecture.md, section 2).
      stg  raw copy of the source files, all business columns as text
      etl  process control: run log, file load log, later rejects and watermarks
      dwh  star schema (stage 3.2+)
      rpt  views for Power BI (stage 3.4)
    CREATE SCHEMA must be the only statement in its batch, hence EXEC.
*/

IF SCHEMA_ID(N'stg') IS NULL EXEC (N'CREATE SCHEMA stg AUTHORIZATION dbo;');
IF SCHEMA_ID(N'etl') IS NULL EXEC (N'CREATE SCHEMA etl AUTHORIZATION dbo;');
IF SCHEMA_ID(N'dwh') IS NULL EXEC (N'CREATE SCHEMA dwh AUTHORIZATION dbo;');
IF SCHEMA_ID(N'rpt') IS NULL EXEC (N'CREATE SCHEMA rpt AUTHORIZATION dbo;');
GO
