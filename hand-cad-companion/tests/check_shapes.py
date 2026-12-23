"""Checks the hand-shape rules with recorded hands.

Data: keypoint.csv from github.com/kinivi/hand-gesture-recognition-mediapipe
      (model/keypoint_classifier/), 4787 MediaPipe hands with labels.
Use:  python tests/check_shapes.py path/to/keypoint.csv
"""
import csv
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion.hands import classify

LABELS = ["Open", "Close", "Pointer", "OK"]
table = {n: Counter() for n in LABELS}
for row in csv.reader(open(sys.argv[1])):
    table[LABELS[int(row[0])]][classify(np.array(row[1:], float).reshape(21, 2))] += 1
for name, c in table.items():
    n = sum(c.values())
    print("%-8s n=%4d  " % (name, n) + "  ".join("%s %.1f%%" % (k, 100 * v / n)
                                                 for k, v in c.most_common()))
