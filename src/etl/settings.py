"""Database connection settings read from the environment (.env in the repository root, git-ignored).

Passwords are never logged: they are excluded from repr() and from error messages.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]

# SQL Server identifiers we build DDL from (database, login). Deliberately strict: letters, digits, underscore.
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


class SettingsError(ValueError):
    """Raised when a required environment variable is missing or invalid."""


def validate_identifier(value: str, name: str) -> str:
    if not _IDENTIFIER.match(value):
        raise SettingsError(f"{name}={value!r} is not a valid identifier (letters, digits, underscore; max 128)")
    return value


@dataclass(frozen=True)
class DbSettings:
    host: str
    port: int
    database: str
    driver: str
    trust_server_certificate: bool
    etl_user: str
    etl_password: str = field(repr=False)
    sa_password: str = field(repr=False)

    def with_database(self, database: str) -> DbSettings:
        return replace(self, database=validate_identifier(database, "database"))

    def connection_string(self, *, admin: bool, database: str | None = None) -> str:
        """ODBC connection string. admin=True uses `sa` (setup only), otherwise the least-privilege ETL login."""
        user, password = ("sa", self.sa_password) if admin else (self.etl_user, self.etl_password)
        if not password:
            raise SettingsError(f"Password for {user} is empty; set it in .env")
        parts = {
            "DRIVER": f"{{{self.driver}}}",
            "SERVER": f"{self.host},{self.port}",
            "DATABASE": database or self.database,
            "UID": user,
            # Braces quote the value, so ';' or '=' in a password cannot break the string; '}' is escaped as '}}'.
            "PWD": "{" + password.replace("}", "}}") + "}",
            "Encrypt": "yes",
            "TrustServerCertificate": "yes" if self.trust_server_certificate else "no",
            "APP": "hr-payroll-etl",
        }
        return ";".join(f"{key}={value}" for key, value in parts.items())


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SettingsError(f"Environment variable {name} is not set (see .env.example)")
    return value


def load_settings(env_file: Path | None = None) -> DbSettings:
    """Read settings from `env_file` (default: <repo>/.env). Real environment variables take precedence."""
    load_dotenv(env_file or REPO_ROOT / ".env", override=False)
    trust = os.environ.get("MSSQL_TRUST_SERVER_CERTIFICATE", "no").strip().lower()
    if trust not in {"yes", "no"}:
        raise SettingsError("MSSQL_TRUST_SERVER_CERTIFICATE must be 'yes' or 'no'")
    return DbSettings(
        host=_require("MSSQL_HOST"),
        port=int(os.environ.get("MSSQL_PORT", "1433")),
        database=validate_identifier(_require("MSSQL_DATABASE"), "MSSQL_DATABASE"),
        driver=_require("MSSQL_ODBC_DRIVER"),
        trust_server_certificate=trust == "yes",
        etl_user=validate_identifier(_require("MSSQL_ETL_USER"), "MSSQL_ETL_USER"),
        etl_password=_require("MSSQL_ETL_PASSWORD"),
        sa_password=os.environ.get("MSSQL_SA_PASSWORD", ""),
    )
