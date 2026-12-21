"""Регистрация одного человека по переданному снимку в локальной галерее."""

import argparse
from pathlib import Path
import cv2
from .identity import FaceGallery


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--models', type=Path, required=True)
    parser.add_argument('--gallery', type=Path, required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--image', type=Path)
    parser.add_argument('--forget', action='store_true')
    args = parser.parse_args()
    gallery = FaceGallery(args.models / 'sface.onnx', args.gallery)
    if args.forget:
        if not gallery.forget(args.name):
            raise SystemExit('Имя не найдено')
        return
    if not args.image:
        parser.error('Нужен --image')
    image = cv2.imread(str(args.image))
    if image is None:
        raise SystemExit('Не удалось прочитать снимок')
    h, w = image.shape[:2]
    detector = cv2.FaceDetectorYN.create(str(args.models / 'yunet.onnx'), '', (w, h), 0.82)
    _, faces = detector.detect(image)
    if faces is None or len(faces) != 1:
        raise SystemExit('На снимке должно быть одно лицо')
    gallery.enroll(args.name, gallery.feature(image, faces[0]))
    print('Лицо зарегистрировано')


if __name__ == '__main__':
    main()
