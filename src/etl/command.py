"""Common frame of the ETL commands: log file, messages on the console, exit code (ADR-021).

Every command appends to logs/etl_YYYY-MM.log. The database log (etl.run_log) describes runs that reached the
database; the file also covers what happens before that (wrong password, server down) and holds the full traceback.

Exit codes, for Windows Task Scheduler and scripts:
    0    success
    1    failed; the reason is in the log
    2    wrong command-line arguments (argparse)
    3    another ETL command is running; nothing was done
    130  interrupted with Ctrl+C
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from src.etl.run_log import EtlBusyError
from src.etl.settings import REPO_ROOT

LOG_DIR = REPO_ROOT / "logs"   # git-ignored
EXIT_OK, EXIT_FAILED, EXIT_BUSY, EXIT_INTERRUPTED = 0, 1, 3, 130


def _console(stream, accepts: Callable[[int], bool]) -> logging.Handler:
    handler = logging.StreamHandler(stream)
    handler.addFilter(lambda record: accepts(record.levelno))
    return handler


@contextmanager
def etl_logging(command: str, log_dir: Path) -> Iterator[logging.Logger]:
    """Logger that writes everything to the monthly file, INFO to stdout, ERROR and above to stderr.

    One file per month instead of a rotating handler: renaming an open log file fails on Windows when a second
    process is writing to it.
    """
    logger = logging.getLogger(f"etl.{command}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(_console(sys.stdout, lambda level: logging.INFO <= level < logging.ERROR))
    logger.addHandler(_console(sys.stderr, lambda level: level >= logging.ERROR))
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file = logging.FileHandler(log_dir / f"etl_{datetime.now():%Y-%m}.log", encoding="utf-8")
        file.setFormatter(logging.Formatter(f"%(asctime)s %(process)d {command:<14} %(levelname)-8s %(message)s"))
        logger.addHandler(file)
    except OSError as exc:  # a full disk or a missing permission must not stop the load itself
        logger.warning("WARNING: no log file, messages go to the console only (%s)", exc)
    try:
        yield logger
    finally:
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()


def execute_command(
    command: str,
    action: Callable[[Callable[[str], None]], str],
    expected: tuple[type[Exception], ...],
    arguments: object = None,
) -> int:
    """Run `action(log)`, which returns its result line, and translate the outcome into an exit code.

    `expected` errors have a message that explains the problem. Any other error is a bug: also reported as a failure,
    with its type. The traceback of both goes to the file only.
    """
    with etl_logging(command, LOG_DIR) as logger:
        logger.debug("started, arguments: %s, user: %s", arguments, os.environ.get("USERNAME") or "-")
        try:
            result = action(logger.info)
        except EtlBusyError as exc:
            logger.error("Result: NOT STARTED - %s", exc)
            return EXIT_BUSY
        except expected as exc:
            logger.error("Result: FAILED - %s", exc)
            logger.debug("traceback", exc_info=True)
            return EXIT_FAILED
        except KeyboardInterrupt:
            logger.error("Result: INTERRUPTED")
            return EXIT_INTERRUPTED
        except Exception as exc:
            logger.critical("Result: FAILED - unexpected %s: %s", type(exc).__name__, exc)
            logger.debug("traceback", exc_info=True)
            return EXIT_FAILED
        logger.info("Result: PASSED - %s", result)
        return EXIT_OK
