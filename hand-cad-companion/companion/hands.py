"""Camera image -> hand shape and 3D hand pose (MediaPipe Hand Landmarker).

User space: x right, y up, z toward the user. The camera looks at the user and the image is
mirrored, so image x = user x, image y = -user y, and "away from the camera" = user z.
"""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import rot

OPEN, GRAB, PINCH, POINT, VSIGN, THUMB = "open", "grab", "pinch", "point", "v", "thumb"

MODEL = Path(__file__).resolve().parent.parent / "models" / "hand_landmarker.task"
PALM = [0, 1, 5, 9, 13, 17]         # these points stay rigid when the fingers bend
FINGERS = ((5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20))
PALM_SPREAD = 0.100                 # metres, root of the sum of squares over the PALM points
FOCAL = 0.9                         # focal length / image width of a usual webcam
TO_USER = np.array([1.0, -1.0, 1.0])

# Limits from tests/check_shapes.py (4787 recorded hands, HaGRID photos, rendered hands).
GRAB_ON, GRAB_GAP = 40.0, 10.0      # mean finger bend in degrees; the hold ends GAP lower
PINCH_ON, PINCH_OFF = 0.35, 0.50    # finger tip gap / palm size


@dataclass
class HandObs:
    x: float                # palm centre, unit = image height, right is +, 0 = image centre
    y: float                # up is +
    shape: str
    points: np.ndarray      # 21x2 image fractions, for the preview
    depth: float = 0.5      # metres from the camera (relative changes are what counts)
    palm: tuple = ()        # (image palm, world palm): two 6x3 estimates in user space
    bend: float = 0.0       # mean finger bend, degrees
    tip: tuple = (0.0, 0.0) # pinch point or index finger tip, same unit as x and y


def _angle(a, b):
    c = float(a @ b) / (float(np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def features(p: np.ndarray) -> dict:
    """p: 21xN landmarks with equal axis scale."""
    size = max(np.linalg.norm(p[0] - p[9]), np.linalg.norm(p[5] - p[17]), 1e-6)
    bend = [_angle(p[a] - p[0], p[b] - p[a]) + _angle(p[b] - p[a], p[d] - p[b])
            for a, b, _, d in FINGERS]
    return {"pinch": float(np.linalg.norm(p[4] - p[8]) / size), "bend": bend}


def classify(p: np.ndarray, previous: str = OPEN, grab_on: float = GRAB_ON) -> str:
    f = features(p)
    index, middle, ring, little = f["bend"]
    rest, outer = (middle + ring + little) / 3, (ring + little) / 2
    if ring > 90 and little > 90:
        straight = {GRAB: 40, POINT: max(70, 0.55 * outer)}.get(previous, max(55, 0.4 * outer))
        if index < straight:
            return VSIGN if middle < 55 else POINT if middle > 90 else OPEN
    others = [i for i in range(21) if i not in (2, 3, 4)]
    if index > 120 and rest > 120 and f["pinch"] > 0.8 and p[4][1] < p[others, 1].min():
        return THUMB
    if f["pinch"] < (PINCH_OFF if previous == PINCH else PINCH_ON) and index > 50 and rest < 48 \
            and previous != GRAB:
        return PINCH
    held = previous == GRAB
    if (index + 3 * rest) / 4 > grab_on - (GRAB_GAP if held else 0) and index > 20 \
            and little > 12:
        return GRAB
    return OPEN


def observe(image: np.ndarray, world: np.ndarray, width: int, height: int,
            context=lambda x, y: (OPEN, GRAB_ON)) -> HandObs:
    """image: 21x3 fractions; world: 21x3 metres; both from a mirrored picture."""
    px = image * (width, height, width)             # image z has about the scale of image x
    centre = px[[0, 5, 9, 13, 17], :2].mean(axis=0)

    def place(q):
        return (float(q[0]) - width / 2) / height, (height / 2 - float(q[1])) / height
    x, y = place(centre)
    a = px[PALM, :2] - px[PALM, :2].mean(axis=0)
    b = world[PALM, :2] - world[PALM, :2].mean(axis=0)
    pixels_per_metre = float((a * b).sum() / max((b * b).sum(), 1e-9))
    # MediaPipe gives the two hands of one person different sizes. A palm has one size.
    spread = np.linalg.norm(world[PALM] - world[PALM].mean(axis=0))
    pixels_per_metre = max(pixels_per_metre * spread / PALM_SPREAD, 1e-3)
    shape = classify(px, *context(x, y))
    tip = px[8] if shape == POINT else (px[4] + px[8]) / 2
    return HandObs(x, y, shape, image[:, :2], FOCAL * width / pixels_per_metre,
                   (px[PALM] * TO_USER, world[PALM] * TO_USER),
                   sum(features(px)["bend"]) / 4, place(tip))


def turn(before: tuple, after: tuple):
    """Hand rotation between two palms: the mean of the image and the world estimate."""
    a, b = (rot.fit(p, q) for p, q in zip(before, after))
    return rot.qnorm(rot.qmul(rot.scaled(rot.qmul(b, rot.qconj(a)), 0.5), a))


class HandDetector:
    def __init__(self, model: Path = MODEL):
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision
        self._mp = mp
        # A buffer, not a path: the native code can fail on a path with Korean characters.
        options = vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=model.read_bytes()),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=0.5,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        self._detector = vision.HandLandmarker.create_from_options(options)
        self._last_ms = -1

    def detect(self, rgb: np.ndarray, t: float):
        """rgb: mirrored image. Returns [(21x3 image fractions, 21x3 metres)]."""
        ms = max(int(t * 1000), self._last_ms + 1)      # the API needs increasing times
        self._last_ms = ms
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        r = self._detector.detect_for_video(image, ms)
        return [(np.array([[q.x, q.y, q.z] for q in a]), np.array([[q.x, q.y, q.z] for q in b]))
                for a, b in zip(r.hand_landmarks, r.hand_world_landmarks)]

    def close(self):
        self._detector.close()
