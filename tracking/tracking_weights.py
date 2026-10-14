"""Use existing candidate scores as evidence; never generate or rescore image features here."""
import numpy as np


def normalized(values):
    values = np.maximum(0., np.asarray(values, dtype=float))
    return values / max(float(values.sum()), 1e-9)


def contrast_evidence(match, center, size):
    if match is None or match.components is None:
        return None
    width,height = size
    if abs(match.x-center[0]) > max(2,width/4) or abs(match.y-center[1]) > max(2,height/4):
        return None
    negatives = [values for x,y,values in match.evidence
                 if abs(x-center[0]) >= width or abs(y-center[1]) >= height]
    if not negatives:
        return None
    return np.asarray(match.components)[:4] - np.max(np.asarray(negatives),axis=0)[:4]


def calibrated_weights(priors, contrast):
    base = normalized(priors)
    appearance = base[:4]
    if not np.any(appearance):
        return tuple(base)
    scores = appearance * np.maximum(.02, np.asarray(contrast,dtype=float))
    scores /= scores.sum()
    # Redistribute excess so one available channel cannot consume the whole budget.
    if np.count_nonzero(appearance) > 1:
        for _ in range(4):
            over = scores > .75
            if not over.any():
                break
            excess = float((scores[over]-.75).sum())
            scores[over] = .75
            eligible = (appearance>0) & ~over
            scores[eligible] += excess * appearance[eligible]/appearance[eligible].sum()
    motion = min(.10, float(base[4]))
    return tuple(np.r_[scores*(1-motion),motion])


class WeightState:
    def __init__(self, settings):
        self.mode = settings.weight_mode
        self.priors = tuple(settings.weights)
        self.effective = tuple(normalized(self.priors))
        self.baseline = self.effective
        self.trusted = 0
        self.cooldown = 0
        self.reason = 'waiting' if self.mode != 'Fixed' else 'fixed'

    def sync(self, settings):
        changed = self.priors != tuple(settings.weights)
        if changed:
            self.priors = tuple(settings.weights)
            self.effective = self.baseline = tuple(normalized(self.priors))
        if self.mode != settings.weight_mode or changed:
            self.mode = settings.weight_mode
            self.trusted = 0
            self.reason = 'fixed' if self.mode == 'Fixed' else 'waiting'
        return changed

    def calibrate(self, contrasts):
        if self.mode == 'Fixed':
            self.effective = tuple(normalized(self.priors))
            self.reason = 'fixed'
            return
        if not any(self.priors[:4]):
            self.reason = 'insufficient'
            return
        if not contrasts:
            self.reason = 'insufficient'
            return
        self.effective = calibrated_weights(self.priors, np.median(contrasts,axis=0))
        self.baseline = self.effective
        self.trusted = 0
        self.reason = 'calibrated'

    def corrected(self):
        self.cooldown = 3
        self.trusted = 0
        if self.mode == 'Adaptive':
            self.reason = 'manual'

    def observe(self, match, settings, center, accepted):
        if self.mode != 'Adaptive':
            return
        if not accepted or match is None:
            self.trusted = 0
            self.reason = 'poor'
            return
        reliable = (match.best_score >= min(1.,settings.threshold+.05)
                    and match.margin >= settings.margin+.02
                    and np.hypot(match.x-center[0],match.y-center[1]) <= .35*max(settings.search_width,settings.search_height))
        if not reliable:
            self.trusted = 0
            self.reason = 'borderline'
            return
        if self.cooldown:
            self.cooldown -= 1
            self.reason = 'manual'
            return
        self.trusted += 1
        self.reason = 'observing'
        if self.trusted % 20:
            return
        contrast = contrast_evidence(match,(match.x,match.y),
            match.support_size or (match.width or settings.search_width/3,match.height or settings.search_height/3))
        if contrast is None:
            self.reason = 'insufficient'
            return
        target = np.asarray(calibrated_weights(self.priors,contrast))
        current = np.asarray(self.effective)
        self.effective = tuple(.95*current+.05*target)
        self.reason = 'adapted'
