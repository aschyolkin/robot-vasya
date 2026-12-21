from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pygame

from jarvis_face import JarvisFace
from jarvis_face.renderer import EMOTIONS


KEYMAP = {
    pygame.K_1: "neutral",
    pygame.K_2: "happy",
    pygame.K_3: "surprised",
    pygame.K_4: "thinking",
    pygame.K_5: "curious",
    pygame.K_6: "doubt",
    pygame.K_7: "serious",
    pygame.K_8: "irritated",
    pygame.K_9: "sad",
    pygame.K_0: "tired",
    pygame.K_q: "wink",
    pygame.K_w: "laugh",
    pygame.K_e: "listening",
    pygame.K_r: "speaking",
    pygame.K_t: "processing",
}


def parse_args():
    parser = argparse.ArgumentParser(description="Jarvis Face demo")
    parser.add_argument("--windowed", action="store_true", help="Run in a resizable window")
    parser.add_argument("--size", default="1280x720", help="Window size, e.g. 1280x720")
    parser.add_argument("--fps", type=int, default=30, help="Target FPS (default: 30)")
    parser.add_argument("--show-help", action="store_true", help="Print keyboard controls and exit")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.show_help:
        print("1-0: neutral, happy, surprised, thinking, curious, doubt, serious, irritated, sad, tired")
        print("Q: wink | W: laugh | E: listening | R: speaking | T: processing | SPACE: cycle | ESC: quit")
        return 0

    pygame.init()
    pygame.display.set_caption("Jarvis Face")
    if args.windowed:
        try:
            width, height = (int(v) for v in args.size.lower().split("x", 1))
        except Exception:
            print("Invalid --size. Use WIDTHxHEIGHT, e.g. 1280x720", file=sys.stderr)
            return 2
        screen = pygame.display.set_mode((width, height), pygame.RESIZABLE)
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)

    clock = pygame.time.Clock()
    face = JarvisFace(screen)
    face.set_emotion("neutral")
    cycle_index = 0
    running = True

    while running:
        dt = min(clock.tick(max(10, args.fps)) / 1000.0, 0.1)
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    running = False
                elif event.key in KEYMAP:
                    face.set_emotion(KEYMAP[event.key])
                elif event.key == pygame.K_SPACE:
                    cycle_index = (cycle_index + 1) % len(EMOTIONS)
                    face.set_emotion(EMOTIONS[cycle_index])
                elif event.key == pygame.K_UP:
                    face.set_mouth_level(min(1.0, face.mouth_level + 0.1))
                elif event.key == pygame.K_DOWN:
                    face.set_mouth_level(max(0.0, face.mouth_level - 0.1))
        face.draw(dt)
        pygame.display.flip()

    pygame.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
