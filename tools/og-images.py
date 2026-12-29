#!/usr/bin/env python3
"""Draw the 1200x630 share pictures of the blog (assets/og/<lang>/<key>.jpg).

Needs Google Chrome and Pillow. Draws only missing or changed pictures; --all draws every one.
The list of pictures and the change check live in build-blog.py, so both tools always agree.

  python3 tools/og-images.py && python3 tools/build-blog.py
"""
import argparse
import html
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.dont_write_bytecode = True  # importing build-blog.py must not leave a cache folder

ROOT = Path(__file__).resolve().parent.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
WIDTH, HEIGHT = 1200, 630
BATCH = 12  # cards per screenshot; Chrome cannot capture pages taller than 16384 px

STYLE = """
* { margin: 0; box-sizing: border-box; }
body { width: 1200px; background: #0C0C0E; color: #F3F4F2; font-family: ui-rounded, "SF Pro Rounded", -apple-system, sans-serif; }
.card { position: relative; width: 1200px; height: 630px; overflow: hidden;
        background: radial-gradient(620px 620px at 960px 300px, rgba(198,244,50,.20), transparent), #0C0C0E; }
.brand { position: absolute; left: 72px; top: 60px; display: flex; align-items: center; gap: 18px; font-size: 34px; font-weight: 800; }
.brand img { width: 60px; height: 60px; border-radius: 16px; }
.title { position: absolute; left: 72px; top: 160px; width: 690px; height: 330px; display: flex; align-items: center; }
.title h1 { font-weight: 900; line-height: 1.1; letter-spacing: -.02em; text-wrap: balance; }
.url { position: absolute; left: 72px; bottom: 56px; color: #C6F432; font-size: 28px; font-weight: 700; }
.phone { position: absolute; left: 830px; top: 56px; width: 300px; padding: 10px; border-radius: 48px; background: #050506; border: 1px solid #2A2F36; }
.phone img { display: block; width: 100%; border-radius: 38px; }
"""
# Start large and shrink until the title fits its box.
FIT = """
for (const h of document.querySelectorAll('h1')) {
  let size = 76;
  h.style.fontSize = size + 'px';
  while ((h.offsetHeight > 330 || h.scrollWidth > 690) && size > 30) h.style.fontSize = (size -= 2) + 'px';
}
"""


def load_builder():
    spec = importlib.util.spec_from_file_location("build_blog", ROOT / "tools" / "build-blog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def card_html(card):
    # Keep words such as "4-Step" on one line.
    title = re.sub(r"\S+-\S+", r'<span style="white-space:nowrap">\g<0></span>', html.escape(card["title"]))
    return (f'<div class="card" lang="{card["lang"]}"><div class="brand"><img src="{ROOT.as_uri()}/assets/logo.png">Push2Unlock</div>'
            f'<div class="title"><h1>{title}</h1></div>'
            f'<div class="url">push2unlock.xboostapp.io</div>'
            f'<div class="phone"><img src="{ROOT.as_uri()}{card["image"]}"></div></div>')


def draw(cards, folder):
    source, shot = Path(folder) / "cards.html", Path(folder) / "cards.png"
    source.write_text(f'<!DOCTYPE html><meta charset="utf-8"><style>{STYLE}</style>'
                      + "".join(card_html(card) for card in cards.values()) + f"<script>{FIT}</script>", encoding="utf-8")
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
                    "--force-device-scale-factor=1", f"--user-data-dir={folder}/profile", f"--screenshot={shot}",
                    f"--window-size={WIDTH},{HEIGHT * len(cards)}", "--virtual-time-budget=4000", source.as_uri()],
                   check=True, capture_output=True, timeout=90)
    sheet = Image.open(shot).convert("RGB")
    if sheet.size != (WIDTH, HEIGHT * len(cards)):
        sys.exit(f"unexpected screenshot size {sheet.size}")
    for number, path in enumerate(cards):
        out = ROOT / path.lstrip("/")
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.crop((0, HEIGHT * number, WIDTH, HEIGHT * (number + 1))).save(out, quality=84, optimize=True, progressive=True)


def main():
    parser = argparse.ArgumentParser(description="Draw the blog share pictures")
    parser.add_argument("--all", action="store_true", help="draw every picture again")
    args = parser.parse_args()
    blog = load_builder()
    site = blog.load_site()
    posts = blog.load_posts(site)
    blog.validate(site, posts)
    if blog.errors:
        return blog.report()
    cards = blog.og_cards(site, posts)
    manifest = json.loads(blog.OG_MANIFEST.read_text(encoding="utf-8")) if blog.OG_MANIFEST.exists() else {}
    todo = [path for path, card in cards.items()
            if args.all or manifest.get(path) != blog.card_hash(card) or not (ROOT / path.lstrip("/")).exists()]
    for start in range(0, len(todo), BATCH):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            draw({path: cards[path] for path in todo[start:start + BATCH]}, folder)
    result = {path: blog.card_hash(card) for path, card in sorted(cards.items())}
    blog.OG_MANIFEST.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"drew {len(todo)} of {len(cards)} share pictures")
    return 0


if __name__ == "__main__":
    sys.exit(main())
