"""Small window that stays on top: camera preview, active gesture, targets and settings."""
import tkinter as tk
from tkinter import ttk

import cv2
from PIL import Image, ImageTk

from .gestures import AIM, EXPLODE, HOLD, HOLD2, IDLE, PART, SPIN, Command
from .overlay import HandOverlay
from .winutil import WINDOWS, pause_hotkey

BG, PANEL, LINE, TEXT, DIM = "#16191d", "#20242a", "#343a42", "#eef1f4", "#97a1ac"
COLORS = {IDLE: "#97a1ac", HOLD: "#4cc2ff", HOLD2: "#4cc2ff", SPIN: "#6fe08a",
          EXPLODE: "#ff7d5c", PART: "#ff7d5c", AIM: "#ffc34d"}
NAMES = {IDLE: "대기", HOLD: "잡음", HOLD2: "양손으로 잡음", SPIN: "회전 중",
         EXPLODE: "분해 · 조립", PART: "부품 잡음", AIM: "가리킴"}
SHAPE_COLORS = {"open": "#97a1ac", "grab": "#4cc2ff", "pinch": "#ff7d5c", "point": "#ffc34d",
                "v": "#c79bff", "thumb": "#6fe08a", "call": "#6fe08a"}
SIGNS = {"v": "화면 맞춤", "thumb": "등각 뷰", "point": "중심 이동", "call": "Skydive 부르기"}
DESKTOP_NAMES = {IDLE: "대기", HOLD: "스크롤", HOLD2: "확대 · 축소", EXPLODE: "확대 · 축소",
                 PART: "누름", AIM: "가리킴"}
DESKTOP_SIGNS = {"v": "오른쪽 클릭", "thumb": "재생 · 정지", "call": "Skydive 부르기"}
HELP = (("모델 잡기", "공을 쥐듯 손을 오므리고 움직입니다"),
        ("링크 부품", "부품 위에서 오므리면 링크가 따라옵니다"),
        ("양손 잡기", "벌리면 확대, 기울이면 회전합니다"),
        ("던지기", "돌리면서 손을 펴면 계속 돕니다"),
        ("부품 뽑기", "OK 모양으로 부품을 집어 당깁니다"),
        ("분해 · 조립", "두 손을 OK 모양으로 하고 벌립니다"),
        ("모두 조립", "편 손으로 손뼉을 칩니다"),
        ("맞춤 · 등각", "V 모양 · 엄지 위로"),
        ("중심 이동", "검지로 0.8초 가리킵니다"))
DESKTOP_HELP = (("가리키기", "검지를 펴면 화면에 원이 나타납니다"),
                ("클릭", "가리킨 뒤 엄지와 검지를 붙였다 뗍니다"),
                ("끌기", "붙인 채로 손을 움직입니다"),
                ("오른쪽 클릭", "가리킨 뒤 V 모양을 0.6초 유지합니다"),
                ("스크롤", "손을 오므리고 위아래로 움직입니다"),
                ("확대 · 축소", "두 손을 오므리고 벌리거나 모읍니다"),
                ("재생 · 정지", "한 손 엄지를 위로 0.6초"),
                ("Skydive 부르기", "두 손 엄지를 위로 0.8초"),
                ("Skydive 멈추기", "편 손으로 손뼉을 칩니다"))
