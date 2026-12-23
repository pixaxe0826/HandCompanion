"""Interactive check of the SOLIDWORKS link. It moves the model and asks what you saw."""
import math
import time

import numpy as np

from . import rot
from .config import Config, config_path
from .gestures import Command
from .targets.solidworks import ASSEMBLY, Session, attach
from .targets.sw_grip import Frame, centre, movable


def yes(question):
    while True:
        a = input(question + " (y/n) ").strip().lower()
        if a in ("y", "n", "ㅛ", "ㅜ"):
            return a in ("y", "ㅛ")


def animate(session, cmd_of_step, steps=30):
    for _ in range(steps):
        message = session.apply(cmd_of_step)
        if message:
            print("  " + message)
            return False
        time.sleep(0.02)
    return True


def drag_linked_part(session):
    """Takes the first component that the mates let move and leads it round a small circle.

    True / False = the user saw it or not, None = there is no such component.
    """
    doc, view = session.view()
    rect = session.window_rect(view.call("GetViewHWnd"))
    if not rect:
        print("  모델 창의 크기를 읽을 수 없습니다.")
        return False
    frame = Frame(view, rect[2:])
    for component in doc.call("GetComponents", True) or ():
        box = None if component.call("IsSuppressed") else component.call("GetBox", False, False)
        if not box or movable(component)[0] is None:
            continue
        x, y = frame.pixel(centre(box))
        at = float(x / frame.width), float(1 - y / frame.height)
        message = session.apply(Command(hold=True, grab=at))
        if message:
            print("  " + message)
        if session.grip:
            break
    if not session.grip:
        return None
    grip, far, live, slow = session.grip, 0.0, False, 0.0
    print("  잡은 부품:", grip.name)
    start = grip._pose()
    try:
        for i in range(1, 91):
            a = 2 * math.pi * i / 90
            hand = (at[0] + 0.08 * math.sin(a), at[1] + 0.08 * (1 - math.cos(a)), 0.0)
            t = time.monotonic()
            message = session.apply(Command(carry=hand, carry_turn=rot.IDENTITY))
            slow = max(slow, time.monotonic() - t)
            if message:
                print("  " + message)
                return False
            now = grip._pose()
            far = max(far, *(float(np.abs(p - q).max()) for p, q in zip(now, start)))
            live = live or far > 1e-6
            time.sleep(0.02)
    finally:
        session.let_go()
    print("  끄는 동안 위치 갱신: %s, 가장 느린 단계: %.0f ms" % ("예" if live else "아니요", slow * 1000))
    return yes("부품이 작은 원을 따라 움직였고, 연결된 부품도 함께 움직였습니까?")


def main():
    import pythoncom
    pythoncom.CoInitialize()
    cfg = Config.load()
    try:
        session = Session(attach(), cfg)
    except pythoncom.com_error as e:
        print("[실패] 실행 중인 SOLIDWORKS를 찾을 수 없습니다.", e)
        print("SOLIDWORKS를 관리자 권한으로 실행했으면 이 파일도 관리자 권한으로 실행하십시오.")
        return 1
    print("[확인] SOLIDWORKS 버전:", session.app.call("RevisionNumber"))
    doc, view = session.view()
    if view is None:
        print("[실패] 어셈블리 문서를 연 뒤 다시 실행하십시오.")
        return 1
    failed = []

    def step(name, cmd, question, on_no):
        print("\n--", name)
        try:
            if not animate(session, cmd, 1 if cmd.fit or cmd.home else 30):
                failed.append(name)
                return
            if yes(question):
                print("[확인]", name)
            else:
                on_no()
        except pythoncom.com_error as e:
            failed.append(name)
            print("[실패]", name, e)

    def flip(field):
        def run():
            setattr(cfg, field, -getattr(cfg, field))
            print("[수정] 방향을 반대로 바꿨습니다.")
        return run

    def mark(name):
        return lambda: failed.append(name)

    step("좌우 회전", Command(turn=rot.from_rotvec((0, 0.03, 0))), "모델의 앞면이 오른쪽으로 돌았습니까?",
         flip("sw_rot_y_sign"))
    step("상하 회전", Command(turn=rot.from_rotvec((0.03, 0, 0))), "모델의 앞면이 아래쪽으로 돌았습니까?",
         flip("sw_rot_x_sign"))
    step("비틀기", Command(turn=rot.from_rotvec((0, 0, 0.03))),
         "모델이 화면에서 시계 반대 방향으로 돌았습니까?", flip("sw_rot_z_sign"))
    step("좌우 이동", Command(pan_x=0.01), "모델이 오른쪽으로 갔습니까?", flip("sw_pan_x_sign"))
    step("상하 이동", Command(pan_y=0.01), "모델이 위로 갔습니까?", flip("sw_pan_y_sign"))
    step("확대", Command(zoom=1.02), "모델이 커졌습니까?", mark("확대"))
    step("화면 맞춤", Command(fit=True), "모델이 화면에 맞습니까?", mark("화면 맞춤"))
    step("등각 뷰", Command(home=True), "등각 뷰로 바뀌었습니까?", mark("등각 뷰"))
    if doc.call("GetType") == ASSEMBLY:
        print("\n-- 링크된 부품 끌기 (부품의 실제 위치가 바뀝니다. 사본에서 시험하십시오)")
        if yes("이 시험을 하겠습니까?"):
            try:
                result = drag_linked_part(session)
                if result is None:
                    print("메이트로 연결되고 움직일 수 있는 부품이 없어서 시험하지 않았습니다.")
                elif result:
                    print("[확인] 링크된 부품 끌기")
                else:
                    failed.append("링크된 부품 끌기")
            except pythoncom.com_error as e:
                failed.append("링크된 부품 끌기")
                print("[실패] 링크된 부품 끌기", e)

        def other_mode():
            session.collapse()
            cfg.sw_presentation_absolute = not cfg.sw_presentation_absolute
            print("다른 변환 방식으로 다시 시험합니다.")
            if not animate(session, Command(explode=0.03)) or \
                    not yes("이번에는 부품이 제자리에서 바깥으로 벌어졌습니까?"):
                cfg.sw_presentation_absolute = False
                failed.append("분해")
        try:
            step("분해", Command(explode=0.03), "부품이 제자리에서 바깥으로 벌어졌습니까?", other_mode)
        finally:
            session.collapse()
        if not yes("부품이 원래 위치로 돌아왔습니까?"):
            failed.append("조립")
    else:
        print("\n-- 분해: 어셈블리가 아니므로 시험하지 않았습니다.")
    cfg.save()
    print("\n설정 저장:", config_path())
    print("결과:", "모든 항목 정상" if not failed else "실패 항목 = " + ", ".join(failed))
    return 1 if failed else 0
