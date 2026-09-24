"""Camera-anchor result buffer; never produces object annotation commands."""
from types import SimpleNamespace
import pandas as pd
from .tracking_models import TrackingBuffer


class CameraAnchorBuffer(TrackingBuffer):
    def __init__(self, keyframes, slot, width=9, height=9):
        self.slot = int(slot)
        rows = [dict(frame=int(f), x=float(points[slot][0]), y=float(points[slot][1]),
                     w=width, h=height, track_id=-slot-1, **{"class":"camera anchor"})
                for f,points in keyframes.items() if len(points)>slot and points[slot] is not None]
        super().__init__(SimpleNamespace(track_rows=lambda _id: pd.DataFrame(rows)),
                         -slot-1, "camera anchor", "Camera anchor")

    def command(self):
        raise RuntimeError("Camera anchors must be committed through Camera history, not annotation commands.")

    def merge(self, keyframes):
        result = {int(f):list(points) for f,points in keyframes.items()}
        for f in self.deleted:
            if f in result and len(result[f])>self.slot:
                result[f][self.slot]=None
                if not any(p is not None for p in result[f]):
                    result.pop(f)
        for f,row in self.rows.items():
            points=result.setdefault(f,[])
            while len(points)<=self.slot:
                points.append(None)
            points[self.slot]=(int(round(row['x'])),int(round(row['y'])))
        return result

