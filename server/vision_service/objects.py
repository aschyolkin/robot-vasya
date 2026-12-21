"""Детекция предметов моделью NanoDet-Plus из OpenCV Zoo."""

import numpy as np

COCO = ("person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush")


RUSSIAN = dict(zip(COCO, (
    "человек", "велосипед", "автомобиль", "мотоцикл", "самолёт", "автобус", "поезд",
    "грузовик", "лодка", "светофор", "пожарный гидрант", "знак стоп", "паркомат", "скамейка",
    "птица", "кошка", "собака", "лошадь", "овца", "корова", "слон", "медведь", "зебра", "жираф",
    "рюкзак", "зонт", "сумка", "галстук", "чемодан", "фрисби", "лыжи", "сноуборд", "мяч",
    "воздушный змей", "бита", "бейсбольная перчатка", "скейтборд", "доска для сёрфинга",
    "теннисная ракетка", "бутылка", "бокал", "чашка", "вилка", "нож", "ложка", "миска",
    "банан", "яблоко", "бутерброд", "апельсин", "брокколи", "морковь", "хот-дог", "пицца",
    "пончик", "торт", "стул", "диван", "комнатное растение", "кровать", "стол", "унитаз",
    "телевизор", "ноутбук", "мышь", "пульт", "клавиатура", "телефон", "микроволновка",
    "духовка", "тостер", "раковина", "холодильник", "книга", "часы", "ваза", "ножницы",
    "плюшевый медведь", "фен", "зубная щётка",
), strict=True))


def detect(frame: np.ndarray, net, threshold: float = 0.5) -> list[dict]:
    """Вернуть классы, уверенность и нормированные рамки [x1, y1, x2, y2]."""
    height, width = frame.shape[:2]
    scale = min(416 / width, 416 / height)
    w, h = round(width * scale), round(height * scale)
    left, top = (416 - w) // 2, (416 - h) // 2
    image = np.zeros((416, 416, 3), dtype=np.float32)
    import cv2
    image[top:top + h, left:left + w] = cv2.resize(frame, (w, h))[:, :, ::-1]
    image -= (103.53, 116.28, 123.675)
    image /= (57.375, 57.12, 58.395)
    net.setInput(cv2.dnn.blobFromImage(image))
    outputs = net.forward(net.getUnconnectedOutLayersNames())
    candidates = []
    for stride, scores, boxes in zip((8, 16, 32), outputs[::2], outputs[1::2]):
        for i in np.flatnonzero(scores[0].max(axis=1) >= threshold):
            label = int(scores[0, i].argmax())
            if label >= len(COCO):
                continue
            logits = boxes[0, i].reshape(4, 8)
            weights = np.exp(logits - logits.max(axis=1, keepdims=True))
            distances = weights @ np.arange(8) / weights.sum(axis=1) * stride
            row, col = divmod(int(i), 416 // stride)
            cx, cy = col * stride + (stride - 1) / 2, row * stride + (stride - 1) / 2
            x1 = np.clip((cx - distances[0] - left) / w, 0, 1)
            y1 = np.clip((cy - distances[1] - top) / h, 0, 1)
            x2 = np.clip((cx + distances[2] - left) / w, 0, 1)
            y2 = np.clip((cy + distances[3] - top) / h, 0, 1)
            if x2 > x1 and y2 > y1:
                candidates.append((label, float(scores[0, i, label]), [float(x1), float(y1), float(x2), float(y2)]))
    # Подавляем пересечения только внутри одного класса.
    candidates.sort(key=lambda item: item[1], reverse=True)
    kept = []
    for label, score, box in candidates:
        def overlaps(other):
            a = other[2]
            intersection = max(0, min(box[2], a[2]) - max(box[0], a[0])) * max(0, min(box[3], a[3]) - max(box[1], a[1]))
            union = (box[2] - box[0]) * (box[3] - box[1]) + (a[2] - a[0]) * (a[3] - a[1]) - intersection
            return other[0] == label and intersection / union > 0.45
        if not any(overlaps(other) for other in kept):
            kept.append((label, score, box))
    return [{"label": COCO[label], "confidence": round(score, 4), "box": [round(v, 4) for v in box]} for label, score, box in kept[:20]]
