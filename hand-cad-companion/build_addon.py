"""Makes hand_companion_blender.zip from the add-on source and the shared explode math."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "blender_addon" / "hand_companion"
OUT = ROOT / "hand_companion_blender.zip"

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(SRC.iterdir()):
        if f.is_file():
            z.write(f, "hand_companion/" + f.name)
    z.write(ROOT / "companion" / "explode_math.py", "hand_companion/explode_math.py")
print(OUT)
