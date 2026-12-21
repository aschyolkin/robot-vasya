"""Страница сетки тональностей eugene-low: out/tone/index.html.  python3 server/bench/make_tone_page.py server/bench/out/tone"""
import html, sys
from pathlib import Path

STEPS = list(range(-5, 11))


def cell(d: str, pid: str, label: str) -> str:
    return f'<td><button class="v" data-src="{d}/{pid}.wav" data-voice="{d}">{label}</button></td>'


def main(out: Path) -> None:
    phrases = [l.split("\t", 1) for l in (Path(__file__).parent / "tone_phrases.txt").read_text(encoding="utf-8").splitlines()
               if l.strip() and not l.startswith("#")]
    head = "".join(f"<th>{'0' if s == 0 else f'{s:+d}'}</th>" for s in STEPS)
    cards = []
    for pid, text in phrases:
        rows = []
        for mode, name in (("keep", "тембр сохранён"), ("shift", "тембр сдвинут")):
            tds = "".join(cell("base-low" if s == 0 else f"st{s}-{mode}", pid, "▶") for s in STEPS)
            rows.append(f"<tr><th>{name}</th>{tds}</tr>")
        rows.append(f'<tr><th>SSML x-low</th>{cell("base-x-low", pid, "▶")}<td colspan="{len(STEPS) - 1}"></td></tr>')
        cards.append(f'<section class="card"><p class="text">{html.escape(text)}</p><div class="tw"><table>'
                     f'<tr><th>полутоны →</th>{head}</tr>{"".join(rows)}</table></div></section>')
    favs = "".join(f'<label><input type="checkbox" class="fav" data-voice="{d}"> {n}</label>' for d, n in
                   [("base-low", "0 (eugene-low)"), ("base-x-low", "SSML x-low")] +
                   [(f"st{s}-{m}", f"{s:+d} {'сохр.' if m == 'keep' else 'сдвиг'}") for m in ("keep", "shift") for s in STEPS if s])
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Вася: тональности</title>
<style>
:root{{--bg:#f6f5f2;--card:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e1dc;--on:#f0b400;--acc:#8f3f2f}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--card:#1f2024;--fg:#ececef;--mut:#9a9aa2;--line:#2e2f35;--acc:#e08f6f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
main{{max-width:960px;margin:0 auto;padding:16px}}h1{{font-size:22px}}.lead{{color:var(--mut)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
.text{{font-size:17px;margin:0 0 8px}}table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid var(--line);padding:5px 4px;text-align:center;font-size:13px}}th:first-child{{text-align:left;color:var(--mut);white-space:nowrap}}
.tw{{overflow-x:auto}}button{{font:inherit;border:1px solid var(--acc);background:transparent;color:var(--fg);border-radius:6px;padding:3px 12px;cursor:pointer}}
button.playing{{background:var(--on);color:#000;border-color:var(--on)}}button.v.fav::after{{content:" ★"}}
.favs{{display:flex;flex-wrap:wrap;gap:10px 18px;font-size:14px}}
#top{{position:sticky;top:0;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line);z-index:1}}
</style></head><body><main>
<h1>Вася: тональности (eugene-low)</h1>
<p class="lead">0 — текущий eugene-low. Минус — ниже, плюс — выше (в полутонах). «Тембр сохранён» — тот же голос
выше/ниже; «тембр сдвинут» — голос «крупнее» (ниже) или «мельче» (выше). Отметь ★ лучшие внизу.</p>
<div id="top">Понравились: <span id="favlist">—</span></div>
{"".join(cards)}
<section class="card"><b>★ Лучшие</b><div class="favs">{favs}</div></section>
</main><script>
const audio = new Audio(); let cur = null;
function stop(){{ audio.pause(); if (cur) cur.classList.remove('playing'); cur = null; }}
document.querySelectorAll('button.v').forEach(b => b.onclick = () => {{
  if (cur === b) {{ stop(); return; }} stop(); cur = b; b.classList.add('playing'); audio.src = b.dataset.src; audio.play(); }});
audio.onended = stop;
let favs = new Set(); try {{ favs = new Set(JSON.parse(localStorage.getItem('vasya-tone-favs') || '[]')); }} catch (e) {{}}
const names = {{}}; document.querySelectorAll('input.fav').forEach(c => names[c.dataset.voice] = c.parentElement.textContent.trim());
function render(){{ document.getElementById('favlist').textContent = [...favs].map(v => names[v] || v).join(', ') || '—';
  document.querySelectorAll('button.v').forEach(b => b.classList.toggle('fav', favs.has(b.dataset.voice)));
  document.querySelectorAll('input.fav').forEach(c => c.checked = favs.has(c.dataset.voice));
  try {{ localStorage.setItem('vasya-tone-favs', JSON.stringify([...favs])); }} catch (e) {{}} }}
document.querySelectorAll('input.fav').forEach(c => c.onchange = () => {{
  c.checked ? favs.add(c.dataset.voice) : favs.delete(c.dataset.voice); render(); }});
render();
</script></body></html>"""
    (out / "index.html").write_text(page, encoding="utf-8")
    print(out / "index.html")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
