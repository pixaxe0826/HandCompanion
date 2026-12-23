"""Makes hand_companion_blender.zip from the add-on source and the shared math files."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "blender_addon" / "hand_companion"
OUT = ROOT / "hand_companion_blender.zip"

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(SRC.iterdir()):
        if f.is_file():
            z.write(f, "hand_companion/" + f.name)
    for name in ("explode_math.py", "link_graph.py", "link_solver.py"):
        z.write(ROOT / "companion" / name, "hand_companion/" + name)
print(OUT)
