"""Run every report (or the ones in --reports) into one workbook.

Users and groups are read once and shared, so this is quicker than running
the tools one by one. Read-only. Example:
    propy.bat run_all_reports.py --out-dir C:\\reports
    propy.bat run_all_reports.py --reports users groups licenses
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from portal_tools.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