BONES = ((0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
         (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18),
         (18, 19), (19, 20), (0, 17))


def rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def draw_hands(image, hands):
    h, w = image.shape[:2]
    for hand in hands:
        pts = [(int(x * w), int(y * h)) for x, y in hand.points]
        color = rgb(SHAPE_COLORS[hand.shape])
        for a, b in BONES:
            cv2.line(image, pts[a], pts[b], color, 2, cv2.LINE_AA)
        for p in pts:
            cv2.circle(image, p, 3, (255, 255, 255), -1, cv2.LINE_AA)
    return image


class App:
    def __init__(self, cfg, links, vision):
        self.cfg, self.links, self.vision = cfg, links, vision
        root = self.root = tk.Tk()
        root.title("Hand CAD Companion")
        root.configure(bg=BG)
        root.attributes("-topmost", True)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.scale = root.winfo_fpixels("1i") / 96.0
        self.width = int(320 * self.scale)
        family = "Malgun Gothic" if WINDOWS else "NanumGothic"
        self.font, self.small = (family, 10), (family, 9)
        self.big = (family, 16, "bold")
        self._save_job = None
        self._style()
        self._build()
        root.update_idletasks()         # start at the lower right corner
        root.geometry("+%d+%d" % (root.winfo_screenwidth() - root.winfo_reqwidth() - 24,
                                  root.winfo_screenheight() - root.winfo_reqheight() - 90))
        self.overlay = HandOverlay(root, self.scale, SHAPE_COLORS, self.font)
        self._hotkey = False        # Tk calls are for the main thread only: _refresh reads this
        pause_hotkey(lambda: setattr(self, "_hotkey", True))
        self._refresh()

    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        for name, on in (("Seg.TRadiobutton", TEXT), ("Flat.TButton", TEXT)):
            s.configure(name, background=PANEL, foreground=on, font=self.font, borderwidth=0,
                        focuscolor=PANEL, padding=(8, 5), anchor="center")
            s.map(name, background=[("selected", "#3a6f8f"), ("active", LINE)])
        s.layout("Seg.TRadiobutton", [("Button.border", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"})]})]})])
        s.configure("TScale", background=BG, troughcolor=PANEL, borderwidth=0)

    def _label(self, parent, text="", font=None, fg=TEXT, **kw):
        return tk.Label(parent, text=text, font=font or self.font, fg=fg, bg=parent["bg"], **kw)

    def _segments(self, parent, var, options, command):
        row = tk.Frame(parent, bg=BG)
        for i, (value, text) in enumerate(options):
            ttk.Radiobutton(row, text=text, value=value, variable=var, command=command,
                            style="Seg.TRadiobutton").grid(row=0, column=i, sticky="ew", padx=1)
            row.columnconfigure(i, weight=1, uniform="s")
        return row

    def _build(self):
        pad = {"padx": 12}
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, pady=(8, 10))

        head = tk.Frame(body, bg=BG)
        head.pack(fill="x", **pad)
        self.mode_label = self._label(head, "대기", self.big, anchor="w")
        self.mode_label.pack(side="left")
        self.fps_label = self._label(head, "", self.small, DIM)
        self.fps_label.pack(side="right", pady=(8, 0))

        self.preview = tk.Label(body, bg=PANEL, fg=DIM, font=self.font, compound="center",
                                wraplength=self.width - 40)
        self.photo = ImageTk.PhotoImage(Image.new("RGB", (self.width, self.width * 3 // 4), PANEL))
        self.preview.configure(image=self.photo)
        self.preview.pack(pady=(6, 8), **pad)

        self.target = tk.StringVar(value=self.cfg.target)
        self._segments(body, self.target, (("auto", "자동"), ("desktop", "일반"),
                                           ("blender", "Blender"),
                                           ("solidworks", "SOLIDWORKS")),
                       self._settings_changed).pack(fill="x", **pad)
        self.status = {}
        for key, link in self.links.items():
            row = tk.Frame(body, bg=BG)
            row.pack(fill="x", pady=(5, 0), **pad)
            dot = self._label(row, "●", self.small, DIM)
            dot.pack(side="left", anchor="n")
            text = self._label(row, "", self.small, DIM, anchor="w", justify="left",
                               wraplength=self.width - 30)
            text.pack(side="left", fill="x")
            self.status[key] = (dot, text)

        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", pady=(10, 0), **pad)
        self.pause_button = None
        for i, (text, fn) in enumerate((("화면 맞춤", lambda: self._post(Command(fit=True))),
                                        ("모두 조립", self.collapse_all),
                                        ("일시정지", self.toggle_pause))):
            b = ttk.Button(row, text=text, command=fn, style="Flat.TButton")
            b.grid(row=0, column=i, sticky="ew", padx=1)
            row.columnconfigure(i, weight=1, uniform="b")
            self.pause_button = b

        self.panel = tk.StringVar(value="help")
        self._segments(body, self.panel, (("help", "CAD"), ("desktop", "일반"),
                                          ("settings", "설정"),
                                          ("none", "접기")),
                       self._show_panel).pack(fill="x", pady=(8, 0), **pad)
        self.panels = {"help": self._help_panel(body, HELP),
                       "desktop": self._help_panel(body, DESKTOP_HELP), "settings": self._settings_panel(body)}
        self._show_panel()
        self._settings_changed(save=False)

    def _help_panel(self, body, lines):
        table = tk.Frame(body, bg=PANEL)
        for i, (name, how) in enumerate(lines):
            pady = (7 if i == 0 else 1, 7 if i == len(lines) - 1 else 1)
            self._label(table, name, self.small).grid(row=i, column=0, padx=10, pady=pady)
            self._label(table, how, self.small, DIM).grid(row=i, column=1, sticky="w", pady=pady)
        return table

    def _settings_panel(self, body):
        panel = tk.Frame(body, bg=BG)

        def line(name):
            row = tk.Frame(panel, bg=BG)
            row.pack(fill="x", pady=(0, 6))
            self._label(row, name, fg=DIM, width=8, anchor="w").pack(side="left")
            return row
        row = line("감도")
        self.sens_label = self._label(row, "", width=5, anchor="e")
        self.sens_label.pack(side="right")
        self.sens = tk.DoubleVar(value=self.cfg.sensitivity)
        ttk.Scale(row, from_=0.3, to=2.5, variable=self.sens,
                  command=lambda _: self._settings_changed()).pack(side="left", fill="x",
                                                                   expand=True)
        row = line("분해 방향")
        self.axis = tk.StringVar(value="auto")
        self._segments(row, self.axis, (("auto", "자동"), ("x", "X"), ("y", "Y"), ("z", "Z")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("깊이")
        self.depth = tk.IntVar(value=int(self.cfg.invert_depth))
        self._segments(row, self.depth, ((0, "밀면 확대"), (1, "당기면 확대")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("던지기")
        self.inertia = tk.IntVar(value=int(self.cfg.inertia))
        self._segments(row, self.inertia, ((1, "계속 돌기"), (0, "바로 멈춤")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("잡는 대상")
        self.grab_parts = tk.IntVar(value=int(self.cfg.grab_parts))
        self._segments(row, self.grab_parts, ((1, "링크 부품"), (0, "모델만")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("Skydive")
        self.with_skydive = tk.IntVar(value=int(self.cfg.with_skydive))
        self._segments(row, self.with_skydive, ((1, "함께 사용"), (0, "안 함")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("미리보기")
        self.show_camera = tk.IntVar(value=int(self.cfg.show_camera))
        self._segments(row, self.show_camera, ((0, "손 모양만"), (1, "카메라")),
                       self._settings_changed).pack(side="left", fill="x", expand=True)
        row = line("카메라")
        self.camera = tk.IntVar(value=self.cfg.camera)
        self._segments(row, self.camera, tuple((i, str(i)) for i in range(4)),
                       self._camera_changed).pack(side="left", fill="x", expand=True)
        self._label(panel, "Ctrl+Alt+H: 일시정지 / 다시 시작", self.small, DIM,
                    anchor="w").pack(fill="x")
        return panel

    def _show_panel(self):
        for name, panel in self.panels.items():
            if name == self.panel.get():
                panel.pack(fill="x", padx=12, pady=(8, 0))
            else:
                panel.pack_forget()

    # -- actions -----------------------------------------------------------
    def _post(self, cmd):
        key = self.vision.pick_target()
        if key and self.links[key].cad:         # the buttons are for the CAD programs only
            self.links[key].post(cmd)

    def collapse_all(self):
        for link in self.links.values():
            if link.cad:
                link.post(Command(collapse=True))

    def toggle_pause(self):
        self.vision.paused = not self.vision.paused
        self.pause_button.configure(text="다시 시작" if self.vision.paused else "일시정지")

    def _settings_changed(self, save=True):
        self.cfg.target = self.target.get()
        self.cfg.sensitivity = round(self.sens.get(), 2)
        self.cfg.invert_depth = bool(self.depth.get())
        self.cfg.inertia = bool(self.inertia.get())
        self.cfg.grab_parts = bool(self.grab_parts.get())
        self.cfg.with_skydive = bool(self.with_skydive.get())
        self.cfg.show_camera = bool(self.show_camera.get())
        self.sens_label.configure(text="%.1f×" % self.cfg.sensitivity)
        for link in self.links.values():
            link.axis = self.axis.get()
        if save:                        # one write after the slider stops
            if self._save_job:
                self.root.after_cancel(self._save_job)
            self._save_job = self.root.after(500, self.cfg.save)

    def _camera_changed(self):
        self.cfg.camera = self.camera.get()
        self.cfg.save()
        self.vision.reopen = True

    def close(self):
        self.cfg.save()
        self.vision.stop()
        for link in self.links.values():
            link.stop()                 # each link assembles its parts again before it ends
        for link in self.links.values():
            link.join(4)
        self.vision.join(2)
        self.root.destroy()

    # -- display -----------------------------------------------------------
    def _refresh(self):
        if self._hotkey:
            self._hotkey = False
            self.toggle_pause()
        s, active = self.vision.snapshot, self.links.get(self.vision.active)
        names, signs = (NAMES, SIGNS) if active is None or active.cad else \
            (DESKTOP_NAMES, DESKTOP_SIGNS)
        if self.vision.paused:
            name, color, note = "일시정지", DIM, "카메라가 꺼져 있습니다."
        else:
            name, color = names.get(s.mode, "대기"), COLORS.get(s.mode, DIM)
            note = s.error or ("" if s.image is not None else "카메라를 시작합니다.")
            if 0 < s.progress and s.sign in signs:
                name = "%s %d%%" % (signs[s.sign], s.progress * 100)
                color = SHAPE_COLORS[s.sign]
        self.mode_label.configure(text=name, fg=color)
        self.fps_label.configure(text="%.0f fps" % s.fps if s.image is not None else "")
        size = (self.width, self.width * 3 // 4)
        if s.image is not None and not note:
            image = s.image.copy()
            if not self.cfg.show_camera:
                image[:] = rgb(PANEL)
            image = draw_hands(image, s.hands)
            h, w = image.shape[:2]
            k = max(size[0] / w, size[1] / h)
            image = cv2.resize(image, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)
            y, x = (image.shape[0] - size[1]) // 2, (image.shape[1] - size[0]) // 2
            picture = Image.fromarray(image[y:y + size[1], x:x + size[0]])
        else:
            picture = Image.new("RGB", size, PANEL)
        self.photo = ImageTk.PhotoImage(picture)
        self.preview.configure(image=self.photo, text=note)
        self.overlay.update(active if hasattr(active, "area") and not self.vision.paused else None)
        for key, (dot, text) in self.status.items():
            link = self.links[key]
            line = link.name_ko + (": 연결됨" if link.connected else "")
            if link.connected and link.factor > 0:
                line += " · 분해 %d%%" % (link.factor * 100)
            if link.part:
                line += " · 부품 " + link.part
            if key == self.vision.active and link.connected:
                line += " · 조작 대상"
            if link.message:
                line += (" · " if link.connected else ": ") + link.message
            dot.configure(fg="#6fe08a" if link.connected else LINE)
            text.configure(text=line, fg=TEXT if link.connected else DIM)
        self.root.after(25, self._refresh)

    def run(self):
        self.root.mainloop()
