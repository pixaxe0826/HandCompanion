"""Settings. The file is JSON, in %APPDATA%\\HandCadCompanion\\config.json on Windows."""
import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def config_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "HandCadCompanion" / "config.json"


@dataclass
class Config:
    camera: int = 0
    target: str = "auto"            # auto | desktop | blender | solidworks
    sensitivity: float = 1.0        # multiplies all motion
    move_gain: float = 1.4          # view heights for a hand move equal to the image height
    turn_gain: float = 1.5          # model angle / hand angle
    depth_gain: float = 1.6         # exponent on the distance ratio
    invert_depth: bool = False      # False: a hand that goes to the screen makes the model larger
    stretch_gain: float = 1.3       # exponent on the ratio of the distance between two hands
    explode_gain: float = 2.0       # explode factor for a distance change equal to the image height
    inertia: bool = True            # the model spins on after a throw
    grab_parts: bool = True         # a hold on a linked part moves the linkage, not the view
    with_skydive: bool = True       # pointing moves only a mark; signs call and stop Skydive
    skydive_hotkey: str = "ctrl+shift+space"    # the default of ChatGPT on Windows
    show_camera: bool = False       # an agent that sees the screen would see the picture too
    input_block_s: float = 0.6      # no new gesture starts this soon after a key or mouse input
    blender_port: int = 47813
    # SOLIDWORKS direction signs. "check_solidworks.bat" sets them.
    sw_rot_x_sign: int = 1
    sw_rot_y_sign: int = 1
    sw_rot_z_sign: int = 1
    sw_pan_x_sign: int = 1
    sw_pan_y_sign: int = 1
    # False: PresentationTransform is an offset from the real position (as in the API example).
    sw_presentation_absolute: bool = False

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        try:
            raw = json.loads(config_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cfg
        for f in fields(cls):
            value = raw.get(f.name)
            default = getattr(cfg, f.name)
            if isinstance(default, str) and isinstance(value, str):
                setattr(cfg, f.name, value)
            elif isinstance(default, (int, float)) and isinstance(value, (int, float)):
                setattr(cfg, f.name, type(default)(value))
        return cfg

    def save(self) -> None:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
