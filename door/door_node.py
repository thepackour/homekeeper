"""현관 메인 프로그램.

카드 → 얼굴 확인 → (위험 점수에 따라) 리모컨 비밀번호 → (점수가 높으면) 월패드 허락 → 문 열림.
월패드나 폰이 보내는 출입 허락(home/cmd/approve {"ok":1})은 현관이 직접 듣고 문을 연다. 허브는 기록만 한다.
인증 결과, 문 열림, 나가기 버튼, 서성임, 방문자 사진을 MQTT로 보낸다.
서성임은 초음파 50cm 안 + 카메라에 사람이 보일 때만 센다 (loiter.py, person_check.py).
대기 화면은 1초마다 다시 쓴다: 첫 줄 사람·서성임 상태(PERSON 3s / STAYING 12s), 둘째 줄 초음파 거리.
규약은 docs/mqtt.md, 위험 점수 기준은 제안서 7.3을 따른다.
문 열림은 서보(SG90)가 걸쇠를 돌리고, LCD 글자와 부저로도 알린다. 10초 뒤 다시 잠근다.
허브 살아 있음 신호가 3초 끊기면 판단을 이어받는다(규약): 기억해 둔 인원·모드·의심 단계를 지금 브로커에
다시 남기고, 허브가 돌아올 때까지 문으로 드나드는 인원을 센다.

Pi:     python3 door_node.py
노트북: python door_node.py --fake --no-camera --broker localhost
"""
import argparse
import logging
import sys
import time
from pathlib import Path
from time import monotonic

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent))  # 저장소 맨 위에서 common/ 을 찾는다

from common.mqtt_node import Node, load_config  # noqa: E402

from door_setup import check_password, load_data  # noqa: E402
from loiter import LoiterWatch  # noqa: E402
from uno_link import load_ir_labels  # noqa: E402

log = logging.getLogger("door")

# 시간 (초)
FACE_WAIT_SEC = 3          # 카드를 댄 뒤 얼굴을 기다리는 시간 (등록된 얼굴이 보이면 바로 넘어감)
FACE_BEFORE_SEC = 3        # 카드를 대기 직전에 본 얼굴도 인정
FACE_RESULT_SEC = 2        # 얼굴 결과("YUNGYO FACE OK" / "FACE CHECK FAIL")를 LCD에 이만큼 보여 준다
PASSWORD_TIMEOUT_SEC = 20  # 리모컨을 이만큼 안 누르면 취소
APPROVE_TIMEOUT_SEC = 60   # 월패드 허락을 기다리는 시간
OPEN_SEC = 10              # 문(서보) 열림 유지 시간. 지나면 자동 잠김 (제안서 5초 → 11-22 시연 편의로 10초)
MESSAGE_SEC = 2            # "UNKNOWN CARD" 같은 안내를 보여 주는 시간
LOCKOUT_SEC = 30           # 비밀번호 3번 틀리면 이만큼 카드를 받지 않음
LOITER_MEMORY_SEC = 600    # 제안서: 10분 안에 서성임이 있었으면 +2
PERSON_HOLD_SEC = 2        # 카메라가 이 시간 안에 사람을 봤으면 "사람 있음" (1초에 한 번 보고, 한 번 놓쳐도 이어지게)
IDLE_REFRESH_SEC = 1       # 대기 화면(사람·서성임 상태, 거리)을 다시 쓰는 간격
HUB_LOST_SEC = 3           # 허브 살아 있음 신호가 이만큼 없으면 판단을 이어받는다 (규약)
STALE_STATE_SEC = 3        # 예비 브로커로 옮긴 직후 이만큼은 그 브로커에 남아 있던 옛 상태값을 믿지 않는다

