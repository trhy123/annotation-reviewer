"""Bounded spatial candidates shared by upright and transformed templates."""
import cv2
import numpy as np


def candidate_search_channels(image, edge, settings):
    """Prepare read-only search channels once per ROI for all templates and poses."""
    if settings.candidate_strategy != 'Multi-channel':
        return None
    colors = tuple(image[:, :, i].astype(np.float32) for i in range(3)) if settings.weights[2] > 0 else ()
    observed = (edge > 0).astype(np.float32) if settings.weights[3] > 0 else None
    return colors, observed


def candidate_positions(luma, gradient, image, template, edge, template_edge, settings, mask=None,
                        *, search_channels=None, eligible=None):
    h,w = template.shape[:2]
    responses = []
    if settings.candidate_strategy == 'Multi-channel':
        colors, observed = search_channels or candidate_search_channels(image, edge, settings)
        weights = settings.weights
        if weights[0]+weights[1] > 0:
            responses.append((weights[0]*luma+weights[1]*gradient)/(weights[0]+weights[1]))
        if weights[0] > 0:
            responses.append(luma)
        if weights[1] > 0:
            responses.append(gradient)
        valid = np.ones((h,w),bool) if mask is None else mask > 0
        support = valid.astype(np.float32)
        if weights[2] > 0:
            target = template[valid].mean(0)
            area = support.sum()
            means = np.stack([cv2.matchTemplate(channel,support,cv2.TM_CCORR)/area
                              for channel in colors],axis=2)
            responses.append(np.clip(1-np.abs(means-target).mean(2)/255,0,1))
        if weights[3] > 0:
            target = ((template_edge > 0) & valid).astype(np.float32)
            intersection = cv2.matchTemplate(observed,target,cv2.TM_CCORR)
            union = target.sum()+cv2.matchTemplate(observed,support,cv2.TM_CCORR)-intersection
            responses.append(np.divide(intersection,union,out=np.zeros_like(intersection),where=union>1e-6))
        responses = [np.round(response,5) for response in responses]
    if not responses:
        responses.append(np.round((luma+gradient)/2,5))
    if eligible is not None:
        for response in responses:
            response[~eligible] = -1
    for index in range(max(1,min(128,int(settings.candidate_budget)))):
        response = responses[index%len(responses)]
        _,peak,_,location = cv2.minMaxLoc(response)
        if peak < 0:
            break
        yield location
        x,y = location
        rx,ry = max(2,w//2),max(2,h//2)
        for response in responses:
            response[max(0,y-ry):y+ry+1,max(0,x-rx):x+rx+1] = -1


def color_descriptor(image, method, mask=None):
    if method == 'HSV histogram':
        hsv = cv2.cvtColor(image,cv2.COLOR_BGR2HSV)
        hsv[:,:,0][hsv[:,:,1] < 16] = 0
        histogram = cv2.calcHist([hsv],[0,1],(mask > 0).astype(np.uint8) if mask is not None else None,[12,8],[0,180,0,256])
        return histogram/max(float(histogram.sum()),1.)
    if mask is not None and mask.dtype != np.uint8:
        mask = (mask > 0).astype(np.uint8)
    return np.asarray(cv2.mean(image, mask=mask)[:3])


def color_similarity(image, target, method, mask=None):
    descriptor = color_descriptor(image,method,mask)
    if method == 'HSV histogram':
        return float(np.clip(1-cv2.compareHist(target,descriptor,cv2.HISTCMP_BHATTACHARYYA),0,1))
    difference = sum(abs(actual - expected) for actual, expected in zip(descriptor, target))
    return 1.0 - float(difference) / 3.0 / 255.0
