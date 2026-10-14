"""Bounded spatial candidates shared by upright and transformed templates."""
import cv2
import numpy as np


def candidate_positions(luma, gradient, image, template, edge, template_edge, settings, mask=None):
    h,w = template.shape[:2]
    responses = [np.round((luma+gradient)/2,5)]
    if settings.candidate_strategy == 'Multi-channel':
        weights = settings.weights
        responses = []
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
            means = np.stack([cv2.matchTemplate(image[:,:,i].astype(np.float32),support,cv2.TM_CCORR)/support.sum()
                              for i in range(3)],axis=2)
            responses.append(np.clip(1-np.abs(means-target).mean(2)/255,0,1))
        if weights[3] > 0:
            target = ((template_edge > 0) & valid).astype(np.float32)
            observed = (edge > 0).astype(np.float32)
            intersection = cv2.matchTemplate(observed,target,cv2.TM_CCORR)
            union = target.sum()+cv2.matchTemplate(observed,support,cv2.TM_CCORR)-intersection
            responses.append(np.divide(intersection,union,out=np.zeros_like(intersection),where=union>1e-6))
        responses = [np.round(response,5) for response in responses] or [np.round((luma+gradient)/2,5)]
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
    return image[mask > 0].mean(0) if mask is not None else image.mean((0,1))


def color_similarity(image, target, method, mask=None):
    descriptor = color_descriptor(image,method,mask)
    if method == 'HSV histogram':
        return float(np.clip(1-cv2.compareHist(target,descriptor,cv2.HISTCMP_BHATTACHARYYA),0,1))
    return 1-float(np.abs(descriptor-target).mean())/255
