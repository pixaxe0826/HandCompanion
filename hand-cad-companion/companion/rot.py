"""Small rotation helpers. Quaternions are (w, x, y, z)."""
import math

import numpy as np

IDENTITY = (1.0, 0.0, 0.0, 0.0)


def qmul(a, b):
    w, x, y, z = a
    p, q, r, s = b
    return (w * p - x * q - y * r - z * s, w * q + x * p + y * s - z * r,
            w * r - x * s + y * p + z * q, w * s + x * r - y * q + z * p)


def qconj(q):
    return q[0], -q[1], -q[2], -q[3]


def qnorm(q):
    n = math.sqrt(sum(v * v for v in q)) or 1.0
    s = -1.0 if q[0] < 0 else 1.0           # keep the short way round
    return tuple(s * v / n for v in q)


def from_rotvec(v):
    angle = math.sqrt(sum(c * c for c in v))
    if angle < 1e-9:
        return IDENTITY
    k = math.sin(angle / 2) / angle
    return (math.cos(angle / 2), v[0] * k, v[1] * k, v[2] * k)


def to_rotvec(q):
    q = qnorm(q)
    s = math.sqrt(q[1] ** 2 + q[2] ** 2 + q[3] ** 2)
    k = 2.0 if s < 1e-9 else 2 * math.atan2(s, q[0]) / s
    return q[1] * k, q[2] * k, q[3] * k


def scaled(q, k):
    return from_rotvec([c * k for c in to_rotvec(q)])


def angle(q):
    return math.sqrt(sum(c * c for c in to_rotvec(q)))


def between(a, b):
    """The shortest rotation from direction a to direction b."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    c = np.cross(a, b)
    return qnorm((1.0 + float(a @ b), *map(float, c))) if a @ b > -0.999 else IDENTITY


def fit(p, q):
    """The rotation that turns point set p into point set q (Kabsch)."""
    a, b = p - p.mean(axis=0), q - q.mean(axis=0)
    u, _, vt = np.linalg.svd(a.T @ b)
    d = np.diag([1.0, 1.0, np.sign(np.linalg.det(vt.T @ u.T))])
    return from_matrix(vt.T @ d @ u.T)


def from_matrix(m):
    t = np.trace(m)
    if t > 0:
        s = math.sqrt(t + 1) * 2
        return qnorm((s / 4, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s,
                      (m[1, 0] - m[0, 1]) / s))
    i = int(np.argmax(np.diag(m)))
    j, k = (i + 1) % 3, (i + 2) % 3
    s = math.sqrt(max(1 + m[i, i] - m[j, j] - m[k, k], 1e-12)) * 2
    q = [0.0] * 4
    q[0] = (m[k, j] - m[j, k]) / s
    q[i + 1], q[j + 1], q[k + 1] = s / 4, (m[j, i] + m[i, j]) / s, (m[k, i] + m[i, k]) / s
    return qnorm(q)
