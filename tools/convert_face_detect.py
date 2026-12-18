"""Dev-only: take the weights out of MediaPipe's face_detection_short_range.tflite (BlazeFace, Apache-2.0) into a
plain numpy file, so the booth runs the face finder (app/facefind.py) with numpy alone: no OpenCV, TensorFlow or
MediaPipe at run time, and no internet.

    pip install opencv-python-headless        (OpenCV 4.8 or newer can read .tflite files)
    python tools/convert_face_detect.py face_detection_short_range.tflite app/models/face_detect.npz

The .tflite file is inside the mediapipe wheel (mediapipe/modules/face_detection/). The result is committed
(about 0.3 MB): one "<layer>.w" and "<layer>.b" array for every convolution, in OpenCV's NCHW order.
"""
import sys

import numpy as np


def convert(src: str, dst: str) -> int:
    import cv2
    net = cv2.dnn.readNetFromTFLite(src)
    out = {}
    for name in net.getLayerNames():
        layer = net.getLayer(name)
        if layer.type == "Convolution":
            out[name + ".w"] = layer.blobs[0].astype(np.float32)
            out[name + ".b"] = layer.blobs[1].reshape(-1).astype(np.float32)
    if not out:
        raise SystemExit("no convolution layers found: is this the face detection model?")
    np.savez_compressed(dst, **out)
    return len(out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    print(convert(sys.argv[1], sys.argv[2]), "arrays written to", sys.argv[2])
