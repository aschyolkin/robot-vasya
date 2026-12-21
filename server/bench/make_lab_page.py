"""Страница подбора своего голоса: out/lab/index.html (результаты voice_lab.py + пресеты обработки).

    python3 server/bench/make_lab_page.py server/bench/out/lab
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

GROUPS = [
    ("fx-", "Silero v5 + обработка: грубый робот-баритон",
     "baritone — тон ниже; tin — жестяной корпус; gruff — ниже + хрипотца + жесть; gruff-fast — то же, бойчее; "
     "robot — кольцевая модуляция"),
    ("v5-", "Silero v5 + SSML", "штатный голос; low — ниже; xlow-slow — сильно ниже и медленнее"),
    ("v4-random", "Silero v4: случайные голоса",
     "каждый номер — свой тембр; понравившийся сохраняется файлом и становится голосом Васи"),
]


def main(lab: Path) -> None:
    phrases = [line.split("\t", 2) for line in
               (Path(__file__).parent / "lab_phrases.txt").read_text(encoding="utf-8").splitlines()
               if line.strip() and not line.startswith("#")]
    dirs = sorted(d.name for d in lab.iterdir() if d.is_dir() and d.name != "voices")
    sections = []
    for prefix, title, note in GROUPS:
        variants = [d for d in dirs if d.startswith(prefix)]
        rows = []
        for pid, cat, text in phrases:
            btns = "".join(f'<button class="v" data-src="{v}/{pid}.wav" data-voice="{v}">'
                           f'{html.escape(v.removeprefix(prefix))}</button>' for v in variants)
            rows.append(f'<div class="row"><div class="t"><span class="cat">{pid} · {html.escape(cat)}</span> '
                        f'{html.escape(text)}</div><div class="b">{btns}</div></div>')
        favs = "".join(f'<label><input type="checkbox" class="fav" data-voice="{v}"> '
                       f'{html.escape(v.removeprefix(prefix))}</label>' for v in variants)
        sections.append(f'<section class="card"><h2>{html.escape(title)}</h2><p class="note">{html.escape(note)}</p>'
                        f'{"".join(rows)}<div class="favs">★ {favs}</div></section>')
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Свой голос Васи</title>
<style>
:root{{--bg:#f6f5f2;--card:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e1dc;--on:#f0b400;--acc:#8f3f2f}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--card:#1f2024;--fg:#ececef;--mut:#9a9aa2;--line:#2e2f35;--acc:#e08f6f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:16px}}h1{{font-size:22px}}h2{{font-size:18px;margin:0 0 4px}}
.note,.lead,.cat{{color:var(--mut)}}.cat{{font-size:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
.row{{padding:8px 0;border-top:1px solid var(--line)}}.t{{margin-bottom:6px}}.b{{display:flex;flex-wrap:wrap;gap:6px}}
button{{font:inherit;font-size:13px;border:1px solid var(--acc);background:transparent;color:var(--fg);border-radius:6px;padding:3px 9px;cursor:pointer}}
button.playing{{background:var(--on);color:#000;border-color:var(--on)}}button.v.fav::after{{content:" ★"}}
.favs{{border-top:1px solid var(--line);padding-top:8px;display:flex;flex-wrap:wrap;gap:12px;font-size:14px}}
#top{{position:sticky;top:0;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line);z-index:1}}
</style></head><body><main>
<h1>Свой голос Васи</h1>
<p class="lead">Текст уже нормализован (цифры и латиница — словами). Клик — проиграть, ещё клик — стоп.
Отметь ★ понравившиеся варианты — список вверху.</p>
<div id="top">Понравились: <span id="favlist">—</span></div>
{"".join(sections)}
</main><script>
const audio = new Audio(); let cur = null;
function stop(){{ audio.pause(); if (cur) cur.classList.remove('playing'); cur = null; }}
document.querySelectorAll('button.v').forEach(b => b.onclick = () => {{
  if (cur === b) {{ stop(); return; }} stop(); cur = b; b.classList.add('playing'); audio.src = b.dataset.src; audio.play(); }});
audio.onended = stop;
let favs = new Set(); try {{ favs = new Set(JSON.parse(localStorage.getItem('vasya-lab-favs') || '[]')); }} catch (e) {{}}
function render(){{ document.getElementById('favlist').textContent = [...favs].join(', ') || '—';
  document.querySelectorAll('button.v').forEach(b => b.classList.toggle('fav', favs.has(b.dataset.voice)));
  document.querySelectorAll('input.fav').forEach(c => c.checked = favs.has(c.dataset.voice));
  try {{ localStorage.setItem('vasya-lab-favs', JSON.stringify([...favs])); }} catch (e) {{}} }}
document.querySelectorAll('input.fav').forEach(c => c.onchange = () => {{
  c.checked ? favs.add(c.dataset.voice) : favs.delete(c.dataset.voice); render(); }});
render();
</script></body></html>"""
    (lab / "index.html").write_text(page, encoding="utf-8")
    print(lab / "index.html")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
