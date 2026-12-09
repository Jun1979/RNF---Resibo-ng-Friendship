"""Dev-only: convert MediaPipe's selfie_segmentation.tflite (Apache-2.0) into a plain ONNX file
that OpenCV's cv2.dnn can run, so the booth needs no TensorFlow / MediaPipe at run time.

    pip install tflite onnx
    python tools/convert_selfie_seg.py selfie_segmentation.tflite app/models/selfie_seg.onnx

The result is committed (about 0.3 MB). Only the ops this one model uses are handled; anything else raises.
"""
import sys
import numpy as np
import onnx
import tflite
from onnx import helper, numpy_helper, TensorProto as TP

OPS = {v: k for k, v in tflite.BuiltinOperator.__dict__.items() if isinstance(v, int)}
ACT_RELU, ACT_RELU6 = 1, 3


def convert(src: str, dst: str) -> None:
    buf = open(src, "rb").read()
    model = tflite.Model.GetRootAsModel(buf, 0)
    g = model.Subgraphs(0)
    nodes, inits = [], []
    const = {}                    # tflite tensor id -> float32 array (folded constants)
    name = lambda i: f"t{i}"
    cnt = [0]

    def uid(p):
        cnt[0] += 1
        return f"{p}{cnt[0]}"

    def shape(i):
        return [int(x) for x in g.Tensors(i).ShapeAsNumpy()]

    def raw(i):
        t = g.Tensors(i)
        data = model.Buffers(t.Buffer()).DataAsNumpy()
        if isinstance(data, int):
            return None
        dt = {tflite.TensorType.FLOAT16: np.float16, tflite.TensorType.FLOAT32: np.float32}[t.Type()]
        return np.frombuffer(data.tobytes(), dtype=dt).reshape(shape(i)).astype(np.float32)

    def add_init(arr, p="c"):
        n = uid(p)
        inits.append(numpy_helper.from_array(np.asarray(arr), n))
        return n

    def get(i):
        """ONNX name for tflite tensor i; constants become initialisers (NCHW for 4-D)."""
        if i in const:
            a = const[i]
            if a.ndim == 4:
                a = a.transpose(0, 3, 1, 2)
            elif a.ndim == 1:
                a = a.reshape(1, -1, 1, 1)
            return add_init(a.astype(np.float32))
        return name(i)

    def same_pads(n_in, k, s):
        out = -(-n_in // s)
        tot = max((out - 1) * s + k - n_in, 0)
        return tot // 2, tot - tot // 2

    def act(out, a):
        if a == ACT_RELU:
            o = uid("a"); nodes.append(helper.make_node("Relu", [out], [o])); return o
        if a == ACT_RELU6:
            o = uid("a"); nodes.append(helper.make_node("Clip", [out, add_init(np.float32(0)), add_init(np.float32(6))], [o])); return o
        return out

    nodes.append(helper.make_node("Transpose", ["input"], [name(g.Inputs(0))], perm=[0, 3, 1, 2]))
    for k in range(g.OperatorsLength()):
        o = g.Operators(k)
        code = model.OperatorCodes(o.OpcodeIndex())
        b = code.BuiltinCode()
        op = "CUSTOM:" + code.CustomCode().decode() if b == 32 else OPS[b]
        ins = [o.Inputs(i) for i in range(o.InputsLength())]
        outs = [o.Outputs(i) for i in range(o.OutputsLength())]
        opts = o.BuiltinOptions()

        def O(cls):
            x = cls(); x.Init(opts.Bytes, opts.Pos); return x

        if op == "DEQUANTIZE":
            const[outs[0]] = raw(ins[0])
        elif op in ("CONV_2D", "DEPTHWISE_CONV_2D"):
            x = O(tflite.Conv2DOptions if op == "CONV_2D" else tflite.DepthwiseConv2DOptions)
            w, bias = const[ins[1]], const[ins[2]]
            _, h, wd, _c = shape(ins[0])
            kh, kw = w.shape[1], w.shape[2]
            if x.Padding() == 0:
                pt, pb = same_pads(h, kh, x.StrideH()); pl, pr = same_pads(wd, kw, x.StrideW())
            else:
                pt = pb = pl = pr = 0
            if op == "CONV_2D":
                wn = w.transpose(0, 3, 1, 2); group = 1
            else:
                assert x.DepthMultiplier() == 1
                wn = w.transpose(3, 0, 1, 2); group = w.shape[3]
            out = uid("o")
            nodes.append(helper.make_node("Conv", [name(ins[0]), add_init(wn.astype(np.float32), "w"), add_init(bias, "b")], [out],
                                          strides=[x.StrideH(), x.StrideW()], pads=[pt, pl, pb, pr], group=group,
                                          dilations=[1, 1], kernel_shape=[kh, kw]))
            nodes.append(helper.make_node("Identity", [act(out, x.FusedActivationFunction())], [name(outs[0])]))
        elif op == "CUSTOM:Convolution2DTransposeBias":
            w, bias = const[ins[1]], const[ins[2]]
            assert w.shape[1:3] == (2, 2), w.shape            # stride 2, kernel 2, SAME -> no padding
            wn = w.transpose(3, 0, 1, 2)                       # OHWI -> IOHW for ConvTranspose
            nodes.append(helper.make_node("ConvTranspose", [name(ins[0]), add_init(wn.astype(np.float32), "w"), add_init(bias, "b")],
                                          [name(outs[0])], strides=[2, 2], kernel_shape=[2, 2]))
        elif op in ("RELU",):
            nodes.append(helper.make_node("Relu", [name(ins[0])], [name(outs[0])]))
        elif op == "LOGISTIC":
            nodes.append(helper.make_node("Sigmoid", [name(ins[0])], [name(outs[0])]))
        elif op == "HARD_SWISH":
            a = uid("h"); c1 = uid("h"); c2 = uid("h")
            nodes.append(helper.make_node("Add", [name(ins[0]), add_init(np.float32(3))], [a]))
            nodes.append(helper.make_node("Clip", [a, add_init(np.float32(0)), add_init(np.float32(6))], [c1]))
            nodes.append(helper.make_node("Mul", [c1, add_init(np.float32(1 / 6))], [c2]))
            nodes.append(helper.make_node("Mul", [name(ins[0]), c2], [name(outs[0])]))
        elif op in ("ADD", "MUL"):
            x = O(tflite.AddOptions if op == "ADD" else tflite.MulOptions)
            out = uid("o")
            nodes.append(helper.make_node("Add" if op == "ADD" else "Mul", [get(ins[0]), get(ins[1])], [out]))
            nodes.append(helper.make_node("Identity", [act(out, x.FusedActivationFunction())], [name(outs[0])]))
        elif op == "AVERAGE_POOL_2D":
            x = O(tflite.Pool2DOptions)
            _, h, wd, _c = shape(ins[0])
            if x.Padding() == 0:
                pt, pb = same_pads(h, x.FilterHeight(), x.StrideH()); pl, pr = same_pads(wd, x.FilterWidth(), x.StrideW())
            else:
                pt = pb = pl = pr = 0
            nodes.append(helper.make_node("AveragePool", [name(ins[0])], [name(outs[0])], kernel_shape=[x.FilterHeight(), x.FilterWidth()],
                                          strides=[x.StrideH(), x.StrideW()], pads=[pt, pl, pb, pr], count_include_pad=0))
        elif op == "RESIZE_BILINEAR":
            x = O(tflite.ResizeBilinearOptions)
            _, h, wd, _c = shape(ins[0])
            oh, ow = [int(v) for v in np.frombuffer(model.Buffers(g.Tensors(ins[1]).Buffer()).DataAsNumpy().tobytes(), dtype=np.int32)]
            mode = "align_corners" if x.AlignCorners() else ("half_pixel" if x.HalfPixelCenters() else "asymmetric")
            scales = add_init(np.array([1, 1, oh / h, ow / wd], dtype=np.float32), "s")
            nodes.append(helper.make_node("Resize", [name(ins[0]), add_init(np.zeros(0, dtype=np.float32), "r"), scales], [name(outs[0])], mode="linear", coordinate_transformation_mode=mode))
        else:
            raise NotImplementedError(op)
    nodes.append(helper.make_node("Identity", [name(g.Outputs(0))], ["output"]))
    graph = helper.make_graph(nodes, "selfie_seg",
                              [helper.make_tensor_value_info("input", TP.FLOAT, [1, 256, 256, 3])],
                              [helper.make_tensor_value_info("output", TP.FLOAT, [1, 1, 256, 256])], inits)
    m = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 11)])
    m.ir_version = 7
    onnx.checker.check_model(m)
    onnx.save(m, dst)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
