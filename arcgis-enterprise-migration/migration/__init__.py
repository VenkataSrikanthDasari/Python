"""ArcGIS Enterprise migration toolkit for ArcGIS Pro (arcpy, Python 3).

Steps, in order:
    inventory -> convert -> repath -> validate -> publish -> verify

Each step lives in its own module and exposes ``run(ctx)``. The runner in
``migration.runner`` chains them and writes a status report at the end.
"""

__version__ = "0.1.0"

# Order matters: the runner executes steps in this order.
STEPS = ("inventory", "convert", "repath", "validate", "publish", "verify")
