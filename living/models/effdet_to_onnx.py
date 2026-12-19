"""EfficientDet-Lite0 tflite → ONNX 변환(파이 400은 TFLite 실행기가 안 돌아서 onnxruntime 으로 돌린다).
노트북에서 한 번만:

    pip install tensorflow-cpu tf2onnx onnx
    python living/models/effdet_to_onnx.py

tf2onnx 가 BiFPN 의 크기 맞춤(Resize)을 잘못 변환해(3x3 → 4x4, 원래 5x5) 그대로는 실행이 안 된다.
Resize 결과를 더해지는 상대 텐서 크기로 고정해서 고친다.
"""
import subprocess
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import numpy_helper, shape_inference

HERE = Path(__file__).resolve().parent
SRC = HERE / "efficientdet_lite0_rpi.tflite"
DST = HERE / "efficientdet_lite0_rpi.onnx"


def fix_resize(model):
    fixed = 0
    for _ in range(10):                       # 하나 고치면 뒤쪽 모양이 바뀌어 반복
        inferred = shape_inference.infer_shapes(model)
        shapes = {v.name: [d.dim_value for d in v.type.tensor_type.shape.dim]
                  for v in list(inferred.graph.value_info) + list(inferred.graph.input)}
        prod = {o: n for n in model.graph.node for o in n.output}
        changed = False
        for n in model.graph.node:
            if n.op_type != "Add" or len(n.input) != 2:
                continue
            for r, other in ((n.input[0], n.input[1]), (n.input[1], n.input[0])):
                p = prod.get(r)
                while p is not None and p.op_type in ("QuantizeLinear", "DequantizeLinear"):
                    p = prod.get(p.input[0])
                if p is None or p.op_type != "Resize":
                    continue
                want, have = shapes.get(other), shapes.get(r)
                if not want or not have or want == have or 0 in want:
                    continue
                name = p.name + "_sizes"
                model.graph.initializer.append(numpy_helper.from_array(np.array(want, dtype=np.int64), name))
                ins = list(p.input) + [""] * (4 - len(p.input))
                ins[2], ins[3] = "", name
                del p.input[:]
                p.input.extend(ins)
                fixed += 1
                changed = True
        if not changed:
            break
    used = {i for n in model.graph.node for i in n.input}
    keep = [t for t in model.graph.initializer if t.name in used]
    del model.graph.initializer[:]
    model.graph.initializer.extend(keep)
    return fixed


def main():
    tmp = DST.with_suffix(".raw.onnx")
    subprocess.run([sys.executable, "-m", "tf2onnx.convert", "--tflite", str(SRC),
                    "--output", str(tmp), "--opset", "13"], check=True)
    model = onnx.load(tmp)
    print("Resize 고친 개수:", fix_resize(model))
    onnx.save(model, DST)
    tmp.unlink()
    print("저장:", DST)


if __name__ == "__main__":
    main()
