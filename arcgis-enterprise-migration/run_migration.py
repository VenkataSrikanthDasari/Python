"""Entry point. Run with ArcGIS Pro's Python, for example:

    "C:\\Program Files\\ArcGIS\\Pro\\bin\\Python\\scripts\\propy.bat" run_migration.py --config config.yaml

See README.md for the order of operations and every option.
"""
import os
import sys

# Allow running from any folder.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from migration.runner import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
