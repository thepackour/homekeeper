"""카메라 화면에 사람이 있는지만 본다 (몇 명인지, 어디 있는지는 안 본다).

모델은 구글이 공개한 EfficientDet-Lite0 (MediaPipe, 사물 90가지, 0번이 person).
Pi 400에서는 tflite가 안 돌아서 노트북에서 convert_person_model.py로 onnx로 바꿔 models/에 넣고 onnxruntime으로 돌린다.
이 모델은 후보 상자 19,206개마다 90가지 점수를 내놓는다. 상자를 정리할 필요 없이 사람 점수 중 가장 높은 값만 본다.
모델이나 onnxruntime이 없으면 None을 돌려주고, 현관은 초음파만으로 서성임을 판단한다.
"""
import logging
from pathlib import Path

import cv2
import numpy as np

MODEL_FILE = Path(__file__).resolve().parent / "models" / "efficientdet_lite0.onnx"
PERSON_CLASS = 0        # 라벨 0번 = person
SCORE_THRESHOLD = 0.4   # 사람 점수가 이 이상이면 사람. 시험 사진: 사람 약 0.8, 사람 없음 0.06 이하
THREADS = 2             # Pi 400 코어 4개 중 2개만 쓴다 (얼굴 확인과 메인 프로그램 몫을 남김)

log = logging.getLogger("door")


class PersonCheck:
    def __init__(self, model_file=MODEL_FILE, threshold=SCORE_THRESHOLD):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        options.log_severity_level = 3  # 경고는 숨긴다
        # 경로 대신 파일 내용을 넘긴다 (Windows 한글 경로 문제 피하기)
        self.session = ort.InferenceSession(Path(model_file).read_bytes(), options,
                                            providers=["CPUExecutionProvider"])
        model_input = self.session.get_inputs()[0]
        self.input_name = model_input.name
        self.size = (int(model_input.shape[2]), int(model_input.shape[1]))  # (너비, 높이) = (320, 320)
        self.float_input = "float" in model_input.type  # int8 모델은 0~255 그대로, float32 모델은 -1~1로 바꿔 넣는다
        # 출력 2개: 상자 위치 (1, 19206, 4), 종류별 점수 (1, 19206, 90). 점수만 쓴다
        self.scores_name = next(o.name for o in self.session.get_outputs() if o.shape[-1] == 90)
        self.threshold = threshold
        self.last_score = 0.0   # 마지막 화면의 사람 점수 (확인용)

    def seen(self, frame):
        """BGR 화면 한 장에 사람이 있으면 True."""
        image = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), self.size)[None]
        if self.float_input:
            image = (image.astype(np.float32) - 127.5) / 127.5
        scores = self.session.run([self.scores_name], {self.input_name: image})[0]
        self.last_score = float(scores[0, :, PERSON_CLASS].max())
        return self.last_score >= self.threshold


def load_person_check():
    """사람 확인기를 만든다. 모델 파일이나 onnxruntime이 없거나 고장이면 None (초음파만 쓴다).
    사람 확인 때문에 현관 프로그램 전체가 멈추면 안 되므로 어떤 오류든 기록만 하고 넘어간다."""
    if not MODEL_FILE.exists():
        log.warning("No person model (models/%s). Loitering uses the ultrasonic sensor only", MODEL_FILE.name)
        return None
    try:
        return PersonCheck()
    except Exception as error:  # onnxruntime 없음, 설치가 깨짐, 모델 파일이 깨짐 등
        log.warning("Person check off (%s: %s). Loitering uses the ultrasonic sensor only",
                    type(error).__name__, error)
        return None
