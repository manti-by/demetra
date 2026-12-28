"""One-off timing of the app's font chain before and after self-hosting.

Run once during the CH-27 build, after ``bun run build``: it times the external
requests the app used to make (the Google Fonts stylesheet plus the latin
JetBrains Mono woff2 a browser actually fetches) and the same resources served
from the built ``react/dist`` through ``vite preview`` on loopback.
"""

import os
import re
import signal
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


FONT_CSS_URL = (
    "https://fonts.googleapis.com/css2"
    "?family=Cormorant+Garamond:ital,wght@0,400;0,600;1,400&family=JetBrains+Mono:wght@400;500&display=swap"
)
CHROME_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
PREVIEW_URL = "http://127.0.0.1:3000/"
PREVIEW_TIMEOUT = 30.0
REPETITIONS = 5

REPO_ROOT = Path(__file__).resolve().parents[3]
REACT_DIR = REPO_ROOT / "react"
DIST_ASSETS = REACT_DIR / "dist" / "assets"

BLOCK_RE = re.compile(r"/\*\s*(?P<subset>[A-Za-z-]+)\s*\*/\s*@font-face\s*\{(?P<body>[^}]+)\}")
LINK_RE = re.compile(r'<link[^>]+rel="stylesheet"[^>]+href="(?P<href>/assets/[^"]+\.css)"')
FONT_URL_RE = re.compile(r"url\((?P<href>/assets/jetbrains-mono-normal-latin-(?!ext-)[^)]+\.woff2)\)")


def timed_get(url: str) -> tuple[int, int, float]:
    """Fetch ``url`` on a fresh connection and time it.

    Args:
        url: The URL to request.

    Returns:
        tuple[int, int, float]: Status code, byte count and elapsed milliseconds.
    """
    request = urllib.request.Request(url, headers={"User-Agent": CHROME_USER_AGENT})
    start = time.perf_counter()
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
        elapsed = (time.perf_counter() - start) * 1000
        return response.status, len(payload), elapsed


def measure(url: str, repetitions: int = REPETITIONS) -> dict[str, float | int]:
    """Time ``url`` several times and return the median result.

    Args:
        url: The URL to request.
        repetitions: How many fresh requests to take.

    Returns:
        dict[str, float | int]: Status, bytes and median milliseconds.
    """
    status = 0
    size = 0
    timings: list[float] = []
    for _ in range(repetitions):
        status, size, elapsed = timed_get(url)
        timings.append(elapsed)
    return {"status": status, "bytes": size, "median_ms": round(statistics.median(timings), 2)}


def external_font_url(css: str) -> str:
    """Return the JetBrains Mono latin woff2 URL from the Google Fonts stylesheet.

    Args:
        css: The stylesheet body.

    Returns:
        str: The absolute woff2 URL.
    """
    for match in BLOCK_RE.finditer(css):
        body = match.group("body")
        if "'JetBrains Mono'" in body and match.group("subset") == "latin":
            return re.search(r"url\((https://fonts\.gstatic\.com/[^)]+)\)", body).group(1)
    raise SystemExit("no JetBrains Mono latin block in the Google Fonts stylesheet")


def local_font_url() -> str:
    """Return the built font path the app's CSS bundle references.

    Returns:
        str: The root-relative path of the JetBrains Mono latin woff2.
    """
    bundles = sorted(DIST_ASSETS.glob("index-*.css"))
    if not bundles:
        raise SystemExit("no built CSS bundle; run `bun run build` in react/ first")
    match = FONT_URL_RE.search(bundles[0].read_text())
    if match is None:
        raise SystemExit("no local JetBrains Mono latin font reference in the CSS bundle")
    return match.group("href")


def start_preview() -> subprocess.Popen:
    """Start ``vite preview`` over the built dist and wait for it to answer.

    Returns:
        subprocess.Popen: The preview process, in its own process group.
    """
    process = subprocess.Popen(
        ["bun", "run", "preview"],
        cwd=REACT_DIR,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + PREVIEW_TIMEOUT
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(PREVIEW_URL, timeout=2):
                return process
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.25)
    stop_preview(process)
    raise SystemExit("vite preview did not start")


def stop_preview(process: subprocess.Popen) -> None:
    """Stop the preview process group.

    Args:
        process: The process returned by ``start_preview``.
    """
    if process.poll() is not None:
        return
    os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


def main() -> None:
    """Time both asset chains and print the results."""
    css = urllib.request.urlopen(
        urllib.request.Request(FONT_CSS_URL, headers={"User-Agent": CHROME_USER_AGENT}), timeout=30
    ).read().decode("utf-8")
    external_woff2 = external_font_url(css=css)
    local_woff2 = local_font_url()
    local_css = LINK_RE.search((REACT_DIR / "dist" / "index.html").read_text()).group("href")

    preview = start_preview()
    try:
        rows = [
            ("external", "Google Fonts stylesheet", FONT_CSS_URL),
            ("external", "JetBrains Mono latin woff2", external_woff2),
            ("local", "index.html", PREVIEW_URL),
            ("local", "CSS bundle", f"{PREVIEW_URL.rstrip('/')}{local_css}"),
            ("local", "JetBrains Mono latin woff2", f"{PREVIEW_URL.rstrip('/')}{local_woff2}"),
        ]
        print(f"repetitions: {REPETITIONS}, median reported")
        for chain, label, url in rows:
            result = measure(url=url)
            print(
                f"{chain:8} {label:28} status={result['status']} bytes={result['bytes']:>7} "
                f"median_ms={result['median_ms']:>8} url={url}"
            )
    finally:
        stop_preview(preview)


if __name__ == "__main__":
    main()
