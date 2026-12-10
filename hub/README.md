# hub: 홈 허브 (Pi 400, 호스트명 hub)

허브 Pi에는 브로커(주)와 허브 판단 프로그램이 같이 돈다. 규약은 `docs/mqtt.md`.

| 파일 | 내용 |
|---|---|
| `hub.py` | 허브 판단 프로그램 (공통 모듈 `Node("hub")` 사용) |
| `config.json` | 허브 설정 (아두이노 포트, 판단 시간) |
| `hub_secret.example.json` | ntfy 토픽 양식 → `hub_secret.json`으로 복사 (git 금지) |
| `homekeeper-hub.service` | 켜지면 자동 실행 |
| `arduino_c/` | 아두이노 C 펌웨어 (PlatformIO) |
| `check.sh` | 허브 Pi 점검 |
| `mock.sh` | 임시 메시지로 판단 테스트 |
| `setup_time.sh` | 노드 시간 동기화 (chrony) |

## 하는 일

| 받는 토픽 | 동작 |
|---|---|
| `home/door/auth` (ok) | 인증 횟수 +1, 판단 창 22초 |
| `home/door/open` (by auth, approve) | `home/cmd/living/camera` `{"on":1,"sec":10}` 로 거실 카메라 켜기 |
| `home/living/count` | 진입 인원 > 인증 횟수 → 경보 3 (`tailgate`). 아니면 집 안 인원 + |
| 판단 창 안에 거실 결과 없음 | 인증 수만 반영, 의심 단계 1 |
| `home/door/loiter` | start → 1, over30 → 2, end → 0 |
| `home/door/open` (외출 중, 인증 없이) | 30초 안에 인증 없으면 의심 단계 2 |
| `home/living/intruder` (외출 중) | 거실 카메라가 사람을 봄 → 경보 3 (`intruder`). 외출 준비 30초가 끝난 뒤에만 |
| `home/living/motion` (외출 중) | PIR 움직임. 인증 기록 없으면 경보 3 (`intruder`) |
| `home/cmd/mode` | away 면 30초 외출 준비 후 외출 |
| `home/cmd/dismiss` | 의심 단계 0 |
| `home/cmd/approve` | 기록만 (문은 현관이 직접 엶) |
| `home/status/door`, `living` | 끊기면 의심 단계 1, 폰 알림 |

보내는 것: `home/state/mode`, `occupancy`, `suspicion`, `risk`, `judge` (retain), `home/alert`, `home/cmd/living/camera`, `home/cmd/broker`.

- 외출 준비 30초 동안은 `home/state/mode` 가 `{"mode":"away","until":<끝나는 시각>}` (until 이 지나면 외출 시작)
- `home/state/suspicion` 에 원인 `reason` 이 같이 감 (예: `"tailgate"`, `"loiter"`)
- 외출 중 침입 경보는 이미 경보(3) 중이면 다시 울리지 않는다 (거실이 10초마다 다시 보내도 알림은 한 번). 해제한 뒤에도 사람이 계속 보이면 다시 울린다
- 외출 중 침입 경보 때는 거실에 촬영 명령(`home/cmd/living/camera`)을 보내지 않는다 (외출 중에는 카메라가 이미 켜져 있음)
- 허브를 껐다 켜면 브로커에 남은 retain 상태로 복구
- 브로커 복귀: 허브가 주 브로커에서 10초 이상 안정되면 예비 브로커(door)를 확인해서, 거기 남은 노드가 있으면 `home/cmd/broker {"use":0}` 로 불러온다. 한 번 부른 뒤 30초는 다시 부르지 않는다 (`config.json` 의 `failback_*`)
- 상태 이어받기: 복귀 명령을 보내기 전에 예비 브로커의 `home/state/*` 를 읽는다. `judge` 가 `door` 면 현관이 판단하던 값이 더 새것이므로 모드, 집 안 인원, 의심 단계를 이어받아 주 브로커에 다시 내고, 예비에도 `judge` 를 `hub` 로 남긴다 (다음에 옛 값을 또 가져오지 않게). 예비에 남은 노드가 없어도 한다
- 허브가 브로커를 옮기거나 다시 붙으면 그 브로커에 지금 상태를 다시 발행한다

## 설치 (허브 Pi, 레포 맨 위에서)

```bash
cp common/secrets.example.json common/secrets.json   # 팀 비밀번호 채우기
sh broker/setup.sh                                    # 브로커 (1883 + 9001, 계정, ACL)
cp hub/hub_secret.example.json hub/hub_secret.json    # ntfy 토픽 채우기
python3 -m venv ~/hk-venv && ~/hk-venv/bin/pip install paho-mqtt pyserial
sudo usermod -aG dialout $USER                        # 다시 로그인
sudo cp hub/homekeeper-hub.service /etc/systemd/system/
sudo systemctl enable --now homekeeper-hub
bash hub/setup_time.sh hub
bash hub/check.sh
```

다른 Pi(door, living, wallpad)의 시간 맞추기: `bash hub/setup_time.sh node`

## 테스트

```bash
bash hub/mock.sh watch      # 터미널 하나
bash hub/mock.sh tailgate   # 경보 3 → 아두이노 C S3, 폰 알림
bash hub/mock.sh dismiss
```

혼자 테스트할 때는 `BROKER=localhost`.

## 아두이노 C

| 부품 | 우노 |
|---|---|
| 초록 LED (정상) | D5 → 220Ω |
| 빨간 LED (경보) | D6 → 220Ω |
| 부저 | D7 |

Pi → 아두이노: `S0` 정상 / `S1` 주의 / `S2` 경고 (빨강 깜빡, 짧게 삑) / `S3` 경보 (빨강 빠르게, 부저) / `T` 테스트
