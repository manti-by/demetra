"""Vendor the Google Fonts used by the React app into the repo.

One-off script, run during the CH-27 build: it fetches the stylesheet the app
used to link from ``fonts.googleapis.com``, downloads every woff2 it references
into ``react/src/assets/fonts/`` and writes ``react/src/fonts.css`` with the
``src`` URLs rewritten to those local files.
"""

import re
import urllib.request
from pathlib import Path


FONT_CSS_URL = (
    "https://fonts.googleapis.com/css2"
    "?family=Cormorant+Garamond:ital,wght@0,400;0,600;1,400&family=JetBrains+Mono:wght@400;500&display=swap"
)
FONT_MIME = "font/woff2"
CHROME_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
EXPECTED_FONTS = 16

REPO_ROOT = Path(__file__).resolve().parents[3]
FONTS_DIR = REPO_ROOT / "react" / "src" / "assets" / "fonts"
FONTS_CSS = REPO_ROOT / "react" / "src" / "fonts.css"

BLOCK_RE = re.compile(r"(?:/\*\s*(?P<subset>[A-Za-z-]+)\s*\*/\s*)?@font-face\s*\{(?P<body>[^}]+)\}")
FAMILY_RE = re.compile(r"font-family:\s*'([^']+)'")
STYLE_RE = re.compile(r"font-style:\s*([A-Za-z]+)")
SRC_URL_RE = re.compile(r"url\((https://fonts\.gstatic\.com/[^)]+)\)")
ANY_URL_RE = re.compile(r"url\(([^)]+)\)")

CSS_HEADER = (
    "/* Vendored from Google Fonts by wiki/audits/2026-12-24-local-first-assets/fetch_fonts.py.\n"
    "   Source: {source}\n"
    "   Licences: Cormorant Garamond and JetBrains Mono are SIL Open Font License 1.1. */\n"
)


def fetch_text(url: str) -> str:
    """Return the body of ``url`` as UTF-8 text using a browser user agent.

    Args:
        url: The URL to fetch.

    Returns:
        str: The decoded response body.
    """
    request = urllib.request.Request(url, headers={"User-Agent": CHROME_USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def fetch_bytes(url: str) -> bytes:
    """Return the raw body of ``url``.

    Args:
        url: The URL to fetch.

    Returns:
        bytes: The response body.
    """
    request = urllib.request.Request(url, headers={"User-Agent": CHROME_USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def font_filename(family: str, style: str, subset: str, url: str, taken: dict[str, str]) -> str:
    """Return the repo file name for one woff2 file.

    Args:
        family: The ``font-family`` value from the block.
        style: The ``font-style`` value from the block.
        subset: The subset comment preceding the block, empty when absent.
        url: The Google Fonts URL of the file.
        taken: Mapping of already assigned file names to their source URLs.

    Returns:
        str: The file name under ``react/src/assets/fonts/``.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", family.lower()).strip("-")
    name = f"{slug}-{style}-{subset}.woff2" if subset else Path(url).name
    existing = taken.get(name)
    if existing is not None and existing != url:
        raise SystemExit(f"{name} is claimed by two different font files")
    taken[name] = url
    return name


def main() -> None:
    """Download the fonts and write the local stylesheet."""
    css = fetch_text(url=FONT_CSS_URL)
    taken: dict[str, str] = {}
    downloads: dict[str, str] = {}
    for match in BLOCK_RE.finditer(css):
        body = match.group("body")
        family_match = FAMILY_RE.search(body)
        style_match = STYLE_RE.search(body)
        url_match = SRC_URL_RE.search(body)
        if family_match is None or style_match is None or url_match is None:
            raise SystemExit(f"unexpected @font-face block: {body}")
        url = url_match.group(1)
        name = font_filename(
            family=family_match.group(1),
            style=style_match.group(1),
            subset=match.group("subset") or "",
            url=url,
            taken=taken,
        )
        downloads[url] = name

    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    total_bytes = 0
    for url, name in sorted(downloads.items()):
        payload = fetch_bytes(url=url)
        (FONTS_DIR / name).write_bytes(payload)
        total_bytes += len(payload)

    if len(downloads) != EXPECTED_FONTS:
        raise SystemExit(f"expected {EXPECTED_FONTS} font files, downloaded {len(downloads)}")

    local_css = css
    for url, name in downloads.items():
        local_css = local_css.replace(url, f"./assets/fonts/{name}")

    header = CSS_HEADER.format(source=FONT_CSS_URL)
    FONTS_CSS.write_text(header + local_css)

    missing = [
        reference for reference in ANY_URL_RE.findall(FONTS_CSS.read_text()) if not (FONTS_DIR / Path(reference).name).is_file()
    ]
    if missing:
        raise SystemExit(f"unresolved font references: {missing}")

    print(f"downloaded {len(downloads)} fonts ({total_bytes} bytes) into {FONTS_DIR}")
    print(f"wrote {FONTS_CSS}")


if __name__ == "__main__":
    main()
