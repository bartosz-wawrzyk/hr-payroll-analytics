"""Stage 4.4: log file, console output and exit codes of the ETL commands."""

import pytest

from src.etl import command
from src.etl.load_staging import main as load_staging_main
from src.etl.settings import SettingsError


def log_text(log_dir) -> str:
    files = list(log_dir.glob("etl_*.log"))
    assert len(files) == 1
    return files[0].read_text(encoding="utf-8")


def test_success_goes_to_stdout_and_to_the_file(log_dir, capsys):
    def action(log):
        log("Kraków 100% done")  # a percent sign must not be read as a format
        return "3 rows"

    assert command.execute_command("test", action, ()) == command.EXIT_OK
    output = capsys.readouterr()
    assert output.out == "Kraków 100% done\nResult: PASSED - 3 rows\n" and output.err == ""
    assert "INFO     Kraków 100% done" in log_text(log_dir)


@pytest.mark.parametrize(("error", "shown"), [
    (SettingsError("password missing"), "Result: FAILED - password missing\n"),
    (ZeroDivisionError("oops"), "Result: FAILED - unexpected ZeroDivisionError: oops\n"),
])
def test_failure_shows_the_reason_and_keeps_the_traceback_in_the_file(log_dir, capsys, error, shown):
    def action(log):
        raise error

    assert command.execute_command("test", action, (SettingsError,)) == command.EXIT_FAILED
    output = capsys.readouterr()
    assert output.err == shown and output.out == ""
    assert "Traceback (most recent call last)" in log_text(log_dir) and type(error).__name__ in log_text(log_dir)


def test_interruption_has_its_own_exit_code(log_dir):
    def action(log):
        raise KeyboardInterrupt

    assert command.execute_command("test", action, ()) == command.EXIT_INTERRUPTED
    assert "INTERRUPTED" in log_text(log_dir)


def test_commands_append_to_one_file_without_repeating_lines(log_dir):
    for number in (1, 2):
        command.execute_command("test", lambda log, n=number: f"run {n}", ())
    assert log_text(log_dir).count("Result: PASSED") == 2


def test_command_works_without_a_log_file(tmp_path, monkeypatch, capsys):
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")
    monkeypatch.setattr(command, "LOG_DIR", blocked)  # a file where the folder should be
    assert command.execute_command("test", lambda log: "fine", ()) == command.EXIT_OK
    assert "no log file" in capsys.readouterr().out


def test_failure_before_the_database_is_reached_is_logged(log_dir, monkeypatch):
    def no_settings():
        raise SettingsError("MSSQL_ETL_PASSWORD is not set")

    monkeypatch.setattr("src.etl.load_staging.load_settings", no_settings)
    assert load_staging_main(["--source", "data/sample"]) == command.EXIT_FAILED
    assert "MSSQL_ETL_PASSWORD is not set" in log_text(log_dir)
