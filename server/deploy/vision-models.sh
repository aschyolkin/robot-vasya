#!/bin/sh
set -eu
dest=${1:?путь к каталогу моделей}
mkdir -p "$dest"
fetch() {
    if ! echo "$3  $dest/$1.onnx" | sha256sum --status -c - 2>/dev/null; then
        curl -fsSL --retry 2 --max-time 90 "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/$2.onnx" -o "$dest/$1.tmp"
        echo "$3  $dest/$1.tmp" | sha256sum -c -
        mv "$dest/$1.tmp" "$dest/$1.onnx"
    fi
}
fetch yunet face_detection_yunet/face_detection_yunet_2023mar 8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
fetch nanodet object_detection_nanodet/object_detection_nanodet_2022nov 4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186
fetch sface face_recognition_sface/face_recognition_sface_2021dec 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
fetch pose pose_estimation_mediapipe/pose_estimation_mediapipe_2023mar 9d89c599319a18fb7d2e28451a883476164543182bafca5f09eb2cf767ed2f3f
