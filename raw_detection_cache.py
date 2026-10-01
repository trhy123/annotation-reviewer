"""Compatibility entry point; implementation lives in detection.raw_detection_cache."""
if __name__ == '__main__':
    import runpy
    runpy.run_module('detection.raw_detection_cache', run_name='__main__')
else:
    import importlib
    import sys
    sys.modules[__name__] = importlib.import_module('detection.raw_detection_cache')
