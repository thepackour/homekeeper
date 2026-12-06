// 거실 노드 아두이노 B (Uno). Pi 와 USB 시리얼 9600bps, 줄 단위 텍스트.
//
// 핀: 조도 센서(CdS) A0, PIR D2, 촬영 표시등 D8(220옴), 능동 부저 D9, 보조 조명 D10
// CdS 배선: 5V - CdS - A0 - 10k옴 - GND  (밝을수록 값이 커짐, 0~1023)
//
// 아두이노 → Pi:  "PIR 1" / "PIR 0" (바뀔 때),  "LUX 512" (1초마다)
// Pi → 아두이노:  "LED 1/0", "LAMP 1/0", "BEEP n" (n번 짧게)

const int PIN_LIGHT = A0;
const int PIN_PIR = 2;
const int PIN_LED = 8;
const int PIN_BUZZER = 9;
const int PIN_LAMP = 10;

const unsigned long LUX_MS = 1000;
const unsigned long BEEP_ON_MS = 80;
const unsigned long BEEP_OFF_MS = 120;

int pirState = -1;
unsigned long lastLux = 0;

int beepsLeft = 0;          // 남은 '삑' 횟수
bool buzzerOn = false;
unsigned long buzzerAt = 0;

String line;

void setup() {
  Serial.begin(9600);
  pinMode(PIN_PIR, INPUT);
  pinMode(PIN_LED, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_LAMP, OUTPUT);
  line.reserve(16);
}

void loop() {
  unsigned long now = millis();

  // PIR: 바뀔 때만 보냄
  int pir = digitalRead(PIN_PIR);
  if (pir != pirState) {
    pirState = pir;
    Serial.print("PIR ");
    Serial.println(pir);
  }

  // 조도: 1초마다(8번 평균)
  if (now - lastLux >= LUX_MS) {
    lastLux = now;
    long sum = 0;
    for (int i = 0; i < 8; i++) sum += analogRead(PIN_LIGHT);
    Serial.print("LUX ");
    Serial.println(sum / 8);
  }

  // 부저: delay 없이 켜고 끄기(그동안에도 PIR·명령 처리)
  if (buzzerOn && now - buzzerAt >= BEEP_ON_MS) {
    digitalWrite(PIN_BUZZER, LOW);
    buzzerOn = false;
    buzzerAt = now;
  } else if (!buzzerOn && beepsLeft > 0 && now - buzzerAt >= BEEP_OFF_MS) {
    digitalWrite(PIN_BUZZER, HIGH);
    buzzerOn = true;
    buzzerAt = now;
    beepsLeft--;
  }

  // Pi 명령
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      handle(line);
      line = "";
    } else if (c != '\r' && line.length() < 15) {
      line += c;
    }
  }
}

void handle(String cmd) {
  cmd.trim();
  int sp = cmd.indexOf(' ');
  if (sp < 0) return;
  String key = cmd.substring(0, sp);
  int value = cmd.substring(sp + 1).toInt();

  if (key == "LED") digitalWrite(PIN_LED, value ? HIGH : LOW);
  else if (key == "LAMP") digitalWrite(PIN_LAMP, value ? HIGH : LOW);
  else if (key == "BEEP") beepsLeft = constrain(value, 0, 10);
}
