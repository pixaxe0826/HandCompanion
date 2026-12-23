import argparse
import sys
import traceback

from .config import Config, config_path


def main():
    p = argparse.ArgumentParser(prog="companion")
    p.add_argument("--video", help="use a video file, not the camera")
    p.add_argument("--check-solidworks", action="store_true",
                   help="test each SOLIDWORKS function and set the directions")
    args = p.parse_args()
    if args.check_solidworks:
        from .check_solidworks import main as check
        return check()
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except OSError:
            pass
    from .targets.blender import BlenderLink
    from .targets.desktop import DesktopLink
    from .targets.solidworks import SolidWorksLink
    from .ui import App
    from .vision import Vision
    cfg = Config.load()
    links = {"blender": BlenderLink(cfg), "solidworks": SolidWorksLink(cfg),
             "desktop": DesktopLink(cfg)}
    for link in links.values():
        link.start()
    vision = Vision(cfg, links, args.video)
    vision.start()
    App(cfg, links, vision).run()
    return 0


def start():
    if sys.stderr is not None:
        return main()
    # pythonw.exe has no console: write the log to a file and show a fatal error in a window.
    path = config_path().with_name("companion.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(path, "w", encoding="utf-8", buffering=1)
    try:
        return main()
    except Exception as e:
        traceback.print_exc()
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "%s\n\n%s" % (e, path), "Hand CAD Companion", 0x10)
        return 1


if __name__ == "__main__":
    sys.exit(start())
