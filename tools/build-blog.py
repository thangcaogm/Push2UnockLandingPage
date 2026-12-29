#!/usr/bin/env python3
"""Static blog generator for the Push2Unlock landing page (standard library only).

Sources
  content/site.json                 site settings and the interface strings of every language
  content/blog/<key>/<lang>.html    one file per post per language; <key> is the English slug
  content/figures.json              app screens for posts: file, size, alt text and caption per language
  assets/og/<lang>/<key>.jpg        share picture per post (tools/og-images.py draws it; key "index" = blog index)
  seo/keyword-backlog.json          keyword backlog and publishing ledger (read by --status)

Post file format
  <!--meta
  { "title": "...", "description": "...", "date": "2026-12-28", "keyword": "...",
    "h1": "...", "slug": "...", "updated": "...",          (optional)
    "faq": [{"q": "...", "a": "..."}],                      (plain text)
    "sources": [{"title": "...", "url": "https://..."}],
    "related": ["<key>", "..."] }
  -->
  <p class="lead">Answer-first paragraph.</p>
  <h2>...</h2> ...
  <!--cta-->                                                (one mid-article call to action)
  <!--figure:<name>-->                                      (an app screen from content/figures.json)

  Tokens in the body: {{post:<key>}} = that post in the same language (English when there is
  no translation), {{blog}} = blog index, {{home}} = home page, {{appstore}} = App Store link.

Output (all generated, never edit by hand)
  blog/, <lang>/blog/, sitemap.xml, robots.txt, llms.txt

Usage
  python3 tools/build-blog.py            build and check; exit code 1 on any error
  python3 tools/build-blog.py --status   show the ledger: posts published today, next keywords
"""
import argparse
import datetime
import hashlib
import html
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"
POSTS_DIR = CONTENT / "blog"
BACKLOG = ROOT / "seo" / "keyword-backlog.json"
STATIC_PAGES = ["/", "/help.html", "/privacy.html", "/terms.html"]

META_RE = re.compile(r"\A\s*<!--meta\s*(\{.*?\})\s*-->", re.S)
TOKEN_RE = re.compile(r"\{\{(post|appstore|blog|home)(?::([a-z0-9-]+))?\}\}")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FIGURE_RE = re.compile(r"<!--figure:([a-z0-9-]+)-->")
CTA_MARK = "<!--cta-->"
OG_MANIFEST = CONTENT / "og-manifest.json"

errors = []
warnings = []


def esc(text):
    return html.escape(str(text), quote=True)


def fail(message):
    errors.append(message)


def warn(message):
    warnings.append(message)


# ---------- loading ----------

def load_site():
    site = json.loads((CONTENT / "site.json").read_text(encoding="utf-8"))
    site["base_url"] = site["base_url"].rstrip("/")
    site["figures"] = json.loads((CONTENT / "figures.json").read_text(encoding="utf-8"))
    return site


def load_posts(site):
    """Return {key: {lang: post}}. The folder name is the English slug and the translation key."""
    posts = {}
    for folder in sorted(p for p in POSTS_DIR.iterdir() if p.is_dir()):
        key = folder.name
        if not SLUG_RE.match(key):
            fail(f"{folder}: folder name must be a lowercase slug")
            continue
        for path in sorted(folder.glob("*.html")):
            lang = path.stem
            where = f"content/blog/{key}/{lang}.html"
            if lang not in site["languages"]:
                fail(f"{where}: language '{lang}' is not in content/site.json")
                continue
            raw = path.read_text(encoding="utf-8")
            match = META_RE.match(raw)
            if not match:
                fail(f"{where}: missing <!--meta {{...}} --> block at the top")
                continue
            try:
                meta = json.loads(match.group(1))
            except json.JSONDecodeError as exc:
                fail(f"{where}: meta block is not valid JSON ({exc})")
                continue
            post = dict(meta)
            post.update(key=key, lang=lang, where=where, body=raw[match.end():].strip())
            post["slug"] = meta.get("slug") or key
            post["h1"] = meta.get("h1") or meta.get("title", "")
            post["updated"] = meta.get("updated") or meta.get("date", "")
            post.setdefault("faq", [])
            post.setdefault("sources", [])
            post.setdefault("related", [])
            posts.setdefault(key, {})[lang] = post
    return posts