# 위험 점수 (제안서 7.3)
SCORE_NIGHT = 2            # 새벽 0~6시
SCORE_FACE = 2             # 얼굴 불일치, 미인식
SCORE_LOITER = 2           # 10분 안에 문 앞 서성임
SCORE_AWAY = 1             # 외출 모드
SCORE_PW_ERROR = 1         # 비밀번호 오류 1번마다
NEED_PASSWORD = 2          # 2~3점: 카드 + 비밀번호
NEED_APPROVE = 4           # 4점 이상: 카드 + 비밀번호 + 월패드 허락
ALARM_LEVEL = 3            # 이 의심 단계(전체 경보) 중에는 월패드 허락이 필요

MAX_PW_ERRORS = 3
MAX_PASSWORD_LEN = 8

# 소리 (주파수 Hz, 밀리초). 우노는 소리 나는 동안 멈추므로 짧게 쓴다.
KEY_BEEP = ((2093, 40),)
OK_BEEP = ((1568, 120),)
ERROR_BEEP = ((440, 300),)
FACE_FAIL_BEEP = ((880, 150), (0, 120), (880, 150), (0, 120), (880, 150))  # 0 Hz = 쉬는 틈 (삐 삐 삐)
OPEN_MELODY = ((1047, 100), (1319, 100), (1568, 160))
ALARM = ((880, 400), (660, 400), (880, 400), (660, 400))


def without_t(msg):
    """받은 메시지에서 보낸 시각 "t"를 뺀다. 다시 보낼 때 새 시각이 붙게."""
    return {key: value for key, value in msg.items() if key != "t"}


