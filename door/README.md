# ① 현관 (door)

Pi 400 + 우노. 우노는 부품만 다루고, 판단은 Pi의 `door_node.py`가 한다. 둘은 USB 시리얼로 연결한다.
문 열림은 서보 SG90(우노 D5)이 걸쇠를 돌리고, LCD 글자(`DOOR OPEN`)와 부저로도 알린다.

## 파일

| 파일 | 하는 일 |
|---|---|
| `door_uno/door_uno.ino` | 우노: LCD, 부저, 나가기 버튼, IR 리모컨, 초음파, 카드 리더 RC522, 서보 SG90 |
| `door_node.py` | 현관 메인 프로그램 (카드, 비밀번호, 얼굴, 허락, 서성임 → MQTT) |
| `door_setup.py` | 카드와 리모컨 비밀번호 등록 → `door_data.json` (git 제외) |
| `face_watch.py` | 카메라로 얼굴 확인, 사람 확인, 방문자 사진 만들기 |
| `person_check.py` | 카메라 화면에 사람이 있는지 (EfficientDet-Lite0) |
| `convert_person_model.py` | 사람 모델을 Pi용 onnx로 바꾸기 (노트북에서 한 번) |
| `loiter.py` | 초음파 거리 + 카메라 사람 확인으로 서성임 판단 |
| `uno_link.py`, `fake_uno.py` | 우노 연결 / 우노 없이 키보드로 시험 |
| `enroll.py`, `recognize.py`, `face_common.py` | 얼굴 등록, 확인 (`face_db/`, `models/`는 git 제외) |
| `test_uno.py` | 우노 부품 확인 |

## 처음 한 번

1. 우노: Arduino IDE 라이브러리 관리자에서 `MFRC522`를 설치하고 `door_uno.ino`를 업로드한다.
   LCD 첫 줄에 `RC522 OK 92`처럼 나오면 카드 리더가 연결된 것이다. `RC522 NOT FOUND`면 배선을 확인한다.
   Pi에 꽂기 전(우노만 켰을 때) 버튼을 누르면 서보가 열림·잠김으로 번갈아 돈다. 걸쇠 위치가 안 맞으면
   `door_uno.ino` 맨 위 `LOCK_ANGLE`, `OPEN_ANGLE`을 고쳐 다시 올린다.
2. Pi: 저장소를 받고 필요한 것을 설치한다. `common/`도 같이 있어야 한다.
   ```bash
   git clone https://github.com/thepackour/homekeeper.git
   sudo apt install -y python3-serial python3-opencv
   pip3 install --break-system-packages "paho-mqtt>=2" onnxruntime
   ```
3. `common/secrets.example.json`을 `common/secrets.json`으로 복사하고 door 비밀번호를 넣는다.
4. `door/models/`에 모델을 넣는다.
   - 얼굴: YuNet, SFace (OpenCV Zoo)
   - 사람: `efficientdet_lite0.onnx`. 노트북에서 `convert_person_model.py`로 만든다(파일 맨 위 설명 참고).
     없으면 서성임은 초음파만으로 판단한다.
5. 등록 (현관 프로그램이 꺼져 있을 때. 우노 포트를 같이 쓸 수 없음)
   ```bash
   cd homekeeper/door
   python3 enroll.py sihoon             # 얼굴
   python3 door_setup.py card sihoon    # 카드를 리더에 댄다. 이름은 얼굴과 같게
   python3 door_setup.py password       # 리모컨으로 누를 숫자 4~8자리
   python3 door_setup.py list
   ```

## 실행

```bash
python3 door_node.py
```

우노 없이 노트북에서 시험할 때 (`card A1B2C3D4`, `1234`, `ok`, `btn`, `dist 30` 등을 입력):

```bash
python door_node.py --fake --no-camera --broker localhost
```

## 문이 열리는 순서

1. 카드를 댄다. 등록 안 된 카드는 `UNKNOWN CARD`.
2. 카메라가 얼굴을 최대 3초 본다 (카드 대기 직전 3초에 본 얼굴도 인정).
   등록된 얼굴이면 LCD에 `YUNGYO FACE OK`처럼 누구인지 2초 보여 준다.
   못 보면 부저 3번과 `FACE CHECK FAIL`(둘째 줄 `UNKNOWN FACE` / `NO FACE SEEN`)을 2초 보여 주고 다음 단계로 간다(+2점).
3. 위험 점수를 매긴다 (제안서 7.3).

   | 요소 | 점수 |
   |---|---|
   | 새벽 0~6시 (Pi 시계 기준) | +2 |
   | 얼굴 불일치, 미인식 | +2 |
   | 10분 안에 문 앞 서성임 | +2 |
   | 외출 모드 (`home/state/mode`) | +1 |
   | 비밀번호 오류 1번마다 | +1 |

4. 0~1점은 카드만, 2~3점은 리모컨 비밀번호(숫자 → CONFIRM, DELETE는 한 글자 지움),
   4점 이상이나 경보 중(의심 단계 3)에는 비밀번호 뒤 월패드·폰 허락까지 받는다.
   네트워크가 끊겼으면 점수와 상관없이 비밀번호를 묻는다.
   LCD 첫 줄에 점수가 같이 나온다: `PASSWORD RISK 2`, `WRONG 1/3 RISK 3`, `APPROVAL RISK 4`.
5. 문 열림: 서보가 열림 각도로 돌고 LCD `DOOR OPEN RISK 0` 10초 → 서보가 잠김 각도로 돌아오고 `DOOR LOCKED`.

- 출입에 성공하면 그 전의 서성임은 본인이었다고 보고 다음 출입 점수에서 뺀다.