def validate(site, posts):
    default = site["default_lang"]
    seen_slugs = {}
    seen_titles = {}
    seen_campaigns = {}
    for key, versions in posts.items():
        # App Store campaign tokens are cut at 40 characters; two posts must not share one.
        for lang in versions:
            token = campaign_token(lang, key)
            if seen_campaigns.setdefault(token, key) != key:
                fail(f"content/blog/{key}: campaign token '{token}' is also used by {seen_campaigns[token]}; pick a shorter key")
        if default not in versions:
            fail(f"content/blog/{key}: the {default} version is required (it is the x-default page)")
        for lang, post in versions.items():
            where = post["where"]
            for field in ("title", "description", "date", "keyword"):
                if not post.get(field):
                    fail(f"{where}: '{field}' is required")
            for field in ("date", "updated"):
                try:
                    datetime.date.fromisoformat(post.get(field, ""))
                except ValueError:
                    fail(f"{where}: '{field}' must be YYYY-MM-DD")
            if not SLUG_RE.match(post["slug"]):
                fail(f"{where}: slug '{post['slug']}' must be lowercase letters, digits and hyphens")
            if seen_slugs.setdefault((lang, post["slug"]), where) != where:
                fail(f"{where}: slug '{post['slug']}' is already used in {lang}")
            if seen_titles.setdefault((lang, post.get("title")), where) != where:
                fail(f"{where}: title is already used by another {lang} post")
            if len(post.get("title", "")) > 65:
                warn(f"{where}: title is {len(post['title'])} characters (keep it under 60)")
            if not 70 <= len(post.get("description", "")) <= 165:
                warn(f"{where}: description is {len(post.get('description', ''))} characters (aim for 120-160)")
            if not post["body"]:
                fail(f"{where}: body is empty")
            if 'class="lead"' not in post["body"]:
                warn(f"{where}: no <p class=\"lead\"> answer-first paragraph")
            if post["body"].count(CTA_MARK) != 1:
                warn(f"{where}: expected exactly one {CTA_MARK} marker")
            figures = FIGURE_RE.findall(post["body"])
            if not figures:
                warn(f"{where}: no <!--figure:name--> picture")
            for name in figures:
                if lang not in site["figures"].get(name, {}).get("text", {}):
                    fail(f"{where}: figure '{name}' has no {lang} text in content/figures.json")
            if re.search(r"<h1[\s>]", post["body"]):
                fail(f"{where}: the body must not contain an <h1> (the generator writes it)")
            for item in post["faq"]:
                if not (isinstance(item, dict) and item.get("q") and item.get("a")):
                    fail(f"{where}: every faq item needs 'q' and 'a'")
            for item in post["sources"]:
                if not (isinstance(item, dict) and item.get("title") and str(item.get("url", "")).startswith("https://")):
                    fail(f"{where}: every source needs 'title' and an https 'url'")
            for rel in post["related"]:
                if rel not in posts:
                    fail(f"{where}: related post '{rel}' does not exist")
                if rel == key:
                    fail(f"{where}: a post cannot list itself as related")
            whole = json.dumps(post, ensure_ascii=False)
            if re.search(r"(?i)\d+[- ]day free trial|no free trial", whole):
                fail(f"{where}: the trial changes often; say nothing about a trial, with or without one")
            if "replock" in whole.lower():
                fail(f"{where}: the code name must never appear; write Push2Unlock")
            if lang == default:
                # The app has no free tier. Only "free trial" is allowed; a writer must check each hit.
                for hit in re.finditer(r"(?i)\bfree\b(?!\s+trial)(?!-)", whole):
                    start = max(0, hit.start() - 40)
                    warn(f"{where}: check the word 'free' near: ...{whole[start:hit.end() + 20]}...")


# ---------- URLs ----------

def lang_prefix(site, lang):
    return "" if lang == site["default_lang"] else f"/{lang}"


def blog_path(site, lang):
    return f"{lang_prefix(site, lang)}/blog/"


def post_path(site, post):
    return f"{blog_path(site, post['lang'])}{post['slug']}/"


