#!/usr/bin/env python3
"""Google Autocomplete probe: shows how people really phrase a search in one language.

It returns phrasings only, no search volume. Use it to pick the main keyword of a post and to
find the natural wording in each translation language before writing.

Usage
  python3 tools/keyword-suggest.py --lang en --country us "how to block apps on iphone" "screen time ignore limit"
  python3 tools/keyword-suggest.py --lang de --country de "apps sperren iphone"

The request goes through curl because the system Python on macOS often has no CA certificates.
"""
import argparse
import json
import subprocess
import time
import urllib.parse

ENDPOINT = "https://suggestqueries.google.com/complete/search?client=firefox&hl={lang}&gl={country}&q={query}"


def suggest(seed, lang, country):
    url = ENDPOINT.format(lang=lang, country=country, query=urllib.parse.quote(seed))
    raw = subprocess.run(["curl", "-s", "--max-time", "15", "-A", "Mozilla/5.0", url],
                         capture_output=True, timeout=25).stdout
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return json.loads(text)[1]


def main():
    parser = argparse.ArgumentParser(description="Google Autocomplete phrasings for seed keywords")
    parser.add_argument("--lang", default="en", help="interface language, for example en, de, fr, es, it, pl, uk")
    parser.add_argument("--country", default="us", help="country code, for example us, de, fr, mx, it, pl, ua")
    parser.add_argument("seeds", nargs="+", help="seed keywords")
    args = parser.parse_args()
    for seed in args.seeds:
        try:
            found = suggest(seed, args.lang, args.country)
        except (json.JSONDecodeError, IndexError, subprocess.TimeoutExpired) as exc:
            print(f"{seed} => no result ({exc})")
            continue
        print(f"{seed} => " + (" | ".join(found) if found else "(no suggestions)"))
        time.sleep(0.25)


if __name__ == "__main__":
    main()
