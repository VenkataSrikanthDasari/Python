"""Logging: one log file per run plus console output."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

LOGGER_NAME = "migration"


def setup_logging(log_folder: Path, run_id: str, verbose: bool = False) -> logging.Logger:
    """Configure the ``migration`` logger and return it.

    Writes ``<log_folder>/run_<run_id>.log`` (always DEBUG) and prints INFO
    (or DEBUG with ``verbose``) to the console.
    """
    log_folder.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    # Calling setup twice in one process (tests, notebooks) must not double
    # every line.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = logging.FileHandler(log_folder / f"run_{run_id}.log", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    logger.addHandler(console)
    logger.propagate = False
    return logger


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)