def absolute(site, path):
    return site["base_url"] + path


def campaign_token(lang, name):
    """Campaign name shown in App Store Connect, for example blog_en_screen-time-ignore-limit."""
    return f"blog_{lang}_{name}"[:40]


def appstore_url(site, campaign):
    """App Store link. A campaign token is added only when the provider token is configured."""
    url = site["app_store_url"]
    provider = site.get("campaign_provider_token")
    if provider:
        url += f"?pt={provider}&ct={campaign}&mt=8"
    return url


def resolve_tokens(site, posts, post, text):
    def swap(match):
        kind, arg = match.group(1), match.group(2)
        if kind == "post":
            target = posts.get(arg or "")
            if not target:
                fail(f"{post['where']}: {{{{post:{arg}}}}} points to a post that does not exist")
                return "#"
            return post_path(site, target.get(post["lang"]) or target[site["default_lang"]])
        if kind == "blog":
            return blog_path(site, post["lang"])
        if kind == "home":
            return "/"
        return esc(appstore_url(site, campaign_token(post["lang"], post["key"])))

    out = TOKEN_RE.sub(swap, text)
    if "{{" in out:
        fail(f"{post['where']}: unknown token near '{out[out.index('{{'):][:40]}'")
    return out


# ---------- HTML pieces ----------

def json_ld(data):
    text = json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")
    return f'<script type="application/ld+json">\n{text}\n</script>'


def alternate_links(site, alternates):
    lines = [
        f'<link rel="alternate" hreflang="{esc(site["languages"][lang]["hreflang"])}" href="{esc(absolute(site, path))}" />'
        for lang, path in alternates.items()
    ]
    default = alternates.get(site["default_lang"])
    if default:
        lines.append(f'<link rel="alternate" hreflang="x-default" href="{esc(absolute(site, default))}" />')
    return "\n  ".join(lines)


def og_path(lang, name):
    return f"/assets/og/{lang}/{name}.jpg"


def og_cards(site, posts):
    """Share pictures the site needs: {path: {lang, title, image}}. Read by tools/og-images.py too."""
    cards = {}
    default_image = site["figures"]["pushup"]["src"]
    # index.html is written by hand and points to this file.
    cards["/assets/og/home.jpg"] = {
        "lang": site["default_lang"], "title": "Do push-ups to unlock your apps", "image": default_image}
    for lang in site["languages"]:
        if any(lang in versions for versions in posts.values()):
            cards[og_path(lang, "index")] = {
                "lang": lang, "title": site["languages"][lang]["strings"]["blog_h1"], "image": default_image}
    for key, versions in posts.items():
        for lang, post in versions.items():
            # The first phone screen of the post, so the picture matches the article.
            names = [n for n in FIGURE_RE.findall(post["body"]) if site["figures"].get(n, {}).get("shape") == "phone"]
            image = site["figures"][names[0]]["src"] if names else default_image
            cards[og_path(lang, key)] = {"lang": lang, "title": post["title"], "image": image}
    return cards


