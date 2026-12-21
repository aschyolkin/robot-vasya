# Jarvis Face

Лёгкий 2D-рендерер лица робота для Armbian / ARM64 / Pygame. Целевая платформа — мини-ПК S905 с 1 ГБ RAM.

## Что внутри

- Чёрный фон, серый прямоугольный корпус, антенна и бирюзовые боковые индикаторы.
- Динамические глаза, зрачки, веки, брови и рот.
- 15 состояний: `neutral`, `happy`, `surprised`, `thinking`, `curious`, `doubt`, `serious`, `irritated`, `sad`, `tired`, `wink`, `laugh`, `listening`, `speaking`, `processing`.
- Случайное моргание и небольшие движения взгляда.
- Полноэкранный режим и масштабирование под фактическое разрешение дисплея.
- SVG-исходники корпуса и базовых элементов в `assets/`. На устройстве SVG-движок не нужен: статический корпус заранее отрендерен в `assets/base.png`, динамика рисуется Pygame.

## Установка на Armbian

Рекомендуется Armbian Minimal без тяжёлого Desktop Environment. Для первого запуска нужен работающий графический вывод SDL/DRM или X11.

```bash
sudo apt update
sudo apt install --no-install-recommends python3 python3-venv python3-pip python3-pygame

cd ~/jarvis-face
python3 -m venv --system-site-packages .venv
.venv/bin/python main.py
```

Если системный пакет `python3-pygame` недоступен:

```bash
.venv/bin/pip install -r requirements.txt
```

Оконный тест (удобно по SSH с X11 или на рабочем компьютере):

```bash
.venv/bin/python main.py --windowed --size 1280x720
```

## Управление в демо

| Клавиша | Состояние |
|---|---|
| `1` | Neutral |
| `2` | Happy |
| `3` | Surprised |
| `4` | Thinking |
| `5` | Curious |
| `6` | Doubt |
| `7` | Serious |
| `8` | Irritated |
| `9` | Sad |
| `0` | Tired |
| `Q` | Wink |
| `W` | Laugh |
| `E` | Listening |
| `R` | Speaking |
| `T` | Processing |
| `Space` | Следующее состояние |
| `Up/Down` | Изменить открытие рта |
| `Esc` | Выход |

## Использование из другого Python-кода

```python
import pygame
from jarvis_face import JarvisFace

pygame.init()
screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
face = JarvisFace(screen)

face.set_emotion("listening")
face.set_listening_level(0.7)

# В основном цикле приложения:
# face.set_emotion("thinking")
# face.set_emotion("speaking")
# face.set_mouth_level(0.35)  # 0.0 ... 1.0; можно обновлять по уровню аудио
# face.draw(dt)
# pygame.display.flip()
```

`set_emotion()` принимает только имена из списка `EMOTIONS`. `set_mouth_level()` и `set_listening_level()` принимают значения от 0 до 1.

## Важные замечания по S905 / 1 ГБ RAM

- Рендеринг выполняется в логическом разрешении 1280x720 и масштабируется под монитор.
- Целевая частота — 30 FPS; для экономии CPU можно запустить `--fps 20`.
- Нет Chromium, OpenGL 3D, видеофонов или нейросетей в процессе рендеринга.
- Если графический драйвер на конкретном Armbian не поддерживает SDL/DRM, сначала проверьте запуск в X11/оконном режиме. Само наличие `/dev/fb0` ещё не гарантирует, что Pygame сможет корректно использовать framebuffer.
- Данный прототип пока не подключён к микрофону, Vosk, RHVoice или DeepSeek. Это следующий слой интеграции.

## Структура

```text
jarvis-face/
├── main.py
├── requirements.txt
├── README.md
├── assets/
│   ├── base.svg
│   ├── base.png
│   └── components/
│       ├── eye.svg
│       ├── brow.svg
│       └── mouth.svg
└── jarvis_face/
    ├── __init__.py
    └── renderer.py
```
