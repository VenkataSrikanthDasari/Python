"""Users who never signed in or not for N days (default 90).

Read-only. Run with --help for the options. Example:
    propy.bat export_inactive_users.py --out-dir C:\\reports
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from portal_tools.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(reports=["inactive"]))
