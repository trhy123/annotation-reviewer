"""Compatibility entry point; implementation lives in detection.detection_config."""
if __name__ == '__main__':
    import runpy
    runpy.run_module('detection.detection_config', run_name='__main__')
else:
    import importlib
    import sys
    sys.modules[__name__] = importlib.import_module('detection.detection_config')
