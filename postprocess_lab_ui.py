"""Compatibility entry point; implementation lives in detection.postprocess_lab_ui."""
if __name__ == '__main__':
    import runpy
    runpy.run_module('detection.postprocess_lab_ui', run_name='__main__')
else:
    import importlib
    import sys
    sys.modules[__name__] = importlib.import_module('detection.postprocess_lab_ui')
