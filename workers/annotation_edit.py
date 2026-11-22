"""Compute an annotation edit without publishing partial data to the GUI."""
import copy

import pandas as pd
from workers.document_load import DocumentLoadJob


class EditCancelled(Exception):
    pass


class AnnotationEditJob(DocumentLoadJob):
    def __init__(self, session, method, args, kwargs):
        super().__init__(None)
        self.session = session
        self.method, self.args, self.kwargs = method, args, kwargs
        self.changes = {}

    def run(self):
        try:
            self.result = self.compute()
        except Exception as exc:
            # Do not retain a canceled calculation's large DataFrames through
            # exception tracebacks or chained rollback exceptions.
            exc.__traceback__ = exc.__context__ = exc.__cause__ = None
            self.error = exc
        finally:
            self.session = None
            if self.cancelled.is_set():
                self.changes = {}
                self.result = None
            self.done.set()

    def checkpoint(self):
        if self.cancelled.is_set():
            raise EditCancelled()

    def compute(self):
        self.checkpoint()
        source = self.session
        prepared = type(source).__new__(type(source))
        prepared.__dict__ = source.__dict__.copy()
        # History commands, row patches and base data are immutable inputs.
        # Copy containers, without recursively duplicating old History.
        # Row indexes are replaced as a unit by rebuild_indexes(); they are
        # never edited in place. Sharing them saves a full UID dict copy.
        indexes = {'frame_index', 'track_index', 'uid_index'}
        for name, value in list(prepared.__dict__.items()):
            if isinstance(value, (dict, list, set)) and name not in indexes:
                prepared.__dict__[name] = copy.copy(value)
        for name in ('metadata', 'working_info_points', 'working_info_events', 'scale_calibration'):
            prepared.__dict__[name] = copy.deepcopy(getattr(source, name))
        # pandas 3 always uses CoW; older supported pandas may disable it.
        cow = int(pd.__version__.split('.')[0]) >= 3 or pd.options.mode.copy_on_write is True
        prepared.working_df = source.working_df.copy(deep=not cow)
        prepared.__dict__.pop('_edit_runner', None)
        prepared._edit_cancel_check = self.checkpoint
        before = prepared.__dict__.copy()
        self.checkpoint()
        result = getattr(prepared, self.method)(*self.args, **self.kwargs)
        self.checkpoint()
        # Leave concurrently completed save acknowledgements and unrelated
        # video properties alone when this edit did not change them.
        self.changes = {name: value for name, value in prepared.__dict__.items()
                        if name not in ('_edit_runner', '_edit_cancel_check')
                        and (name == 'working_df' or name not in before
                             or value is not before[name]
                             or (name not in indexes and isinstance(value, (dict, list, set))))}
        return result
