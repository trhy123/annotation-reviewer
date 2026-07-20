import os

# The detection worker never opens Matplotlib windows. Ultralytics imports pyplot
# through optional training modules, so force the non-interactive backend.
os.environ.setdefault("MPLBACKEND", "Agg")
