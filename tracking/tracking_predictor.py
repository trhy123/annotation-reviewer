import numpy as np


class KalmanPredictor:
    """Constant velocity filter, frame delta is explicit for keyframe seeks."""

    def __init__(self, x, y, frame):
        self.state = np.array([x, y, 0., 0.], dtype=float)
        self.covariance = np.diag([4., 4., 100., 100.])
        self.frame = frame

    def predict(self, frame):
        dt = frame - self.frame
        transition = np.eye(4)
        transition[0, 2] = transition[1, 3] = dt
        return transition @ self.state, transition @ self.covariance @ transition.T + np.eye(4) * max(1, abs(dt))

    def update(self, x, y, frame):
        state, covariance = self.predict(frame)
        observation = np.eye(2, 4)
        gain = covariance @ observation.T @ np.linalg.inv(observation @ covariance @ observation.T + np.eye(2) * 4)
        self.state = state + gain @ (np.array([x, y]) - observation @ state)
        self.covariance = (np.eye(4) - gain @ observation) @ covariance
        self.frame = frame
