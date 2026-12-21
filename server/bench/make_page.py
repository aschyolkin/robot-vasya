"""Страница для прослушивания результатов tts_bench.py: out/index.html (открыть в браузере на ПК).

    python3 server/bench/make_page.py server/bench/out
"""

from __future__ import annotations

import html
import json
import statistics as st
import sys
from pathlib import Path

LICENSES = {   # голос -> лицензия (проект личный, некоммерческий — NC подходит)
    "piper-denis": "CC0", "piper-dmitri": "CC0", "piper-irina": "неизвестна (данные RHVoice)",
    "piper-ruslan": "CC BY-NC-SA 4.0",
}
ENGINE_INFO = {
    "rhvoice": "RHVoice 1.14 (Debian), параметрический, не нейросеть. Лицензия движка GPL-2+, голоса — свои лицензии",
    "piper": "Piper 1.8.0 (piper1-gpl, GPL-3.0), нейросеть VITS/ONNX, модель 63 МБ на голос",
    "silero": "Silero v5_6_ru, нейросеть на torch, 148 МБ на все 5 голосов; CC BY-NC-SA 4.0",
    "silero_norm": "тот же Silero, но текст сначала прошёл нормализацию (services/text_norm.py): цифры и латиница — словами",
}
ENGINES = ("rhvoice", "piper", "silero", "silero_norm")


def main(out: Path) -> None:
    phrases = []
    for line in (Path(__file__).parent / "tts_phrases.txt").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            phrases.append(line.split("\t", 2))
    voices, stats = [], []
    for engine in ENGINES:
        rep = json.loads((out / f"{engine}.json").read_text(encoding="utf-8"))
        for v, d in rep["voices"].items():
            key = f"{engine}-{v}"
            voices.append((engine, v, key))
            ok = [p for p in d["phrases"] if "synth_s" in p]
            stats.append((engine, v, st.median(p["rtf"] for p in ok),
                          st.median(p["first_audio_s"] for p in ok), rep["peak_rss_mb"],
                          ok[0]["sample_rate"], LICENSES.get(key, "")))

    def btn(engine: str, v: str, key: str, pid: str) -> str:
        return (f'<button class="v {engine}" data-src="{key}/{pid}.wav" data-voice="{key}">'
                f'{html.escape(v)}</button>')

    cards = []
    for pid, cat, text in phrases:
        groups = []
        for engine in ENGINES:
            b = "".join(btn(e, v, k, pid) for e, v, k in voices if e == engine)
            groups.append(f'<div class="grp"><span class="eng">{engine}</span>{b}</div>')
        cards.append(f'<section class="card" data-pid="{pid}"><div class="head"><span class="cat">{pid} · '
                     f'{html.escape(cat)}</span><button class="all">▶ все голоса подряд</button></div>'
                     f'<p class="text">{html.escape(text)}</p>{"".join(groups)}</section>')
    rows = "".join(
        f'<tr><td>{e}</td><td><label><input type="checkbox" class="fav" data-voice="{e}-{v}"> {v}</label></td>'
        f'<td>{rtf:.3f}</td><td>{fa:.2f}</td><td>{rss:.0f}</td><td>{sr}</td><td>{html.escape(lic)}</td></tr>'
        for e, v, rtf, fa, rss, sr, lic in stats)
    info = "".join(f"<li><b>{e}</b> — {html.escape(t)}</li>" for e, t in ENGINE_INFO.items())

    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Голоса Васи</title>
<style>
:root{{--bg:#f6f5f2;--card:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e1dc;--rh:#2f6f4f;--pi:#2f4f8f;--si:#8f3f2f;--on:#f0b400}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--card:#1f2024;--fg:#ececef;--mut:#9a9aa2;--line:#2e2f35;--rh:#5fbf8f;--pi:#7f9fdf;--si:#e08f6f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:16px}}h1{{font-size:22px;margin:8px 0}}p.lead,li{{color:var(--mut)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:12px 0}}
.head{{display:flex;justify-content:space-between;align-items:center;gap:8px}}.cat{{color:var(--mut);font-size:13px}}
.text{{font-size:17px;margin:6px 0 10px}}.grp{{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:4px 0}}
.eng{{width:96px;font-size:12px;color:var(--mut);text-transform:uppercase}}
button{{font:inherit;font-size:13px;border:1px solid var(--line);background:transparent;color:var(--fg);border-radius:6px;padding:3px 9px;cursor:pointer}}
button.v.rhvoice{{border-color:var(--rh)}}button.v.piper{{border-color:var(--pi)}}button.v.silero,button.v.silero_norm{{border-color:var(--si)}}
button.playing{{background:var(--on);color:#000;border-color:var(--on)}}button.v.fav::after{{content:" ★"}}
table{{border-collapse:collapse;width:100%;font-size:14px}}td,th{{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left}}
.tw{{overflow-x:auto}}#favs{{position:sticky;top:0;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line);z-index:1}}
</style></head><body><main>
<h1>Голоса Васи — сравнение TTS</h1>
<p class="lead">15 одинаковых фраз, синтез на TrueNAS (Ryzen 7 5825U, 4 ядра на движок). Текст подан как есть —
числа и сокращения без предварительной обработки. Клик по имени — проиграть, ещё клик — стоп.
Отметь понравившиеся голоса в таблице внизу.</p>
<div id="favs">Понравились: <span id="favlist">—</span></div>
{"".join(cards)}
<h2>Цифры</h2><ul>{info}</ul>
<p class="lead">RTF — время синтеза / длительность звука (меньше — быстрее). Первое аудио — медиана задержки до начала
звука. RHVoice загружает голос на каждую фразу — время с запасом.</p>
<div class="tw"><table><tr><th>движок</th><th>голос ★</th><th>RTF</th><th>1-е аудио, с</th><th>пик RSS, МБ</th>
<th>Гц</th><th>лицензия голоса</th></tr>{rows}</table></div>
</main><script>
const audio = new Audio(); let cur = null, queue = [];
function stop(){{ audio.pause(); queue = []; if (cur) cur.classList.remove('playing'); cur = null; }}
function play(b){{ if (cur) cur.classList.remove('playing'); cur = b; b.classList.add('playing');
  audio.src = b.dataset.src; audio.play(); }}
audio.onended = () => {{ if (cur) cur.classList.remove('playing'); cur = null; if (queue.length) play(queue.shift()); }};
document.querySelectorAll('button.v').forEach(b => b.onclick = () => {{ if (cur === b) stop(); else {{ queue = []; play(b); }} }});
document.querySelectorAll('button.all').forEach(b => b.onclick = () => {{ stop();
  queue = [...b.closest('.card').querySelectorAll('button.v')]; play(queue.shift()); }});
let favs = new Set(); try {{ favs = new Set(JSON.parse(localStorage.getItem('vasya-tts-favs') || '[]')); }} catch (e) {{}}
function render(){{ document.getElementById('favlist').textContent = [...favs].join(', ') || '—';
  document.querySelectorAll('button.v').forEach(b => b.classList.toggle('fav', favs.has(b.dataset.voice)));
  document.querySelectorAll('input.fav').forEach(c => c.checked = favs.has(c.dataset.voice));
  try {{ localStorage.setItem('vasya-tts-favs', JSON.stringify([...favs])); }} catch (e) {{}} }}
document.querySelectorAll('input.fav').forEach(c => c.onchange = () => {{
  c.checked ? favs.add(c.dataset.voice) : favs.delete(c.dataset.voice); render(); }});
render();
</script></body></html>"""
    (out / "index.html").write_text(page, encoding="utf-8")
    print(out / "index.html")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
