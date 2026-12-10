"""사람 모델(구글 EfficientDet-Lite0)을 Pi 400용 onnx로 바꾼다. 노트북에서 한 번만 하면 된다.

Pi 400에서는 tflite가 안 돌아서(LiteRT가 Pi 400 CPU에 없는 명령을 씀) onnx로 바꿔 onnxruntime으로 돌린다.

준비 (노트북, Python 3.9~3.12). Windows는 경로 길이와 한글 경로 문제가 있어서 한글 없는 짧은 곳(예: C:\\hk)을 쓴다.
    python -m venv C:\\hk\\venv
    C:\\hk\\venv\\Scripts\\pip install tensorflow tf2onnx onnxruntime
모델 받기 (int8, 약 4.6MB) → C:\\hk 에 저장:
    https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/int8/latest/efficientdet_lite0.tflite
실행 (door 폴더에서):
    C:\\hk\\venv\\Scripts\\python convert_person_model.py C:\\hk\\efficientdet_lite0.tflite
→ models/efficientdet_lite0.onnx 가 생긴다. Pi의 door/models/ 에 복사한다.

tf2onnx가 3x3 → 5x5 크기 조절을 "1.6667배"로 바꾸는데, 3 x 1.6666666 이 4로 내림되어 모델이 안 열린다.
그래서 바꾼 뒤 크기 조절(Resize)마다 배율 대신 목표 크기를 적어 넣는다.
"""
import sys
from pathlib import Path

import numpy as np

OUTPUT = Path(__file__).resolve().parent / "models" / "efficientdet_lite0.onnx"


def fix_resize(model):
    """Resize 노드의 배율(scales)을 목표 크기(sizes)로 바꾼다. 바꾼 개수를 돌려준다."""
    from onnx import numpy_helper, shape_inference

    initializers = {item.name: item for item in model.graph.initializer}
    fixed = 0
    while True:  # 앞쪽을 고쳐야 뒤쪽 모양을 알 수 있어서 바꿀 게 없을 때까지 되풀이
        inferred = shape_inference.infer_shapes(model)
        shapes = {info.name: [dim.dim_value for dim in info.type.tensor_type.shape.dim]
                  for info in list(inferred.graph.value_info) + list(inferred.graph.input)}
        changed = False
        for node in model.graph.node:
            if node.op_type != "Resize" or len(node.input) < 3 or not node.input[2]:
                continue
            shape = shapes.get(node.input[0])
            if not shape or 0 in shape:
                continue
            scales = numpy_helper.to_array(initializers[node.input[2]])
            sizes = np.array([round(dim * scale) for dim, scale in zip(shape, scales)], dtype=np.int64)
            name = node.name + "_sizes"
            model.graph.initializer.append(numpy_helper.from_array(sizes, name))
            inputs = [node.input[0], node.input[1], "", name]
            del node.input[:]
            node.input.extend(inputs)
            fixed += 1
            changed = True
        if not changed:
            break
    # 이제 안 쓰는 배율 값은 지운다 (onnxruntime이 열 때마다 경고하지 않게)
    used = {name for node in model.graph.node for name in node.input}
    unused = [item for item in model.graph.initializer if item.name not in used]
    for item in unused:
        model.graph.initializer.remove(item)
    return fixed


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Usage: python convert_person_model.py efficientdet_lite0.tflite [output.onnx]")
    source = Path(sys.argv[1]).resolve()
    output = Path(sys.argv[2]).resolve() if len(sys.argv) == 3 else OUTPUT
    if not str(source).isascii():
        raise SystemExit("TensorFlow cannot open paths with Korean letters. Put the .tflite in a folder like C:\\hk")

    import onnxruntime as ort
    import tf2onnx

    model, _ = tf2onnx.convert.from_tflite(str(source), opset=13)
    fixed = fix_resize(model)
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(model.SerializeToString())

    session = ort.InferenceSession(output.read_bytes(), providers=["CPUExecutionProvider"])
    print(f"Saved {output} ({output.stat().st_size // 1024} KB, fixed {fixed} Resize nodes)")
    for item in session.get_inputs():
        print(f"  input  {item.name} {item.shape} {item.type}")
    for item in session.get_outputs():
        print(f"  output {item.name} {item.shape} {item.type}")


if __name__ == "__main__":
    main()
