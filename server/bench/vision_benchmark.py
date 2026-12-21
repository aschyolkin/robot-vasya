#!/usr/bin/env python3
"""Compare OpenAI-compatible vision endpoints on three public images."""
import base64
import json
import os
from pathlib import Path
import time
import urllib.request

CASES = [('dog.jpg', 'Что изображено на фотографии? Назови животное и его основные цвета.'), ('fruits.jpg', 'Какие фрукты видны? Перечисли только уверенно различимые.'), ('sudoku.png', 'Что изображено? Есть ли в изображении числа?')]
for name, prompt in CASES:
    path = Path('/tmp/vision-images') / name
    mime = 'image/png' if path.suffix == '.png' else 'image/jpeg'
    data = base64.b64encode(path.read_bytes()).decode()
    for label, url, model, key in [('qwen', 'http://127.0.0.1:18081/v1/chat/completions', 'qwen', 'local'), ('deepseek', 'https://api.deepseek.com/chat/completions', 'deepseek-flash', os.environ.get('DEEPSEEK_API_KEY', ''))]:
        if os.environ.get('VISION_PROVIDER') and label != os.environ['VISION_PROVIDER']:
            continue
        payload = {'model': model, 'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': prompt}, {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}]}], 'temperature': 0, 'max_tokens': 60}
        if label == 'deepseek':
            payload['thinking'] = {'type': 'disabled'}
        req = urllib.request.Request(url, json.dumps(payload).encode(), {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=600) as response:
                result = json.load(response)
            print(json.dumps({'case': name, 'provider': label, 'seconds': round(time.monotonic()-start, 2), 'answer': result['choices'][0]['message']['content'], 'usage': result.get('usage')}, ensure_ascii=False), flush=True)
        except Exception as exc:
            print(json.dumps({'case': name, 'provider': label, 'error': str(exc)}, ensure_ascii=False), flush=True)
