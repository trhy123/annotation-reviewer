"""Detached filtering and reusable measurements, serialized by the controller's executor."""
from core.annotation_filter import apply_filter, motion_metrics, rule_fields, MOTION_FIELDS


class FilterQueryWorker:
    def __init__(self):
        self.metric_key = None
        self.metrics = None

    def run(self, records, query, token, fps, calibration, matrices):
        fields = rule_fields(query.get('rows', {})) | rule_fields(query.get('ids', {}))
        metrics = None
        if fields & (set(MOTION_FIELDS) | {'@max_speed', '@median_speed'}):
            key = (token, query.get('window', 1), query.get('include_interpolated', True),
                   query.get('unit', 'px'), query.get('coordinates', 'Source'),query.get('kept_only',False))
            if key != self.metric_key:
                self.metrics = motion_metrics(records, fps=fps, window=query.get('window', 1),
                    include_interpolated=query.get('include_interpolated', True),
                    unit=query.get('unit', 'px'), calibration=calibration, matrices=matrices,
                    kept_only=query.get('kept_only',False))
                self.metric_key = key
            metrics = self.metrics
        return apply_filter(records, query, fps=fps, calibration=calibration,
                            matrices=matrices, metrics=metrics)
