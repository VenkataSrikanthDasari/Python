"""Every item by owner and folder, with summaries by owner and by item type.

Read-only. Run with --help for the options. Example:
    propy.bat export_content.py --out-dir C:\\reports
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from portal_tools.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(reports=["content"]))