def card_hash(card):
    return hashlib.sha256(json.dumps(card, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def check_og_images(site, posts):
    """A missing or outdated share picture stops the build."""
    manifest = json.loads(OG_MANIFEST.read_text(encoding="utf-8")) if OG_MANIFEST.exists() else {}
    stale = [path for path, card in og_cards(site, posts).items()
             if manifest.get(path) != card_hash(card) or not (ROOT / path.lstrip("/")).exists()]
    if stale:
        fail(f"{len(stale)} share picture(s) missing or outdated, first {stale[0]}: run python3 tools/og-images.py")


def figure_html(site, lang, name):
    figure = site["figures"][name]
    text = figure["text"][lang]
    return (f'<figure class="shot shot-{esc(figure["shape"])}">'
            f'<img src="{esc(figure["src"])}" alt="{esc(text["alt"])}" width="{figure["width"]}" '
            f'height="{figure["height"]}" loading="lazy" decoding="async" />'
            f'<figcaption>{esc(text["caption"])}</figcaption></figure>')


def cta_box(site, strings, campaign):
    return f"""<aside class="cta-box">
        <img src="/assets/favicon.png" alt="" width="56" height="56" loading="lazy" />
        <div>
          <strong>{esc(strings['cta_title'])}</strong>
          <p>{esc(strings['cta_text'])}</p>
        </div>
        <a class="btn btn-sm" href="{esc(appstore_url(site, campaign))}">{esc(strings['cta_button'])}</a>
      </aside>"""


def page(site, lang, *, title, description, path, alternates, main, schemas, og_type, campaign, og_image):
    strings = site["languages"][lang]["strings"]
    store = esc(appstore_url(site, campaign))
    blog = blog_path(site, lang)
    schema_html = "\n  ".join(json_ld(item) for item in schemas)
    return f"""<!DOCTYPE html>
<html lang="{esc(site['languages'][lang]['hreflang'])}">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(description)}" />
  <link rel="canonical" href="{esc(absolute(site, path))}" />
  {alternate_links(site, alternates)}
  <meta property="og:title" content="{esc(title)}" />
  <meta property="og:description" content="{esc(description)}" />
  <meta property="og:type" content="{og_type}" />
  <meta property="og:url" content="{esc(absolute(site, path))}" />
  <meta property="og:image" content="{esc(absolute(site, og_image))}" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta property="og:image:alt" content="{esc(title)}" />
  <meta property="og:site_name" content="Push2Unlock" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="robots" content="max-image-preview:large" />
  <meta name="apple-itunes-app" content="app-id={esc(site['app_id'])}" />
  <link rel="icon" type="image/png" href="/assets/favicon.png" />
  <link rel="apple-touch-icon" href="/assets/favicon.png" />
  <link rel="stylesheet" href="/styles.css" />
  {schema_html}
</head>
<body>

  <nav class="nav">
    <div class="wrap">
      <a href="/" class="brand"><img class="mark" src="/assets/logo.png" alt="Push2Unlock" />Push2Unlock</a>
      <div class="nav-links">
        <a href="/">{esc(strings['nav_home'])}</a>
        <a href="{blog}">{esc(strings['nav_blog'])}</a>
        <a href="/help.html">{esc(strings['nav_help'])}</a>
        <a href="{store}" class="btn btn-sm">{esc(strings['nav_get_app'])}</a>
      </div>
    </div>
  </nav>

  <main class="legal post">
    <div class="wrap">
      {main}
    </div>
  </main>

  <section class="post-end">
    <div class="wrap">
      <div class="band">
        <h2>{esc(strings['end_title'])}</h2>
        <p>{esc(strings['end_text'])}</p>
        <div class="cta-row" style="margin-top:28px;">
          <a href="{store}" class="btn">{esc(strings['cta_button'])}</a>
        </div>
        <p class="note">{esc(strings['cta_note'])}</p>
      </div>
    </div>
  </section>

  <footer class="footer">
    <div class="wrap">
      <div>
        <a href="/" class="brand"><img class="mark" src="/assets/logo.png" alt="Push2Unlock" />Push2Unlock</a>
        <p>{esc(strings['footer_tagline'])}</p>
      </div>
      <div class="footer-links">
        <div class="footer-col">
          <h4>{esc(strings['footer_product'])}</h4>
          <a href="/#features">{esc(strings['features'])}</a>
          <a href="/#how">{esc(strings['how'])}</a>
          <a href="/#pricing">{esc(strings['pricing'])}</a>
          <a href="{blog}">{esc(strings['nav_blog'])}</a>
        </div>
        <div class="footer-col">
          <h4>{esc(strings['footer_legal'])}</h4>
          <a href="/privacy.html">{esc(strings['privacy'])}</a>
          <a href="/terms.html">{esc(strings['terms'])}</a>
        </div>
        <div class="footer-col">
          <h4>{esc(strings['footer_support'])}</h4>
          <a href="/help.html">{esc(strings['help'])}</a>
          <a href="mailto:victor@xboostapp.io">{esc(strings['contact'])}</a>
        </div>
      </div>
    </div>
    <div class="wrap">
      <p class="copyright">© 2026 Xboost. Push2Unlock and all related marks are trademarks of Xboost. All rights reserved.</p>
    </div>
  </footer>

</body>
</html>
"""


def organization(site):
    return {"@type": "Organization", "name": "Push2Unlock", "url": absolute(site, "/"),
            "logo": absolute(site, "/assets/appicon.png")}


def render_post(site, posts, post):
    lang = post["lang"]
    strings = site["languages"][lang]["strings"]
    path = post_path(site, post)
    campaign = campaign_token(lang, post["key"])
    versions = posts[post["key"]]
    alternates = {code: post_path(site, versions[code]) for code in site["languages"] if code in versions}

    body = resolve_tokens(site, posts, post, post["body"])
    body = body.replace(CTA_MARK, cta_box(site, strings, campaign))
    body = FIGURE_RE.sub(lambda match: figure_html(site, lang, match.group(1)), body)

    parts = [
        f'<p class="crumbs"><a href="/">{esc(strings["nav_home"])}</a> / '
        f'<a href="{blog_path(site, lang)}">{esc(strings["nav_blog"])}</a></p>',
        f"<h1>{esc(post['h1'])}</h1>",
        f'<p class="updated">{esc(strings["updated"])} <time datetime="{esc(post["updated"])}">{esc(post["updated"])}</time></p>',
        body,
    ]

    related = [posts[key].get(lang) or posts[key][site["default_lang"]] for key in post["related"] if key in posts]
    if related:
        items = "\n".join(f'<li><a href="{post_path(site, item)}">{esc(item["h1"])}</a></li>' for item in related)
        parts.append(f'<h2>{esc(strings["related"])}</h2>\n<ul class="related">\n{items}\n</ul>')

    if post["sources"]:
        items = "\n".join(
            f'<li><a href="{esc(src["url"])}" rel="noopener" target="_blank">{esc(src["title"])}</a></li>'
            for src in post["sources"])
        parts.append(f'<h2>{esc(strings["sources"])}</h2>\n<ul class="sources">\n{items}\n</ul>')

    if post["faq"]:
        items = "\n".join(
            f'<details><summary>{esc(item["q"])}</summary><div class="body"><p>{esc(item["a"])}</p></div></details>'
            for item in post["faq"])
        parts.append(f'<h2>{esc(strings["faq"])}</h2>\n<div class="faq">\n{items}\n</div>')

    others = [code for code in alternates if code != lang]
    if others:
        links = " · ".join(
            f'<a href="{alternates[code]}" hreflang="{esc(site["languages"][code]["hreflang"])}">{esc(site["languages"][code]["name"])}</a>'
            for code in others)
        parts.append(f'<p class="lang-switch">{esc(strings["languages_label"])}: {links}</p>')

    schemas = [
        {"@context": "https://schema.org", "@type": "Article", "headline": post["h1"],
         "description": post["description"], "inLanguage": site["languages"][lang]["hreflang"],
         "datePublished": post["date"], "dateModified": post["updated"],
         "mainEntityOfPage": absolute(site, path), "image": absolute(site, og_path(lang, post["key"])),
         "author": organization(site), "publisher": organization(site)},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": strings["nav_home"], "item": absolute(site, "/")},
            {"@type": "ListItem", "position": 2, "name": strings["nav_blog"], "item": absolute(site, blog_path(site, lang))},
            {"@type": "ListItem", "position": 3, "name": post["h1"], "item": absolute(site, path)}]},
    ]
    if post["faq"]:
        schemas.append({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": item["q"],
             "acceptedAnswer": {"@type": "Answer", "text": item["a"]}} for item in post["faq"]]})

    return path, page(site, lang, title=post["title"], description=post["description"], path=path,
                      alternates=alternates, main="\n\n      ".join(parts), schemas=schemas,
                      og_type="article", campaign=campaign, og_image=og_path(lang, post["key"]))


