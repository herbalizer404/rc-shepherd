"""Animated terminal demo (SVG, CSS only) for the README."""
import html, sys

FS = 15; CW = FS * 0.6; LH = 23; PAD = 22; TOP = 48
GREEN, DIM, FG, BG, BAR = "#4ade80", "#7d8590", "#d1d7e0", "#0f1115", "#161a21"
# ("cmd", text): typed command; ("out", text, [(start, end, color)]): output line; ("pause", seconds)
SCRIPT = [
    ("cmd", "pipx install rc-shepherd"),
    ("out", "  installed package rc-shepherd 0.6.1, installed using Python 3.12"),
    ("pause", 0.6),
    ("cmd", "rc-shepherd service install"),
    ("out", "wrote ~/.config/systemd/user/rc-shepherd.service"),
    ("out", "service installed and started"),
    ("pause", 0.6),
    ("cmd", "rc-shepherd list"),
    ("out", "serve  ~/code/api   (has Claude sessions)", [(0, 5, GREEN)]),
    ("out", "serve  ~/code/web   (has Claude sessions)", [(0, 5, GREEN)]),
    ("out", "skip   ~/code/demo  (untrusted: run `claude` there once)", [(0, 4, DIM), (20, 57, DIM)]),
    ("pause", 0.6),
    ("cmd", "rc-shepherd status"),
    ("out", "supervisor pid 2731 · config ~/.config/rc-shepherd/config.toml", [(0, 64, DIM)]),
    ("out", "api        · running · pid 2733 · up 12s · 0 restart(s)", [(13, 20, GREEN), (20, 56, DIM)]),
    ("out", "web        · running · pid 2735 · up 12s · 0 restart(s)", [(13, 20, GREEN), (20, 56, DIM)]),
]
TYPE, OUT, HOLD = 0.045, 0.18, 4.0

events, t, row = [], 0.6, 0
for item in SCRIPT:
    if item[0] == "pause":
        t += item[1]; continue
    if item[0] == "cmd":
        dur = len(item[1]) * TYPE
        events.append(("cmd", row, item[1], [], t, dur)); t += dur + 0.35
    else:
        events.append(("out", row, item[1], item[2] if len(item) > 2 else [], t, 0)); t += OUT
    row += 1
TOTAL = t + HOLD
width = int(PAD * 2 + CW * 72); height = int(TOP + row * LH + PAD)

def pct(x): return f"{100 * x / TOTAL:.3f}%"

css, body = [], []
for i, (kind, r, text, spans, start, dur) in enumerate(events):
    y = TOP + r * LH + FS
    if kind == "cmd":
        full = "$ " + text
        w = len(full) * CW
        css.append(f"@keyframes t{i}{{0%,{pct(start)}{{width:{2*CW}px}}{pct(start+dur)},{pct(TOTAL-0.3)}{{width:{w}px}}100%{{width:{2*CW}px}}}}")
        css.append(f"#c{i} rect{{animation:t{i} {TOTAL:.2f}s infinite;animation-timing-function:steps({len(text)},end)}}")
        css.append(f"@keyframes v{i}{{0%,{pct(max(start-0.01,0))}{{opacity:0}}{pct(start)},{pct(TOTAL-0.3)}{{opacity:1}}100%{{opacity:0}}}}")
        body.append(f'<clipPath id="c{i}"><rect x="{PAD}" y="{y-FS}" height="{LH}" width="0"/></clipPath>')
        body.append(f'<g style="animation:v{i} {TOTAL:.2f}s infinite" clip-path="url(#c{i})"><text x="{PAD}" y="{y}" textLength="{w:.1f}">'
                    f'<tspan fill="{GREEN}">$ </tspan><tspan fill="{FG}">{html.escape(text)}</tspan></text></g>')
    else:
        css.append(f"@keyframes v{i}{{0%,{pct(start-0.01)}{{opacity:0}}{pct(start)},{pct(TOTAL-0.3)}{{opacity:1}}100%{{opacity:0}}}}")
        parts, pos = [], 0
        for a, b, color in sorted(spans):
            if a > pos: parts.append((text[pos:a], FG))
            parts.append((text[a:b], color)); pos = b
        if pos < len(text): parts.append((text[pos:], FG))
        tspans = "".join(f'<tspan fill="{c}">{html.escape(s)}</tspan>' for s, c in parts if s)
        body.append(f'<text x="{PAD}" y="{y}" textLength="{len(text)*CW:.1f}" style="animation:v{i} {TOTAL:.2f}s infinite;opacity:0">{tspans}</text>')

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="rc-shepherd demo: install with pipx, install the service, list projects, show status">
<style>text{{font:{FS}px ui-monospace,SFMono-Regular,Menlo,Consolas,"DejaVu Sans Mono","Liberation Mono",monospace;white-space:pre}}
{chr(10).join(css)}
@media (prefers-reduced-motion: reduce){{*{{animation:none!important;opacity:1!important}}clipPath rect{{width:100%!important}}}}</style>
<rect width="{width}" height="{height}" rx="10" fill="{BG}"/>
<rect width="{width}" height="32" rx="10" fill="{BAR}"/><rect y="22" width="{width}" height="10" fill="{BAR}"/>
<circle cx="20" cy="16" r="6" fill="#3a404b"/><circle cx="40" cy="16" r="6" fill="#3a404b"/><circle cx="60" cy="16" r="6" fill="#3a404b"/>
{chr(10).join(body)}
</svg>'''
open(sys.argv[1], "w").write(svg)
print(f"{width}x{height}, {TOTAL:.1f}s loop, {len(svg)} bytes")
