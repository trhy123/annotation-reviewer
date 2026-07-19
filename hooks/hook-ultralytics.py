from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("ultralytics", include_py_files=False)
hiddenimports = []
for package in (
    "ultralytics.cfg",
    "ultralytics.data",
    "ultralytics.engine",
    "ultralytics.models.yolo",
    "ultralytics.nn",
    "ultralytics.trackers",
    "ultralytics.utils",
):
    hiddenimports += collect_submodules(package)