def render_index(site, posts, lang):
    strings = site["languages"][lang]["strings"]
    path = blog_path(site, lang)
    listed = sorted((versions[lang] for versions in posts.values() if lang in versions),
                    key=lambda item: (item["date"], item["key"]), reverse=True)
    alternates = {code: blog_path(site, code) for code in site["languages"]
                  if any(code in versions for versions in posts.values())}
    cards = "\n".join(
        f"""<a class="post-card" href="{post_path(site, item)}">
          <h2>{esc(item['h1'])}</h2>
          <p>{esc(item['description'])}</p>
          <span>{esc(strings['read_guide'])} →</span>
        </a>""" for item in listed)
    main = f"""<p class="crumbs"><a href="/">{esc(strings['nav_home'])}</a> / {esc(strings['nav_blog'])}</p>
      <h1>{esc(strings['blog_h1'])}</h1>
      <p class="lead">{esc(strings['blog_lead'])}</p>
      <div class="post-list">
        {cards}
      </div>"""
    schemas = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": strings["blog_title"],
                "description": strings["blog_description"], "url": absolute(site, path),
                "inLanguage": site["languages"][lang]["hreflang"], "publisher": organization(site),
                "mainEntity": {"@type": "ItemList", "itemListElement": [
                    {"@type": "ListItem", "position": pos, "url": absolute(site, post_path(site, item)),
                     "name": item["h1"]} for pos, item in enumerate(listed, 1)]}}]
    return path, listed, page(site, lang, title=strings["blog_title"], description=strings["blog_description"],
                              path=path, alternates=alternates, main=main, schemas=schemas,
                              og_type="website", campaign=campaign_token(lang, "index"),
                              og_image=og_path(lang, "index"))


