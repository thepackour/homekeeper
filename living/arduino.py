"""아두이노 B와 USB 시리얼로 주고받는다(줄 단위 짧은 텍스트, 9600bps).

아두이노 → Pi:  PIR 1 / PIR 0,  LUX 230
Pi → 아두이노:  LED 1 / LED 0,  BEEP 2,  LAMP 1 / LAMP 0

아두이노가 없거나 pyserial 이 없으면 경고만 남기고 아무것도 하지 않는다.
그래서 아두이노 없이도 본 프로그램은 그대로 돈다. 뽑았다 꽂으면 다시 연결한다.
"""
import logging
import threading
import time

log = logging.getLogger("homekeeper.living.arduino")

# 아두이노 정품(2341, 2A03)과 호환보드 USB 칩(CH340 1A86, CP210x 10C4, FTDI 0403)
ARDUINO_VIDS = {0x2341, 0x2A03, 0x1A86, 0x10C4, 0x0403}


def find_port():
    """아두이노로 보이는 시리얼 포트 이름. 없으면 None."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return None
    for p in list_ports.comports():
        if p.vid in ARDUINO_VIDS or "ttyACM" in p.device:
            return p.device
    return None


class Arduino:
    """port: "auto"(찾기) / "COM3" / "/dev/ttyACM0" / None(쓰지 않음)

    on_pir: PIR 상태가 바뀌면 불리는 함수 f(state)  (state 0 또는 1)
    lux:    마지막으로 받은 조도 값(아직 없으면 None)
    """

    def __init__(self, port="auto", baud=9600, on_pir=None):
        self.port_setting, self.baud = port, baud
        self.on_pir = on_pir
        self.lux = None
        self.pir = None
        self._ser = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        try:
            import serial  # noqa: F401
            self._ok = port is not None
        except ImportError:
            log.warning("pyserial 이 없어 아두이노 없이 실행 (pip install pyserial)")
            self._ok = False

    @property
    def connected(self):
        return self._ser is not None

    def start(self):
        if self._ok:
            threading.Thread(target=self._loop, daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        self.send("LED 0")
        self.send("LAMP 0")
        self._close()

    # ---------- 명령 ----------

    def led(self, on):
        self.send(f"LED {int(bool(on))}")

    def lamp(self, on):
        self.send(f"LAMP {int(bool(on))}")

    def beep(self, n=1):
        self.send(f"BEEP {int(n)}")

    def send(self, line):
        with self._lock:
            if self._ser is None:
                return False
            try:
                self._ser.write((line + "\n").encode())
                return True
            except Exception as e:
                log.warning("아두이노 보내기 실패: %s", e)
                self._close_locked()
                return False

    # ---------- 내부 ----------

    def _open(self):
        import serial
        port = find_port() if self.port_setting == "auto" else self.port_setting
        if not port:
            return False
        try:
            ser = serial.Serial(port, self.baud, timeout=0.5)
        except Exception as e:
            log.debug("포트 열기 실패 %s: %s", port, e)
            return False
        time.sleep(2)              # 포트를 열면 우노가 리셋된다. 부팅 끝날 때까지 대기
        ser.reset_input_buffer()
        with self._lock:
            self._ser = ser
        log.info("아두이노 연결: %s", port)
        return True

    def _loop(self):
        warned = False
        while not self._stop.is_set():
            if self._ser is None:
                if not self._open():
                    if not warned:
                        log.warning("아두이노를 찾지 못함. 없이 실행하고 5초마다 다시 찾음")
                        warned = True
                    self._stop.wait(5)
                    continue
                warned = False
            try:
                raw = self._ser.readline()
            except Exception as e:
                log.warning("아두이노 연결 끊김: %s", e)
                self._close()
                continue
            if raw:
                self._handle(raw.decode(errors="ignore").strip())

    def _handle(self, line):
        parts = line.split()
        if len(parts) != 2:
            return
        key, value = parts
        try:
            value = int(value)
        except ValueError:
            return
        if key == "LUX":
            self.lux = value
        elif key == "PIR" and value != self.pir:
            self.pir = value
            if self.on_pir:
                try:
                    self.on_pir(value)
                except Exception:
                    log.exception("PIR 처리 오류")

    def _close(self):
        with self._lock:
            self._close_locked()

    def _close_locked(self):
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None