- 비밀번호를 3번 틀리면 경보음이 나고 30초 동안 카드를 받지 않는다.
- 나가기 버튼은 언제나 문을 연다.
- 월패드·폰의 출입 허락(`home/cmd/approve {"ok":1}`)은 현관이 직접 듣고 문을 연다. 허브는 기록만 한다.

## 서성임

초음파 50cm 안 **그리고** 카메라에 사람이 보일 때만 "문 앞에 있음"으로 센다.
초음파만 보면 문 앞에 둔 택배 상자도 서성임이 되고, 카메라만 보면 복도 멀리 있는 사람도 세기 때문이다.

- 카메라는 얼굴 인식 웹캠을 같이 쓴다. 사람 확인은 1초에 한 번, 최근 2초 안에 봤으면 "사람 있음".
  바짝 붙어서 몸이 잘리면 사람 모델이 놓칠 수 있어서, 얼굴이 보여도 사람으로 친다.
- 5초 있으면 서성임 시작(방문자 사진 전송), 30초 넘으면 `over30`, 3초 안 보이면 끝.
- 카메라나 사람 모델이 없으면 예전처럼 초음파만 본다.
- 대기 화면은 1초마다 다시 쓴다.

  | 상황 | 첫 줄 | 둘째 줄 |
  |---|---|---|
  | 아무도 없음 | `HOMEKEEPER` | `TAP CARD    80cm` |
  | 사람이 보임 (50cm 밖) | `PERSON` | `TAP CARD    90cm` |
  | 50cm 안, 5초 세는 중 | `PERSON 3s` | `TAP CARD    40cm` |
  | 서성임 (5초 넘음) | `STAYING 12s` | `TAP CARD    35cm` |
  | 30초 넘음 | `STAYING 34s !!` | `TAP CARD    30cm` |

  허브 연결이 끊기면 첫 줄 끝에 `OFF`, 카메라가 없으면 `PERSON 3s` 대신 `NEAR 3s`.
- 사람 확인이 켜졌는지, 한 장에 몇 ms 걸리는지는 현관 프로그램 기록의 `person check: on`, `Person check: 122 ms per frame` 줄로 본다
  (Pi 400에서 약 120ms, 1초에 한 번이라 CPU 여유가 충분하다). 사람이 보이고 사라질 때 `Camera: person seen / gone`이 남는다.
- 사람 확인이 안 되면(모델 없음, onnxruntime 고장 등) `Person check off`를 남기고 초음파만으로 계속 돈다.

## MQTT

보내는 것 (`docs/mqtt.md`)

| 토픽 | 언제 | 예시 |
|---|---|---|
| `home/door/auth` | 인증이 끝날 때 | `{"result":"ok","method":"card+pw","face":"match","score":2}` / 실패는 `"result":"fail"` |
| `home/door/open` | 인증이나 원격 허락으로 문이 열릴 때 | `{"state":"open","by":"auth"}`, `{"state":"open","by":"approve"}` |
| `home/door/exit` | 나가기 버튼 | `{}` |
| `home/door/pwfail` | 비밀번호가 틀릴 때마다 | `{"count":2}` |
| `home/door/loiter` | 서성임 | `{"state":"start"}` → `{"state":"over30"}` → `{"state":"end"}` |
| `home/door/visitor` | 서성임이 시작될 때 | `{"img":"base64"}` (320x240 JPEG, 약 15KB) |

`method`는 `card`, `card+pw`, `card+pw+approve`, `card+approve` 중 하나, `face`는 `match`, `mismatch`, `none` 중 하나.

받는 것: `home/state/mode`, `home/state/suspicion`, `home/state/occupancy`, `home/state/risk`(`loiter_until`), `home/status/hub`, `home/cmd/approve`

### 허브 판단 이어받기 (규약: hub 3초 끊기면 door가 이어받음)

- `home/status/hub`의 살아 있음 신호가 3초 동안 없으면 이어받는다. 지금 붙어 있는 브로커에 retain으로
  `home/state/judge {"node":"door"}`, 기억해 둔 `occupancy`, `mode`, `suspicion`을 다시 남긴다
  (예비 브로커에 남아 있던 옛 값을 덮는다). 기록에 `door judges now`가 남는다.
- 이어받는 동안 인원: 인증이나 원격 허락으로 문이 열리면 +1, 나가기 버튼이면 -1 하고 `occupancy`를 다시 보낸다.
- 허브가 새로 보낸 `alive:1`이 오면 멈춘다(`Hub is back`). `judge`를 hub로 되돌리는 건 허브가 한다.
- 예비 브로커로 옮긴 직후 3초 동안 들어오는 상태값은 그 브로커에 남아 있던 옛 값이라 기억하지 않는다.
- 이어받는 동안 하지 않는 것: 꼬리물기·침입 판단, 경보, 폰 알림, 월패드의 모드 변경·경보 해제 처리.

## 바꿀 수 있는 값

| 값 | 지금 | 파일 |
|---|---|---|
| 서성임 거리 / 시작까지 머무는 시간 | 50cm 안 / 5초 | `loiter.py` 맨 위 |
| 떠난 것으로 보는 시간 | 3초 | `loiter.py` |
| 사람으로 보는 점수 | 0.4 | `person_check.py` 맨 위 |
| 사람을 봤다고 치는 시간 | 최근 2초 | `door_node.py` 맨 위 `PERSON_HOLD_SEC` |
| 문 열림 시간, 허락 대기, 잠금 시간 | 10초, 60초, 30초 | `door_node.py` 맨 위 |
| 서보 잠김 / 열림 각도 | 0도 / 90도 | `door_uno/door_uno.ino` 맨 위 |
