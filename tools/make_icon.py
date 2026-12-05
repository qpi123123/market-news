"""앱 아이콘: 파란 그라데이션 둥근 사각형 + 흰색 상승 라인 + 끝점, 뒤에 옅은 막대 3개."""
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path("collector/static")
OUT.mkdir(parents=True, exist_ok=True)

TOP, BOTTOM = (79, 156, 255), (27, 79, 214)   # #4f9cff → #1b4fd6
LINE = [(0.20, 0.66), (0.40, 0.50), (0.56, 0.58), (0.80, 0.32)]
BARS = [(0.24, 0.62), (0.46, 0.50), (0.68, 0.40)]   # (x 중심, 막대 위쪽 y)

SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0" stop-color="#4f9cff"/><stop offset="1" stop-color="#1b4fd6"/></linearGradient></defs>
  <rect width="100" height="100" rx="24" fill="url(#g)"/>
  {''.join(f'<rect x="{x*100-6:.0f}" y="{y*100:.0f}" width="12" height="{80-y*100:.0f}" rx="3" fill="#fff" opacity=".18"/>' for x, y in BARS)}
  <polyline points="{' '.join(f'{x*100:.0f},{y*100:.0f}' for x, y in LINE)}" fill="none" stroke="#fff"
    stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="{LINE[-1][0]*100:.0f}" cy="{LINE[-1][1]*100:.0f}" r="7.5" fill="#fff"/>
  <circle cx="{LINE[-1][0]*100:.0f}" cy="{LINE[-1][1]*100:.0f}" r="3.2" fill="#1b4fd6"/>
</svg>
"""
(OUT / "icon.svg").write_text(SVG, encoding="utf-8")


def png(size: int, rounded: bool = True) -> Image.Image:
    s = size * 4  # 4배로 그린 뒤 줄여서 계단 현상 제거
    grad = Image.new("RGB", (s, s))
    px = grad.load()
    for y in range(s):
        for x in range(s):
            t = (x + y) / (2 * s)
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.24) if rounded else 0, fill=255)
    img.paste(grad, (0, 0), mask)
    bars = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bars)
    for x, y in BARS:
        bd.rounded_rectangle([s * (x - 0.06), s * y, s * (x + 0.06), s * 0.80], radius=int(s * 0.03), fill=(255, 255, 255, 255))
    alpha = bars.getchannel("A").point(lambda a: a * 46 // 255)
    bars.putalpha(Image.composite(alpha, Image.new("L", (s, s), 0), mask))
    img = Image.alpha_composite(img, bars)
    d = ImageDraw.Draw(img)
    pts = [(s * x, s * y) for x, y in LINE]
    w = int(s * 0.07)
    d.line(pts, fill="white", width=w, joint="curve")
    for x, y in pts:   # 둥근 끝·꺾임
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill="white")
    cx, cy = pts[-1]
    r1, r2 = s * 0.075, s * 0.032
    d.ellipse([cx - r1, cy - r1, cx + r1, cy + r1], fill="white")
    d.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=BOTTOM)
    return img.resize((size, size), Image.LANCZOS)


png(180, rounded=False).save(OUT / "icon-180.png")   # iOS가 직접 둥글게 깎음
png(192).save(OUT / "icon-192.png")
png(512).save(OUT / "icon-512.png")
png(64).save(OUT / "favicon-64.png")

(OUT / "manifest.webmanifest").write_text(json.dumps({
    "name": "증시 뉴스", "short_name": "증시 뉴스", "start_url": "./", "display": "standalone",
    "background_color": "#ffffff", "theme_color": "#ffffff", "lang": "ko",
    "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"},
              {"src": "icon.svg", "sizes": "any", "type": "image/svg+xml"}],
}, ensure_ascii=False, indent=1), encoding="utf-8")
print("icons ok")
