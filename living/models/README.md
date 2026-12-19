# 모델 파일 (git에 올리지 않음)

- `yolo11n.onnx`: 노트북에서 `pip install ultralytics` 후 `yolo export model=yolo11n.pt format=onnx imgsz=320`
- `efficientdet_lite0_rpi.tflite`: https://storage.googleapis.com/download.tensorflow.org/models/tflite/task_library/object_detection/rpi/lite-model_efficientdet_lite0_detection_metadata_1.tflite
- `efficientdet_lite0_rpi.onnx`: 위 tflite를 노트북에서 `python living/models/effdet_to_onnx.py`로 변환(파이에서는 이것을 씀)

파이에 필요한 것: `pip install opencv-python-headless onnxruntime`
