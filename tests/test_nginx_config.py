import re
from pathlib import Path


CONFIGS_DIR = Path(__file__).resolve().parents[1] / "configs"
NGINX_CONF = CONFIGS_DIR / "nginx.conf"
THEME_CSS = CONFIGS_DIR / "rq-theme.css"
REACT_DIR = Path(__file__).resolve().parents[1] / "react"
PUBLIC_DIR = REACT_DIR / "public"
SRC_DIR = REACT_DIR / "src"
DIST_DIR = REACT_DIR / "dist"
CSS_URL_RE = re.compile(r"""url\(\s*(?:(["'])(.*?)\1|([^)]*?))\s*\)""", re.I | re.S)


def _location_block(header: str) -> str:
    """Return the body of the nginx location block that starts with `header`."""
    text = NGINX_CONF.read_text()
    start = text.index(header)
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"unterminated block: {header}")


def _location_blocks() -> list[tuple[str, str, str]]:
    """Return ``(spec, header, body)`` for every location block in nginx.conf."""
    text = NGINX_CONF.read_text()
    blocks: list[tuple[str, str, str]] = []
    for match in re.finditer(r"(?m)^[ \t]*(location\s+([^{\n]+?)\s*\{)", text):
        header = match.group(1).strip()
        spec = match.group(2).strip()
        start = match.start(1)
        depth = 0
        for index in range(match.end(1) - 1, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append((spec, header, text[start : index + 1]))
                    break
    return blocks


def _location_kind(spec: str) -> str:
    if spec.startswith("="):
        return "exact"
    if spec.startswith("^~"):
        return "prefix_noregex"
    if spec.startswith("~*"):
        return "regex_i"
    if spec.startswith("~"):
        return "regex"
    return "prefix"


def _location_pattern(spec: str, kind: str) -> str:
    if kind == "exact":
        return spec[1:].strip()
    if kind == "prefix_noregex":
        return spec[2:].strip()
    if kind == "regex_i":
        return spec[3:].strip()
    if kind == "regex":
        return spec[2:].strip()
    return spec.strip()


def _select_location(path: str) -> str | None:
    blocks = _location_blocks()
    parsed = [(spec, body, _location_kind(spec)) for spec, _, body in blocks]

    for spec, body, kind in parsed:
        if kind == "exact" and path == _location_pattern(spec, kind):
            return body

    prefixes = [
        (len(_location_pattern(spec, kind)), spec, body, kind)
        for spec, body, kind in parsed
        if kind in {"prefix", "prefix_noregex"} and path.startswith(_location_pattern(spec, kind))
    ]
    longest = max(prefixes, key=lambda item: item[0]) if prefixes else None
    if longest is not None and longest[3] == "prefix_noregex":
        return longest[2]

    for spec, body, kind in parsed:
        if kind not in {"regex", "regex_i"}:
            continue
        flags = re.I if kind == "regex_i" else 0
        if re.search(_location_pattern(spec, kind), path, flags):
            return body

    if longest is not None:
        return longest[2]
    return None


def _has_long_lived_cache(block: str) -> bool:
    expires = re.search(r"\bexpires\s+([^;]+);", block)
    if expires is not None:
        value = expires.group(1).strip().lower()
        if value == "max":
            return True
        if value not in {"off", "epoch"}:
            amount = re.fullmatch(r"(\d+)[smhdwMy]?", value)
            if amount is not None and int(amount.group(1)) > 0:
                return True
    for directive in re.findall(r"""Cache-Control\s+['"]?([^;\n'"]+)""", block, re.I):
        for amount in re.finditer(r"max-age=(\d+)", directive, re.I):
            if int(amount.group(1)) >= 30 * 24 * 3600:
                return True
    return False


def _asset_extensions() -> set[str]:
    suffixes: set[str] = set()
    for path in PUBLIC_DIR.rglob("*"):
        if path.is_file() and path.suffix:
            suffixes.add(path.suffix.lstrip(".").lower())
    css_files = [*SRC_DIR.rglob("*.css")]
    for css_path in css_files:
        if "node_modules" in css_path.parts or "dist" in css_path.parts:
            continue
        css = css_path.read_text(encoding="utf-8")
        for match in CSS_URL_RE.finditer(css):
            value = match.group(2) if match.group(2) is not None else match.group(3)
            value = value.strip()
            if not value or value.lower().startswith(("data:", "local(", "#", "http://", "https://", "//")):
                continue
            path_part = value.split("#", 1)[0].split("?", 1)[0].strip()
            suffix = Path(path_part).suffix.lstrip(".").lower()
            if suffix:
                suffixes.add(suffix)
    for path in SRC_DIR.rglob("*"):
        if (
            path.is_file()
            and "node_modules" not in path.parts
            and path.suffix.lower()
            in {
                ".woff",
                ".woff2",
                ".ttf",
                ".otf",
                ".eot",
            }
        ):
            suffixes.add(path.suffix.lstrip(".").lower())
    dist_assets = DIST_DIR / "assets"
    if dist_assets.is_dir():
        for path in dist_assets.rglob("*"):
            if path.is_file() and path.suffix:
                suffixes.add(path.suffix.lstrip(".").lower())
    return suffixes


def _shipped_asset_probe_paths() -> dict[str, str]:
    probes: dict[str, str] = {"/assets/index.js": "bundled build output"}
    for path in sorted(PUBLIC_DIR.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(PUBLIC_DIR)
        if relative.parent == Path("."):
            continue
        probes.setdefault(f"/{relative.as_posix()}", f"static-root asset under /{relative.parent.as_posix()}/")
    return probes


def _remote_url_hosts(text: str) -> list[str]:
    remote: list[str] = []
    for match in re.finditer(r"""https?://[^\s;'"]+|//[^\s;'"]+""", text, re.I):
        value = match.group(0)
        if value.startswith("//") and "://" not in value:
            authority = value[2:].split("/", 1)[0]
        else:
            authority = value.split("://", 1)[1].split("/", 1)[0]
        host = authority.split("@")[-1].split(":", 1)[0]
        if host in {"127.0.0.1", "localhost", "::1", "[::1]"} or "$" in host:
            continue
        remote.append(value)
    return remote


class TestNginxRqTheme:
    """The RQ dashboard is themed by nginx, without touching the dashboard."""

    def test_theme_stylesheet_is_served_from_the_checkout(self):
        block = _location_block("location = /rq/theme.css")

        assert "alias /home/manti/www/demetra/configs/rq-theme.css;" in block
        assert "proxy_pass" not in block

    def test_dashboard_html_injects_the_theme_stylesheet(self):
        block = _location_block("location /rq/")

        assert "sub_filter '</head>' '<link rel=\"stylesheet\" href=\"/rq/theme.css\">';" in block
        assert "sub_filter_once on;" in block
        assert "sub_filter_types" not in block

    def test_upstream_encoding_is_dropped_so_the_filter_can_match(self):
        block = _location_block("location /rq/")

        assert 'proxy_set_header Accept-Encoding "";' in block

    def test_theme_file_defines_the_palette_tokens(self):
        css = THEME_CSS.read_text()

        assert "--rq-bg:" in css
        assert "--rq-panel:" in css
        assert "--rq-text:" in css
        assert "prefers-color-scheme" not in css


class TestNginxAssetAllowlist:
    def test_assets_block_allows_every_shipped_asset_extension(self):
        block = _location_block("location /assets/")
        match = re.search(r'if\s*\(\s*\$request_filename\s*~\s*"([^"]+)"\s*\)', block)
        assert match is not None
        pattern = re.compile(match.group(1), re.I)

        extensions = _asset_extensions()
        assert extensions

        missing = [extension for extension in sorted(extensions) if not pattern.search(f"/assets/asset.{extension}")]
        assert missing == []


class TestNginxAssetCaching:
    def test_shipped_assets_are_served_with_long_lived_caching(self):
        probes = _shipped_asset_probe_paths()

        assert probes
        failures: list[str] = []
        for url_path, description in probes.items():
            block = _select_location(url_path)
            if block is None or not _has_long_lived_cache(block):
                failures.append(f"{url_path} ({description}) is served without a long-lived cache directive")
        assert failures == []


class TestNginxServesNoExternalAssets:
    def test_nginx_config_has_no_remote_asset_source(self):
        text = NGINX_CONF.read_text()
        findings: list[str] = []
        for match in re.finditer(r"\b(proxy_pass|alias|return)\s+([^;]+);", text):
            directive = match.group(1)
            target = match.group(2).strip()
            for url in _remote_url_hosts(target):
                findings.append(f"{directive} {url}")
        assert findings == []
        assert "fonts.googleapis.com" not in text
        assert "fonts.gstatic.com" not in text

    def test_rq_theme_only_references_local_or_data_uris(self):
        css = THEME_CSS.read_text()
        findings: list[str] = []
        for match in re.finditer(r"@import\s+([^;]+);?", css, re.I):
            target = match.group(1)
            for url in _remote_url_hosts(target):
                findings.append(f"@import {url}")
        for match in CSS_URL_RE.finditer(css):
            value = match.group(2) if match.group(2) is not None else match.group(3)
            value = value.strip()
            if value.lower().startswith(("data:", "#")):
                continue
            for url in _remote_url_hosts(value):
                findings.append(f"url {url}")
        assert findings == []


class TestNginxAppShellAndRoutes:
    def test_app_shell_serves_the_spa_with_fallback(self):
        block = _location_block("location / {")

        assert "root /home/manti/www/demetra/react/dist;" in block
        assert "index index.html;" in block
        assert "try_files $uri $uri/ /index.html;" in block

    def test_api_and_websocket_routes_still_proxy_to_the_backend(self):
        api = _location_block("location /api/")
        assert "proxy_pass http://127.0.0.1:8001;" in api

        ws = _location_block("location /ws/")
        assert "proxy_set_header Upgrade $http_upgrade;" in ws
        assert 'proxy_set_header Connection "upgrade";' in ws
        assert "proxy_pass http://127.0.0.1:8001;" in ws

    def test_rq_dashboard_route_still_proxies_to_the_dashboard(self):
        block = _location_block("location /rq/")

        assert "proxy_pass http://127.0.0.1:9181;" in block