# ---------- site files ----------

def sitemap(site, entries):
    """entries: list of (path, lastmod or None, {lang: path})."""
    rows = []
    for path, lastmod, alternates in entries:
        lines = [f"    <loc>{esc(absolute(site, path))}</loc>"]
        if lastmod:
            lines.append(f"    <lastmod>{lastmod}</lastmod>")
        for lang, alt in alternates.items():
            lines.append(f'    <xhtml:link rel="alternate" hreflang="{esc(site["languages"][lang]["hreflang"])}" href="{esc(absolute(site, alt))}"/>')
        default = alternates.get(site["default_lang"])
        if default:
            lines.append(f'    <xhtml:link rel="alternate" hreflang="x-default" href="{esc(absolute(site, default))}"/>')
        rows.append("  <url>\n" + "\n".join(lines) + "\n  </url>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
            + "\n".join(rows) + "\n</urlset>\n")


def llms_txt(site, posts):
    default = site["default_lang"]
    lines = ["# Push2Unlock", "", f"> {site['llms_summary']}", "",
             "## Core pages", "",
             f"- [Push2Unlock]({absolute(site, '/')}): what the app does, how it works, privacy and pricing",
             f"- [Help & Support]({absolute(site, '/help.html')}): setup, permissions, rep counting, subscriptions",
             f"- [Privacy Policy]({absolute(site, '/privacy.html')})",
             f"- [Terms of Service]({absolute(site, '/terms.html')})", "",
             "## Guides", ""]
    english = sorted((v[default] for v in posts.values() if default in v), key=lambda item: item["date"], reverse=True)
    for item in english:
        lines.append(f"- [{item['h1']}]({absolute(site, post_path(site, item))}): {item['description']}")
    lines += ["", "## Optional", ""]
    for lang in site["languages"]:
        if lang == default:
            continue
        for versions in posts.values():
            if lang in versions:
                item = versions[lang]
                lines.append(f"- [{item['h1']}]({absolute(site, post_path(site, item))}) ({lang})")
    return "\n".join(lines) + "\n"


# ---------- checks on the generated site ----------

def check_output(site, written):
    """Every root-relative link must exist, every JSON-LD block must parse, titles must be unique."""
    titles = {}
    for path, text in written.items():
        for target in re.findall(r'(?:href|src)="(/[^"#?]*)', text):
            file = ROOT / target.lstrip("/")
            if target.endswith("/"):
                file = file / "index.html"
            if not file.exists() and target not in written:
                fail(f"{path}: link target {target} does not exist")
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
            try:
                json.loads(block)
            except json.JSONDecodeError as exc:
                fail(f"{path}: JSON-LD does not parse ({exc})")
        title = re.search(r"<title>(.*?)</title>", text, re.S).group(1)
        if titles.setdefault(title, path) != path:
            fail(f"{path}: <title> duplicates {titles[title]}")
        canonical = re.search(r'<link rel="canonical" href="([^"]+)"', text).group(1)
        if canonical != absolute(site, path):
            fail(f"{path}: canonical is {canonical}")
        # hreflang must be reciprocal: every alternate page must list this page back.
        for alt in re.findall(r'<link rel="alternate" hreflang="[^"]+" href="([^"]+)"', text):
            alt_path = alt[len(site["base_url"]):]
            if alt_path not in written:
                fail(f"{path}: hreflang target {alt_path} was not generated")
            elif absolute(site, path) not in written[alt_path]:
                fail(f"{path}: hreflang target {alt_path} does not link back")