class Door:
    def __init__(self, uno, node, faces, data, loiter):
        self.uno = uno
        self.node = node
        self.faces = faces
        self.data = data
        self.loiter = loiter
        self.labels = load_ir_labels()
        self.screen = ["", ""]
        self.state = "idle"       # idle / face / face_result / password / approve / open / message
        self.deadline = 0.0
        self.locked_until = 0.0
        self.pw_errors = 0        # 성공할 때까지 쌓이는 비밀번호 오류 횟수

        # 지금 진행 중인 인증
        self.name = None
        self.card_time = 0.0
        self.face = "none"
        self.score = 0
        self.last_cm = -1         # 마지막 초음파 거리 (cm, 못 재면 -1). 대기 화면 오른쪽 아래에 보여 준다
        self.person = False       # 카메라에 사람이 보이는지 (마지막으로 본 값)
        self.idle_lines = ("", "")
        self.idle_next = 0.0      # 대기 화면을 다음에 다시 쓸 시각
        self.method = "card"
        self.typed = ""

        # 허브와 월패드가 보내는 집 상태 (MQTT 스레드에서 값만 바꾼다)
        self.mode = "home"
        self.suspicion = 0
        self.loiter_until = 0.0
        self.loiter_cleared = 0.0  # 출입 성공으로 서성임 기록을 지운 시각 (time.time())
        self.approve_ok = None
        self.approve_at = 0.0
        self.approve_done = 0.0   # 메인 루프가 마지막으로 처리한 허락의 시각

        # 허브 판단 이어받기. 이어받을 때 다시 남기려고 허브가 보낸 상태를 받은 그대로 기억해 둔다
        self.mode_msg = {"mode": "home"}
        self.suspicion_msg = {"level": 0}
        self.occupancy = 0
        self.have_state = False      # 상태를 한 번이라도 받았나 (처음 켜졌을 때는 예비 브로커 값이라도 쓴다)
        self.stale_until = 0.0       # 이 시각 전에 받은 상태값은 예비 브로커에 남아 있던 옛 값으로 보고 버린다
        self.hub_seen = monotonic()  # 허브 살아 있음 신호를 마지막으로 받은 시각
        self.judging = False         # 지금 현관이 판단을 맡고 있나
        self.judge_since = 0.0       # 이어받은 시각 (time.time())
        self.hub_back = False        # 이어받은 뒤에 허브 신호가 다시 왔나
        node.on_broker_change = self.broker_changed
        self.subscribe()

    # ---------- MQTT ----------

    def subscribe(self):
        node = self.node

        @node.on("home/state/mode")
        def on_mode(msg, topic):
            if self.trust_state(topic, msg):
                self.mode = msg.get("mode", self.mode)
                self.mode_msg = without_t(msg)

        @node.on("home/state/suspicion")
        def on_suspicion(msg, topic):
            if self.trust_state(topic, msg):
                self.suspicion = int(msg.get("level") or 0)
                self.suspicion_msg = without_t(msg)

        @node.on("home/state/occupancy")
        def on_occupancy(msg, topic):
            if self.trust_state(topic, msg):
                self.occupancy = max(0, int(msg.get("n") or 0))

        @node.on("home/state/risk")
        def on_risk(msg, topic):
            if self.trust_state(topic, msg):
                value = msg.get("loiter_until")
                self.loiter_until = float(value) if isinstance(value, (int, float)) else 0.0

        @node.on("home/status/hub")
        def on_hub_status(msg, topic):
            if msg.get("alive") != 1:
                return  # alive:0(허브 LWT) 뒤로는 신호가 끊기므로 3초 뒤 이어받는다
            self.hub_seen = monotonic()
            # 이어받은 뒤에 허브가 새로 보낸 신호만 '돌아옴'으로 본다 (브로커에 남은 옛 신호는 아님)
            if self.judging and float(msg.get("t") or time.time()) > self.judge_since:
                self.hub_back = True

        @node.on("home/cmd/approve")
        def on_approve(msg, topic):
            self.approve_ok = msg.get("ok")
            self.approve_at = monotonic()

    def publish(self, topic, payload=None):
        self.node.publish(topic, payload)
        if payload and "img" in payload:
            log.info("-> %s (photo %d KB)", topic, len(payload["img"]) // 1024)
        else:
            log.info("-> %s %s", topic, payload or "")

    # ---------- 허브 판단 이어받기 ----------

    def trust_state(self, topic, msg):
        """받은 home/state 값을 기억해도 되나.

        예비 브로커로 옮기면 그 브로커에 남아 있던(retain) 옛 상태가 바로 들어온다. 이걸 받으면 허브가 마지막으로
        보낸 값을 잃으므로, 옮긴 직후 STALE_STATE_SEC 동안은 버린다. 다만 막 켜져서 아는 값이 없으면 받아 둔다.
        """
        if monotonic() < self.stale_until and self.have_state:
            log.info("Ignore old %s on backup broker: %s", topic, without_t(msg))
            return False
        self.have_state = True
        return True

    def broker_changed(self, index, broker):
        """브로커가 바뀌면 이어받기를 멈추고, 새 브로커에서 허브 신호를 3초 다시 기다린다. (MQTT 스레드)"""
        self.stale_until = monotonic() + STALE_STATE_SEC if index > 0 else 0.0
        self.hub_seen = monotonic()
        if self.judging:
            self.judging = False
            log.info("Broker changed to %s: stop judging, wait for the hub again", broker["host"])

    def check_hub(self, now):
        """허브 신호가 HUB_LOST_SEC 끊기면 이어받고, 허브가 다시 신호를 보내면 멈춘다."""
        if not self.node.connected:
            self.hub_seen = now  # 브로커에 다시 붙은 뒤부터 3초를 센다
            return
        if self.judging:
            if self.hub_back:
                self.judging = False
                log.info("Hub is back: hub judges again (people %d)", self.occupancy)
        elif now - self.hub_seen >= HUB_LOST_SEC:
            self.take_over()

    def take_over(self):
        """기억해 둔 값을 지금 브로커에 retain으로 다시 남긴다. 예비 브로커에 남아 있던 옛 값이 이걸로 덮인다."""
        self.judging, self.hub_back, self.judge_since = True, False, time.time()
        log.warning("No signal from the hub for %ds: door judges now (people %d, mode %s, level %s)",
                    HUB_LOST_SEC, self.occupancy, self.mode_msg.get("mode"), self.suspicion_msg.get("level"))
        self.publish("home/state/judge", {"node": "door"})
        self.publish("home/state/occupancy", {"n": self.occupancy})
        self.publish("home/state/mode", self.mode_msg)
        self.publish("home/state/suspicion", self.suspicion_msg)

    def count_people(self, change):
        """이어받는 동안만: 들어오면 +1(인증, 원격 허락), 나가기 버튼이면 -1. 평소에는 허브가 센다."""
        if not self.judging:
            return
        self.occupancy = max(0, self.occupancy + change)
        self.publish("home/state/occupancy", {"n": self.occupancy})

    # ---------- LCD, 부저 ----------

    def show(self, top, bottom=""):
        for line, text in enumerate((top, bottom)):
            text = text[:16]
            if self.screen[line] != text:  # 바뀐 줄만 보낸다
                self.uno.lcd(line, text)
                self.screen[line] = text

    def sound(self, notes):
        for frequency, milliseconds in notes:
            if frequency:
                self.uno.beep(frequency, milliseconds)
            else:
                self.uno.rest(milliseconds)  # 다음 소리를 이만큼 늦게 보낸다

    def message(self, now, top, bottom="", notes=None, seconds=MESSAGE_SEC):
        self.state, self.deadline = "message", now + seconds
        self.show(top, bottom)
        if notes:
            self.sound(notes)

    def with_risk(self, text):
        """LCD 첫 줄 끝에 위험 점수를 붙인다. 데모 때 왜 비밀번호를 묻는지 바로 보이게."""
        full = f"{text} RISK {self.score}"
        return full if len(full) <= 16 else f"{text} R{self.score}"

    def show_idle(self, now):
        """대기 화면. 글자는 1초에 한 번만 새로 만들고, 다른 화면에서 돌아오면 바로 다시 그린다."""
        if now >= self.idle_next:
            # 1초 간격을 지켜서 초가 건너뛰지 않게. 다른 화면에 있다 돌아왔으면 지금부터 다시 센다
            on_time = now - self.idle_next < IDLE_REFRESH_SEC
            self.idle_next = (self.idle_next if on_time else now) + IDLE_REFRESH_SEC
            if now < self.locked_until:
                bottom = f"LOCKED {int(self.locked_until - now) + 1}S"
            else:
                distance = f"{self.last_cm}cm" if self.last_cm >= 0 else "--"
                bottom = f"TAP CARD{distance:>8}"  # 예: "TAP CARD    25cm"
            self.idle_lines = (self.status_line(now), bottom)
        self.show(*self.idle_lines)

    def status_line(self, now):
        """대기 화면 첫 줄: HOMEKEEPER / PERSON (멀리) / PERSON 3s (50cm 안, 5초 세는 중)
        / STAYING 12s (서성임) / STAYING 34s !! (30초 넘음). 허브 연결이 끊기면 끝에 OFF."""
        stayed = self.loiter.stayed(now)
        seconds = int(stayed + 0.01) if stayed is not None else 0  # 0.9999초가 0으로 내려가지 않게
        if self.loiter.active:
            text = f"STAYING {seconds}s" + (" !!" if self.loiter.state == "over30" else "")
        elif stayed is not None:
            text = f"{'PERSON' if self.can_see_people else 'NEAR'} {seconds}s"  # 카메라가 없으면 NEAR
        elif self.person:
            text = "PERSON"
        else:
            text = "HOMEKEEPER"
        if not self.node.connected:
            if text == "HOMEKEEPER":
                return "HOMEKEEPER (OFF)"
            if len(text) > 12:
                text = text.replace(" !!", "!")
            text = f"{text[:12]} OFF"
        return text

    # ---------- 우노 메시지 ----------

    def handle(self, line, now):
        if line == "READY":  # 우노가 다시 켜졌으면 화면을 다시 그린다
            self.screen = ["", ""]
        elif line.startswith("RC522:"):
            log.info("Card reader chip version %s", line[6:])
        elif line == "BTN":
            self.exit_button(now)
        elif line.startswith("CARD:"):
            self.card(line[5:], now)
        elif line.startswith("IR:"):
            self.remote(self.labels.get(line[3:]), now)
        elif line.startswith("DIST:"):
            try:
                self.distance(int(line[5:]), now)
            except ValueError:
                pass

    def exit_button(self, now):
        """나가기 버튼은 언제나 문을 연다 (제안서). 진행 중이던 인증은 취소된다."""
        log.info("Exit button")
        self.publish("home/door/exit")
        self.count_people(-1)
        self.open_door(now, "exit", "GOODBYE")

    def card(self, uid, now):
        if self.state != "idle":
            return
        if now < self.locked_until:
            self.sound(ERROR_BEEP)
            return
        self.data = load_data()  # 등록을 바꿨으면 다시 켜지 않아도 반영
        name = self.data["cards"].get(uid)
        if name is None:
            log.info("Unknown card %s", uid)
            self.method, self.face, self.score = "card", "none", 0
            self.publish("home/door/auth", {"result": "fail", "method": "card"})
            self.message(now, "UNKNOWN CARD", "", ERROR_BEEP)
            return
        log.info("Card %s (%s)", uid, name)
        self.name, self.card_time = name, now
        self.method, self.typed, self.face = "card", "", "none"
        self.state, self.deadline = "face", now + FACE_WAIT_SEC
        self.show(f"HELLO {name.upper()}", "LOOK AT CAMERA")
        self.sound(OK_BEEP)

    def remote(self, key, now):
        if self.state != "password" or key is None:
            return
        self.deadline = now + PASSWORD_TIMEOUT_SEC
        if key == "CONFIRM":
            self.submit_password(now)
            return
        if key.isdigit() and len(self.typed) < MAX_PASSWORD_LEN:
            self.typed += key
        elif key == "DELETE":
            self.typed = self.typed[:-1]
        self.show(self.screen[0], "PW:" + "*" * len(self.typed))
        self.sound(KEY_BEEP)

    @property
    def can_see_people(self):
        """카메라로 사람 확인을 할 수 있나. 못 하면 서성임은 초음파만 본다."""
        return self.faces is not None and self.faces.sees_people

    def check_person(self, now):
        """카메라에 최근 PERSON_HOLD_SEC 안에 사람이 보였나. 사람 확인을 못 하면 초음파만 보도록 True."""
        if not self.can_see_people:
            return True
        person = self.faces.person_since(now - PERSON_HOLD_SEC)
        if person != self.person:
            log.info("Camera: person %s", "seen" if person else "gone")
            self.person = person
        return person

    def distance(self, cm, now):
        self.last_cm = cm
        person = self.check_person(now)
        if self.state != "idle":  # 인증 중이거나 문이 열려 있을 때는 서성임으로 세지 않는다
            self.loiter.hold(now)
            return
        event = self.loiter.update(cm, now, person)
        if event is None:
            return
        self.publish("home/door/loiter", {"state": event})
        if event == "start":
            self.send_visitor_photo()

    def send_visitor_photo(self):
        if self.faces is None:
            log.info("No camera, so no visitor photo")
            return
        image = self.faces.photo_base64()
        if image:
            self.publish("home/door/visitor", {"img": image})

    # ---------- 인증 단계 ----------

    def tick(self, now):
        self.check_hub(now)
        if self.approve_at > self.approve_done:  # MQTT로 허락이 새로 왔다
            self.approve_done = self.approve_at
            self.remote_approve(now)
        if self.state == "idle":
            self.show_idle(now)
        elif self.state == "face":
            if self.faces is not None:
                self.face = self.faces.result_since(self.card_time - FACE_BEFORE_SEC)
            if self.face == "match":
                self.show_face_ok(now)
            elif now >= self.deadline:
                self.show_face_fail(now)
        elif self.state == "face_result":
            if now >= self.deadline:
                self.after_face(now)
        elif self.state == "password":
            if now >= self.deadline:
                self.fail(now, "TIME OUT")
        elif self.state == "approve":
            if now >= self.deadline:
                self.fail(now, "NO APPROVAL")
        elif now >= self.deadline:  # open, message
            if self.state == "open":
                self.uno.door(False)
                self.message(now, "DOOR LOCKED", "", seconds=1)
            else:
                self.state = "idle"

    def remote_approve(self, now):
        """월패드나 폰의 출입 허락. 인증 중 허락을 기다리고 있었으면 인증 성공, 아니면 원격으로 문을 연다."""
        ok = self.approve_ok == 1
        log.info("Approval from wallpad/phone: ok=%s", self.approve_ok)
        if self.state == "approve":
            if ok:
                self.success(now)
            else:
                self.fail(now, "NOT APPROVED")
        elif ok and self.state != "open":
            self.open_door(now, "approve", "REMOTE OPEN")

    def risk_score(self, now):
        parts = []
        if time.localtime().tm_hour < 6:
            parts.append(("night", SCORE_NIGHT))
        if self.face != "match":
            parts.append((f"face {self.face}", SCORE_FACE))
        # 허브가 보내는 loiter_until(서성임 시각 + 10분)도 보되, 출입 성공 전에 생긴 것은 뺀다
        hub_loiter = (self.loiter_until > time.time()
                      and self.loiter_until - LOITER_MEMORY_SEC > self.loiter_cleared)
        if self.loiter.recent(now, LOITER_MEMORY_SEC) or hub_loiter:
            parts.append(("loiter", SCORE_LOITER))
        if self.mode == "away":
            parts.append(("away", SCORE_AWAY))
        if self.pw_errors:
            parts.append((f"{self.pw_errors} wrong pw", self.pw_errors * SCORE_PW_ERROR))
        score = sum(points for _, points in parts)
        log.info("Risk score %d (%s)", score, ", ".join(f"{name} +{points}" for name, points in parts) or "nothing")
        return score

    def show_face_ok(self, now):
        """등록된 얼굴을 보면 누구인지 LCD에 잠깐 보여 주고 다음 단계로 간다."""
        name = (self.faces.last_name or "").upper()[:8]  # " FACE OK"까지 16칸에 맞춘다
        log.info("Face match: %s", name)
        self.state, self.deadline = "face_result", now + FACE_RESULT_SEC
        self.show(f"{name} FACE OK", "")

    def show_face_fail(self, now):
        """기다리는 동안 등록된 얼굴을 못 보면 부저 3번과 실패를 알리고 다음 단계(점수 +2)로 간다."""
        reason = "UNKNOWN FACE" if self.face == "mismatch" else "NO FACE SEEN"
        log.info("Face check failed: %s", self.face)
        self.state, self.deadline = "face_result", now + FACE_RESULT_SEC
        self.show("FACE CHECK FAIL", reason)
        self.sound(FACE_FAIL_BEEP)

    def after_face(self, now):
        self.score = self.risk_score(now)
        # 네트워크가 끊겨 혼자 판단할 때는 점수와 상관없이 비밀번호를 묻는다 (제안서 7.5)
        if self.score >= NEED_PASSWORD or not self.node.connected:
            self.method = "card+pw"
            self.ask_password(now, self.with_risk("PASSWORD"))
        else:
            self.check_approval(now)

    def ask_password(self, now, top):
        self.state, self.deadline, self.typed = "password", now + PASSWORD_TIMEOUT_SEC, ""
        self.show(top, "PW:")

    def submit_password(self, now):
        if check_password(self.typed, self.data):
            self.sound(OK_BEEP)
            self.check_approval(now)
            return
        self.pw_errors += 1
        self.publish("home/door/pwfail", {"count": self.pw_errors})
        self.score = self.risk_score(now)  # 틀릴 때마다 +1
        if self.pw_errors >= MAX_PW_ERRORS:
            self.locked_until = now + LOCKOUT_SEC
            self.fail(now, "WRONG 3 TIMES", ALARM)
        else:
            self.sound(ERROR_BEEP)
            self.ask_password(now, self.with_risk(f"WRONG {self.pw_errors}/{MAX_PW_ERRORS}"))

    def check_approval(self, now):
        """마지막 단계. 점수가 높거나 경보 중이면 월패드(또는 폰) 허락을 기다린다."""
        self.score = self.risk_score(now)  # 비밀번호 오류가 더해졌을 수 있다
        need = self.score >= NEED_APPROVE or self.suspicion >= ALARM_LEVEL
        if need and self.node.connected:
            self.method += "+approve"
            self.state, self.deadline = "approve", now + APPROVE_TIMEOUT_SEC
            self.show(self.with_risk("APPROVAL"), "CHECK WALLPAD")
        else:
            self.success(now)

    def success(self, now):
        self.publish("home/door/auth", {"result": "ok", "method": self.method, "face": self.face,
                                        "score": self.score})
        self.pw_errors = 0
        self.loiter.forget()  # 앞서 있던 서성임은 본인이었다고 보고 다음 출입 점수에서 뺀다
        self.loiter_cleared = time.time()
        self.open_door(now, "auth", f"WELCOME {self.name.upper()}", self.with_risk("DOOR OPEN"))

    def fail(self, now, reason, notes=ERROR_BEEP):
        log.info("Not opened: %s", reason)
        self.publish("home/door/auth", {"result": "fail", "method": self.method, "face": self.face,
                                        "score": self.score})
        self.message(now, reason, "", notes)

    def open_door(self, now, by, greeting, top="DOOR OPEN"):
        """문 열기. by: "auth"(인증) / "approve"(원격 허락) / "exit"(나가기 버튼). OPEN_SEC 뒤 tick이 잠근다."""
        self.state, self.deadline = "open", now + OPEN_SEC
        self.uno.door(True)
        self.show(top, greeting)
        self.sound(OPEN_MELODY)
        if by != "exit":  # 나가기 버튼은 home/door/exit 로 이미 알렸다
            self.publish("home/door/open", {"state": "open", "by": by})
            self.count_people(+1)


def main():
    parser = argparse.ArgumentParser(description="Front door: card, remote password, face -> MQTT")
    parser.add_argument("--port", help="Uno serial port (e.g. COM5). Found automatically if omitted")
    parser.add_argument("--fake", action="store_true", help="no Uno: type inputs on the keyboard")
    parser.add_argument("--no-camera", action="store_true", help="no camera: the face counts as not seen")
    parser.add_argument("--camera", type=int, default=0, help="camera number (default 0)")
    parser.add_argument("--broker", help="use only this broker, e.g. localhost or localhost:1884")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    data = load_data()
    if not data["cards"]:
        log.warning("No cards yet. Run: python door_setup.py card NAME")
    if not data["password"]:
        log.warning("No password yet. Run: python door_setup.py password")

    config = None
    if args.broker:
        host, _, port = args.broker.partition(":")
        config = {**load_config(), "brokers": [{"host": host, "port": int(port or 1883)}]}

    faces = None
    if not args.no_camera:
        from face_watch import FaceWatch
        faces = FaceWatch(args.camera)
    if args.fake:
        from fake_uno import FakeUno
        uno = FakeUno()
    else:
        from uno_link import Uno
        uno = Uno(args.port)

    # 노드는 카메라·우노 준비가 끝난 뒤 만든다. 허브를 기다리는 3초(failover_sec)가 노드를 만들 때부터
    # 세어지므로, 먼저 만들면 준비 시간에 3초를 다 써서 부팅 직후 허브가 조금만 늦어도 예비로 넘어간다.
    node = Node("door", config)
    door = Door(uno, node, faces, data, LoiterWatch())
    node.start()
    log.info("Door ready. Uno: %s, camera: %s, person check: %s, broker: %s. Quit: Ctrl+C",
             uno.port, "off" if faces is None else "on", "on" if door.can_see_people else "off (ultrasonic only)",
             node.broker["host"])
    try:
        while True:
            line = uno.read_line()  # 최대 0.05초 기다린다
            if line:
                door.handle(line, monotonic())
            door.tick(monotonic())
    except KeyboardInterrupt:
        pass
    finally:
        uno.door(False)  # 열린 채로 끝나지 않게
        door.show("DOOR PROGRAM", "STOPPED")
        uno.close()
        if faces is not None:
            faces.close()
        node.stop()


if __name__ == "__main__":
    main()
