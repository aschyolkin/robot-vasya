"""Страница второго круга: eugene / eugene-low × стиль сарказма × обработка -> out/lab2/index.html.

    python3 server/bench/make_lab2_page.py server/bench/out/lab2
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

STYLES = [("plain", "без разметки"), ("drawl", "тянет и паузы"), ("risefall", "вверх-вниз")]
COLS = [("raw-{}", "eugene"), ("low-{}", "eugene-low"), ("low-{}-gruff", "low + хрипотца"),
        ("low-{}-tin", "low + жесть")]


def main(lab: Path) -> None:
    rows: dict[str, str] = {}
    for line in (Path(__file__).parent / "sarcasm.tsv").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            pid, style, text = line.split("\t", 2)
            if style == "plain":
                rows[pid] = text
    cards = []
    for pid, text in rows.items():
        trs = []
        for style, sname in STYLES:
            tds = "".join(f'<td><button class="v" data-src="{c.format(style)}/{pid}.wav" '
                          f'data-voice="{c.format(style)}">▶</button></td>' for c, _ in COLS)
            trs.append(f"<tr><th>{sname}</th>{tds}</tr>")
        head = "".join(f"<th>{n}</th>" for _, n in COLS)
        cards.append(f'<section class="card"><p class="text"><span class="cat">{pid}</span> {html.escape(text)}</p>'
                     f'<div class="tw"><table><tr><th></th>{head}</tr>{"".join(trs)}</table></div></section>')
    favs = "".join(f'<label><input type="checkbox" class="fav" data-voice="{c.format(s)}"> {sn} · {n}</label>'
                   for s, sn in STYLES for c, n in COLS)
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Вася: сарказм</title>
<style>
:root{{--bg:#f6f5f2;--card:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e1dc;--on:#f0b400;--acc:#8f3f2f}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--card:#1f2024;--fg:#ececef;--mut:#9a9aa2;--line:#2e2f35;--acc:#e08f6f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
main{{max-width:900px;margin:0 auto;padding:16px}}h1{{font-size:22px}}.lead,.cat{{color:var(--mut)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
.text{{font-size:17px;margin:0 0 8px}}table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid var(--line);padding:5px 6px;text-align:center;font-size:13px}}th:first-child{{text-align:left;color:var(--mut)}}
.tw{{overflow-x:auto}}button{{font:inherit;border:1px solid var(--acc);background:transparent;color:var(--fg);border-radius:6px;padding:3px 14px;cursor:pointer}}
button.playing{{background:var(--on);color:#000;border-color:var(--on)}}button.v.fav::after{{content:" ★"}}
.favs{{display:flex;flex-wrap:wrap;gap:10px 18px;font-size:14px}}
#top{{position:sticky;top:0;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line);z-index:1}}
</style></head><body><main>
<h1>Вася: тон и сарказм (eugene)</h1>
<p class="lead">Строки — стиль интонации (разметка SSML: паузы, растяжка, высота отдельных слов), столбцы — голос.
«eugene-low» — твой выбор: вся фраза на ступень ниже, акценты сохранены. Отметь ★ лучшие сочетания внизу.</p>
<div id="top">Понравились: <span id="favlist">—</span></div>
{"".join(cards)}
<section class="card"><b>★ Лучшие сочетания</b><div class="favs">{favs}</div></section>
</main><script>
const audio = new Audio(); let cur = null;
function stop(){{ audio.pause(); if (cur) cur.classList.remove('playing'); cur = null; }}
document.querySelectorAll('button.v').forEach(b => b.onclick = () => {{
  if (cur === b) {{ stop(); return; }} stop(); cur = b; b.classList.add('playing'); audio.src = b.dataset.src; audio.play(); }});
audio.onended = stop;
let favs = new Set(); try {{ favs = new Set(JSON.parse(localStorage.getItem('vasya-lab2-favs') || '[]')); }} catch (e) {{}}
const names = {{}}; document.querySelectorAll('input.fav').forEach(c => names[c.dataset.voice] = c.parentElement.textContent.trim());
function render(){{ document.getElementById('favlist').textContent = [...favs].map(v => names[v] || v).join(', ') || '—';
  document.querySelectorAll('button.v').forEach(b => b.classList.toggle('fav', favs.has(b.dataset.voice)));
  document.querySelectorAll('input.fav').forEach(c => c.checked = favs.has(c.dataset.voice));
  try {{ localStorage.setItem('vasya-lab2-favs', JSON.stringify([...favs])); }} catch (e) {{}} }}
document.querySelectorAll('input.fav').forEach(c => c.onchange = () => {{
  c.checked ? favs.add(c.dataset.voice) : favs.delete(c.dataset.voice); render(); }});
render();
</script></body></html>"""
    (lab / "index.html").write_text(page, encoding="utf-8")
    print(lab / "index.html")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