# ---------- commands ----------

def build():
    site = load_site()
    posts = load_posts(site)
    validate(site, posts)
    if not errors:
        check_og_images(site, posts)
    if errors:
        return report()

    written = {}
    entries = [(path, None, {}) for path in STATIC_PAGES]
    for lang in site["languages"]:
        if not any(lang in versions for versions in posts.values()):
            continue
        path, listed, text = render_index(site, posts, lang)
        written[path] = text
        index_alternates = {code: blog_path(site, code) for code in site["languages"]
                            if any(code in versions for versions in posts.values())}
        entries.append((path, max(item["updated"] for item in listed), index_alternates))
    for key, versions in posts.items():
        alternates = {code: post_path(site, versions[code]) for code in site["languages"] if code in versions}
        for lang, post in versions.items():
            path, text = render_post(site, posts, post)
            written[path] = text
            entries.append((path, post["updated"], alternates))
    if errors:
        return report()

    # Only generated folders are removed: blog/ and <lang>/blog/.
    for lang in site["languages"]:
        target = ROOT / blog_path(site, lang).strip("/")
        if target.exists():
            shutil.rmtree(target)
    for path, text in written.items():
        out = ROOT / path.strip("/") / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    (ROOT / "sitemap.xml").write_text(sitemap(site, entries), encoding="utf-8")
    (ROOT / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {absolute(site, '/sitemap.xml')}\n", encoding="utf-8")
    (ROOT / "llms.txt").write_text(llms_txt(site, posts), encoding="utf-8")

    check_output(site, written)
    per_lang = {lang: sum(1 for v in posts.values() if lang in v) for lang in site["languages"]}
    print(f"built {len(written)} pages: " + ", ".join(f"{lang} {count}" for lang, count in per_lang.items()))
    return report()


def report():
    for message in warnings:
        print(f"warning: {message}")
    for message in errors:
        print(f"ERROR: {message}", file=sys.stderr)
    if errors:
        print(f"{len(errors)} error(s); nothing is safe to publish", file=sys.stderr)
        return 1
    return 0


def status():
    """One post per day: show what the ledger says before anyone writes a new post."""
    data = json.loads(BACKLOG.read_text(encoding="utf-8"))
    today = datetime.date.today().isoformat()
    published = [item for item in data["items"] if item["status"] == "published"]
    todo = sorted((item for item in data["items"] if item["status"] == "todo"), key=lambda item: item["priority"])
    today_posts = [item for item in published if item.get("date") == today]
    print(f"today {today}: {len(today_posts)} post(s) published" +
          (" -> do NOT write another one today" if today_posts else " -> one post is due"))
    for item in today_posts:
        print(f"  published today: {item['id']}")
    held = [item for item in data["items"] if item["status"] == "hold"]
    print(f"published {len(published)}, todo {len(todo)}, on hold {len(held)}")
    print("next keywords:")
    for item in todo[:5]:
        print(f"  P{item['priority']} {item['id']}: {item['keyword']} [{item['group']}]")
    known = {p.name for p in POSTS_DIR.iterdir() if p.is_dir()}
    for item in published:
        if item["id"] not in known:
            print(f"  ledger says published but content/blog/{item['id']} is missing")
    for key in sorted(known - {item["id"] for item in data["items"]}):
        print(f"  content/blog/{key} has no ledger item")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the Push2Unlock blog")
    parser.add_argument("--status", action="store_true", help="show the publishing ledger and stop")
    args = parser.parse_args()
    sys.exit(status() if args.status else build())
