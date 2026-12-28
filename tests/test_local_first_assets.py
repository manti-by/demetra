import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from demetra.library.constants import WIKI_REQUIRED_SECTIONS
from demetra.services import wiki as wiki_service


REPO_ROOT = Path(__file__).resolve().parents[1]
REACT_DIR = REPO_ROOT / "react"
INDEX_HTML = REACT_DIR / "index.html"
PUBLIC_DIR = REACT_DIR / "public"
SRC_DIR = REACT_DIR / "src"
VITE_CONFIG = REACT_DIR / "vite.config.ts"
MANIFEST_PATH = PUBLIC_DIR / "site.webmanifest"
WIKI_DIR = REPO_ROOT / "wiki"
AUDITS_DIR = WIKI_DIR / "audits"

SKIPPED_DIRS = {"node_modules", "dist", ".vite"}
ASSET_RELS = {"preconnect", "preload", "stylesheet", "icon", "apple-touch-icon", "manifest"}
REMOTE_FONT_FAMILIES = ("Cormorant Garamond", "JetBrains Mono")
FONT_SUFFIXES = {".woff2", ".woff", ".ttf", ".otf", ".eot"}
FONT_MAGICS = (b"wOF2", b"wOFF", b"OTTO", b"\x00\x01\x00\x00", b"true")

CSS_URL_RE = re.compile(r"""url\(\s*(?:(["'])(.*?)\1|([^)]*?))\s*\)""", re.I | re.S)
ATTR_RE = re.compile(r"""([a-zA-Z_:][a-zA-Z0-9_:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
TAG_RE = re.compile(r"<(link|script|img|source)\b([^>]*)>", re.I | re.S)
STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.I | re.S)
STYLE_ATTR_RE = re.compile(r"""\bstyle\s*=\s*(["'])(.*?)\1""", re.I | re.S)


def _is_remote(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered.startswith("http://") or lowered.startswith("https://") or lowered.startswith("//")


def _frontend_files(
    *,
    suffixes: tuple[str, ...],
    include_tests: bool = False,
    roots: tuple[Path, ...] | None = None,
) -> list[Path]:
    search_roots = roots if roots is not None else (REACT_DIR,)
    files: list[Path] = []
    for root in search_roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(REACT_DIR)
            if any(part in SKIPPED_DIRS for part in relative.parts):
                continue
            if path.suffix.lower() not in suffixes:
                continue
            if not include_tests and (".test." in path.name or path.name == "test-setup.ts"):
                continue
            files.append(path)
    return files


def _css_files() -> list[Path]:
    return _frontend_files(suffixes=(".css",), roots=(SRC_DIR, PUBLIC_DIR))


def _css_url_values(css: str) -> list[str]:
    values: list[str] = []
    for match in CSS_URL_RE.finditer(css):
        value = match.group(2) if match.group(2) is not None else match.group(3)
        values.append(value.strip())
    return values


def _css_remote_references(css: str) -> list[str]:
    remote = [value for value in _css_url_values(css) if _is_remote(value)]
    for match in re.finditer(r"@import\s+([^;]+);?", css, re.I):
        target = match.group(1)
        urls = _css_url_values(target)
        if not urls:
            quoted = re.search(r"""["']([^"']+)["']""", target)
            urls = [quoted.group(1)] if quoted else []
        remote.extend(url for url in urls if _is_remote(url))
    return remote


def _parse_attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in ATTR_RE.finditer(raw):
        value = match.group(2)
        if value is None:
            value = match.group(3)
        if value is None:
            value = match.group(4)
        attrs[match.group(1).lower()] = value or ""
    return attrs


def _html_asset_entries(text: str) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for match in TAG_RE.finditer(text):
        tag = match.group(1).lower()
        attrs = _parse_attrs(match.group(2))
        if tag == "link":
            rel = (attrs.get("rel") or "").lower().split()
            if any(token in ASSET_RELS for token in rel) and attrs.get("href"):
                entries.append((tag, "href", attrs["href"]))
        elif tag == "script":
            if attrs.get("src"):
                entries.append((tag, "src", attrs["src"]))
        elif attrs.get("src"):
            entries.append((tag, "src", attrs["src"]))
    for match in STYLE_BLOCK_RE.finditer(text):
        for value in _css_url_values(match.group(1)):
            entries.append(("style", "url", value))
    for match in STYLE_ATTR_RE.finditer(text):
        for value in _css_url_values(match.group(2)):
            entries.append(("style", "url", value))
    return entries


def _manifest_icons(manifest_path: Path) -> list[str]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    icons = data.get("icons") or []
    return [str(icon.get("src") or "") for icon in icons if isinstance(icon, dict) and icon.get("src")]


def _iter_frontend_references() -> list[tuple[Path, str, str]]:
    references: list[tuple[Path, str, str]] = []
    for path in _css_files():
        for value in _css_url_values(path.read_text(encoding="utf-8")):
            references.append((path, "css-url", value))
    for tag, attr, value in _html_asset_entries(INDEX_HTML.read_text(encoding="utf-8")):
        kind = "html-script" if tag == "script" else "html-style" if tag == "style" else f"html-{tag}"
        references.append((INDEX_HTML, kind if attr else tag, value))
    for value in _manifest_icons(MANIFEST_PATH):
        references.append((MANIFEST_PATH, "manifest-icon", value))
    return references


def _clean_path_part(reference: str) -> str:
    value = reference.strip()
    value = value.split("#", 1)[0].split("?", 1)[0].strip()
    return value


def _resolve_frontend_reference(source: Path, kind: str, reference: str) -> Path | None:
    value = reference.strip()
    if not value or value.lower().startswith(("data:", "local(", "#")):
        return None
    if _is_remote(value):
        return None
    path_part = _clean_path_part(value)
    if not path_part:
        return None
    if path_part.startswith("/"):
        if kind == "html-script" and path_part.startswith("/src/"):
            return (REACT_DIR / path_part.lstrip("/")).resolve()
        return (PUBLIC_DIR / path_part.lstrip("/")).resolve()
    return (source.parent / path_part).resolve()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _vite_setting(name: str, default: str) -> str:
    if not VITE_CONFIG.is_file():
        return default
    text = VITE_CONFIG.read_text(encoding="utf-8")
    match = re.search(rf"""\b{re.escape(name)}\s*:\s*["']([^"']+)["']""", text)
    if match is None:
        return default
    raw = match.group(1)
    path = Path(raw)
    return str(path if path.is_absolute() else REACT_DIR / path)


def _vite_public_dir() -> Path:
    return Path(_vite_setting("publicDir", str(PUBLIC_DIR)))


def _vite_out_dir() -> Path:
    return Path(_vite_setting("outDir", str(REACT_DIR / "dist")))


def _local_first_report_candidates() -> list[Path]:
    candidates: list[Path] = []
    if not AUDITS_DIR.is_dir():
        return candidates
    for path in sorted(AUDITS_DIR.rglob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lowered = text.lower()
        mentions_ticket = "ch-27" in lowered
        mentions_topic = any(
            token in lowered
            for token in (
                "local-first",
                "local first",
                "google fonts",
                "fonts.googleapis",
                "local font",
                "local asset",
                "self-host",
            )
        )
        mentions_comparison = any(token in lowered for token in ("speed", "page load", "load time", "timing"))
        mentions_fonts = "font" in lowered and ("local" in lowered or "remote" in lowered or "google" in lowered)
        if mentions_ticket or mentions_topic or (mentions_comparison and mentions_fonts):
            candidates.append(path)
    return candidates


def _local_first_wiki_page() -> Path:
    page = wiki_service.existing_page_for_ticket(ticket_identifier="CH-27", pages_root=WIKI_DIR / "pages")
    assert page is not None, "CH-27 must ship a wiki page under wiki/pages"
    return page


class TestIndexHtmlLocalAssets:
    def test_index_html_references_no_external_asset(self):
        text = INDEX_HTML.read_text(encoding="utf-8")
        remote = [value for _, _, value in _html_asset_entries(text) if _is_remote(value)]

        assert remote == []
        assert "fonts.googleapis.com" not in text
        assert "fonts.gstatic.com" not in text


class TestFrontendSourceHasNoExternalAssets:
    def test_no_frontend_source_file_requests_a_remote_asset(self):
        findings: list[str] = []
        index_text = INDEX_HTML.read_text(encoding="utf-8")
        for tag, attr, value in _html_asset_entries(index_text):
            if _is_remote(value):
                findings.append(f"{INDEX_HTML.relative_to(REPO_ROOT)} <{tag} {attr}> {value}")

        for path in _css_files():
            for value in _css_remote_references(path.read_text(encoding="utf-8")):
                findings.append(f"{path.relative_to(REPO_ROOT)} css {value}")

        code_files = _frontend_files(suffixes=(".ts", ".tsx"), roots=(SRC_DIR,))
        for path in code_files:
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(
                r"""<(?:script|img|source)\b[^>]*\b(?:src|href)\s*=\s*["'`]((?:https?:)?//[^"'`]+)""",
                text,
                re.I,
            ):
                findings.append(f"{path.relative_to(REPO_ROOT)} tag {match.group(1)}")
            for match in re.finditer(
                r"""<link\b[^>]*\brel\s*=\s*["'](?:preconnect|preload|stylesheet|icon|manifest)["']"""
                r"""[^>]*\bhref\s*=\s*["']((?:https?:)?//[^"']+)""",
                text,
                re.I,
            ):
                findings.append(f"{path.relative_to(REPO_ROOT)} link {match.group(1)}")

        public_files = _frontend_files(
            suffixes=(".css", ".svg", ".json", ".webmanifest"),
            roots=(PUBLIC_DIR,),
        )
        for path in public_files:
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"""\b(?:src|href)\s*=\s*["']((?:https?:)?//[^"']+)""", text, re.I):
                findings.append(f"{path.relative_to(REPO_ROOT)} attr {match.group(1)}")
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                stack = [data]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        for key, value in node.items():
                            if key in {"src", "href"} and isinstance(value, str) and _is_remote(value):
                                findings.append(f"{path.relative_to(REPO_ROOT)} json {value}")
                            stack.append(value)
                    elif isinstance(node, list):
                        stack.extend(node)

        assert findings == []


class TestLocalFontFaces:
    @staticmethod
    def _font_faces() -> list[tuple[str, str, Path]]:
        faces: list[tuple[str, str, Path]] = []
        for path in _css_files():
            css = path.read_text(encoding="utf-8")
            for match in re.finditer(r"@font-face\s*\{([^}]*)\}", css, re.I | re.S):
                body = match.group(1)
                family = ""
                src = ""
                for declaration in body.split(";"):
                    name, separator, value = declaration.partition(":")
                    if not separator:
                        continue
                    key = name.strip().lower()
                    if key == "font-family":
                        family = value.strip().strip("\"'")
                    elif key == "src":
                        src = value.strip()
                if family:
                    faces.append((family, src, path))
        return faces

    @staticmethod
    def _named_font_families() -> set[str]:
        families: set[str] = set()
        for path in _css_files():
            css = path.read_text(encoding="utf-8")
            for match in re.finditer(r"(?:--font-[a-zA-Z0-9-]+|font-family)\s*:\s*([^;{}]+)", css, re.I):
                for token in match.group(1).split(","):
                    name = token.strip().strip("\"'").strip()
                    if not name or name.startswith("var("):
                        continue
                    if name.lower() in {"inherit", "initial", "unset", "revert", "sans-serif", "monospace", "serif"}:
                        continue
                    families.add(name)
        return families

    def test_each_remote_font_family_still_named_by_css_is_declared_locally(self):
        named = {name.casefold() for name in self._named_font_families()}
        faces = self._font_faces()
        declared = {family.casefold() for family, _, _ in faces}
        required = [family for family in REMOTE_FONT_FAMILIES if family.casefold() in named]

        assert any(family.casefold() == "jetbrains mono" for family in required), (
            "JetBrains Mono is still named by the CSS and must be declared as a local @font-face"
        )
        for family in required:
            matching = [(src, path) for face_family, src, path in faces if face_family.casefold() == family.casefold()]
            assert matching, f"missing local @font-face for {family}"
            for src, path in matching:
                remote = [value for value in _css_url_values(src) if _is_remote(value)]
                assert remote == [], f"{path.relative_to(REPO_ROOT)} declares {family} with a remote src: {remote}"
        assert declared


class TestReferencedAssetsExist:
    def test_every_locally_referenced_asset_is_committed_in_the_repo(self):
        failures: list[str] = []
        checked = 0
        for source, kind, reference in _iter_frontend_references():
            resolved = _resolve_frontend_reference(source, kind, reference)
            if resolved is None:
                continue
            checked += 1
            label = f"{source.relative_to(REPO_ROOT)} -> {reference}"
            if any(part in {"node_modules", "dist"} for part in resolved.parts):
                failures.append(f"{label}: resolves into an ignored directory ({resolved})")
                continue
            if not resolved.is_file():
                failures.append(f"{label}: missing file {resolved}")
                continue
            if resolved.stat().st_size == 0:
                failures.append(f"{label}: empty file {resolved}")

        assert checked > 0
        assert failures == []


class TestCommittedFontBinaries:
    def test_committed_fonts_are_real_font_files(self):
        fonts = [
            path
            for path in _frontend_files(suffixes=tuple(FONT_SUFFIXES), include_tests=True)
            if path.suffix.lower() in FONT_SUFFIXES
        ]

        assert fonts
        for path in fonts:
            assert path.stat().st_size > 1024, f"{path.relative_to(REPO_ROOT)} is too small to be a real font"
            header = path.read_bytes()[:64]
            valid = any(header.startswith(magic) for magic in FONT_MAGICS)
            if not valid and len(header) > 36 and header[34:36] == b"LP":
                valid = True
            assert valid, f"{path.relative_to(REPO_ROOT)} is not a font binary (starts with {header[:4]!r})"


class TestPreExistingLocalAssets:
    EXPECTED_LINKS = (
        "/favicon.ico",
        "/favicon-32x32.png",
        "/favicon-16x16.png",
        "/apple-touch-icon.png",
        "/site.webmanifest",
    )
    EXPECTED_FILES = (
        "favicon.ico",
        "favicon-32x32.png",
        "favicon-16x16.png",
        "apple-touch-icon.png",
        "site.webmanifest",
        "android-chrome-192x192.png",
        "android-chrome-512x512.png",
        "loader.svg",
    )

    def test_existing_host_assets_are_still_linked_and_present(self):
        index_text = INDEX_HTML.read_text(encoding="utf-8")
        linked = {value for _, attr, value in _html_asset_entries(index_text) if attr == "href"}

        for link in self.EXPECTED_LINKS:
            assert link in linked, f"{link} is no longer linked from react/index.html"

        for name in self.EXPECTED_FILES:
            path = PUBLIC_DIR / name
            assert path.is_file(), f"{name} is missing from react/public"
            assert path.stat().st_size > 0, f"{name} is empty"

    def test_manifest_icons_still_resolve(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        icons = manifest.get("icons") or []

        assert icons
        for icon in icons:
            src = icon.get("src")
            assert src, "manifest icon is missing src"
            path = PUBLIC_DIR / src.lstrip("/")
            assert path.is_file(), f"manifest icon {src} is missing"
            assert path.stat().st_size > 0, f"manifest icon {src} is empty"


class TestBuildCollectsReferencedAssets:
    def test_every_referenced_asset_lives_under_a_collected_root(self):
        public_dir = _vite_public_dir()
        out_dir = _vite_out_dir()
        failures: list[str] = []

        assert public_dir.is_dir(), f"vite publicDir {public_dir} does not exist"
        assert _is_within(out_dir, REACT_DIR) or out_dir.is_absolute()

        for source, kind, reference in _iter_frontend_references():
            if reference.strip().lower().startswith(("data:", "local(", "#")):
                continue
            if _is_remote(reference):
                failures.append(f"{source.relative_to(REPO_ROOT)} -> {reference}: remote reference")
                continue
            path_part = _clean_path_part(reference)
            if not path_part:
                continue
            if path_part.startswith("/"):
                if kind == "html-script" and path_part.startswith("/src/"):
                    resolved = (REACT_DIR / path_part.lstrip("/")).resolve()
                    if not _is_within(resolved, SRC_DIR):
                        failures.append(f"{source.relative_to(REPO_ROOT)} -> {reference}: outside react/src")
                else:
                    resolved = (public_dir / path_part.lstrip("/")).resolve()
                    if not _is_within(resolved, public_dir):
                        failures.append(f"{source.relative_to(REPO_ROOT)} -> {reference}: outside publicDir")
            else:
                resolved = (source.parent / path_part).resolve()
                if source.suffix.lower() == ".css":
                    if not _is_within(resolved, SRC_DIR):
                        failures.append(
                            f"{source.relative_to(REPO_ROOT)} -> {reference}: relative asset outside react/src"
                        )
                elif not (_is_within(resolved, SRC_DIR) or _is_within(resolved, public_dir)):
                    failures.append(f"{source.relative_to(REPO_ROOT)} -> {reference}: outside react/src and publicDir")
            if not resolved.is_file():
                failures.append(f"{source.relative_to(REPO_ROOT)} -> {reference}: missing file {resolved}")

        assert failures == []


@pytest.fixture(scope="session")
def react_dist() -> Path:
    if not (shutil.which("bun") and shutil.which("node")) or not (REACT_DIR / "node_modules").is_dir():
        pytest.skip("bun/node or react/node_modules is unavailable; skipping production build checks")
    completed = subprocess.run(
        ["bun", "run", "build"],
        cwd=REACT_DIR,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert completed.returncode == 0, f"bun run build failed:\n{completed.stdout}\n{completed.stderr}"
    dist = _vite_out_dir()
    assert (dist / "index.html").is_file(), f"build did not produce {dist / 'index.html'}"
    return dist


class TestProductionBuild:
    @staticmethod
    def _committed_asset_paths() -> list[Path]:
        paths: set[Path] = set()
        for path in PUBLIC_DIR.rglob("*"):
            if path.is_file():
                paths.add(path.resolve())
        for source, kind, reference in _iter_frontend_references():
            if kind == "html-script" and reference.strip().startswith("/src/"):
                continue
            resolved = _resolve_frontend_reference(source, kind, reference)
            if resolved is not None:
                paths.add(resolved)
        return sorted(paths)

    def test_build_emits_every_committed_asset_into_dist(self, react_dist):
        public_dir = _vite_public_dir()
        src_assets: list[Path] = []
        missing: list[str] = []

        for path in self._committed_asset_paths():
            if _is_within(path, public_dir):
                relative = path.resolve().relative_to(public_dir.resolve())
                if not (react_dist / relative).is_file():
                    missing.append(str(relative))
            else:
                src_assets.append(path)

        assert missing == [], f"public assets missing from build output: {missing}"
        assets_dir = react_dist / "assets"
        emitted = (
            Counter(path.suffix.lower() for path in assets_dir.glob("*") if path.is_file())
            if assets_dir.is_dir()
            else Counter()
        )
        wanted = Counter(path.suffix.lower() for path in src_assets)
        for suffix, count in wanted.items():
            assert emitted[suffix] >= count, f"expected {count} emitted {suffix} files, found {emitted[suffix]}"

    def test_build_output_is_self_contained(self, react_dist):
        index_text = (react_dist / "index.html").read_text(encoding="utf-8")
        remote = [value for _, _, value in _html_asset_entries(index_text) if _is_remote(value)]
        assert remote == [], f"dist/index.html still requests remote assets: {remote}"

        for path in react_dist.rglob("*"):
            if not path.is_file():
                continue
            data = path.read_bytes()
            assert b"fonts.googleapis.com" not in data, f"{path.relative_to(react_dist)} mentions fonts.googleapis.com"
            assert b"fonts.gstatic.com" not in data, f"{path.relative_to(react_dist)} mentions fonts.gstatic.com"

        for css_path in sorted(react_dist.rglob("*.css")):
            css = css_path.read_text(encoding="utf-8")
            assert _css_remote_references(css) == [], f"{css_path.relative_to(react_dist)} requests a remote asset"
            for value in _css_url_values(css):
                lowered = value.strip().lower()
                if not lowered or lowered.startswith(("data:", "local(", "#")):
                    continue
                path_part = _clean_path_part(value)
                if not path_part:
                    continue
                if path_part.startswith("/"):
                    target = react_dist / path_part.lstrip("/")
                else:
                    target = css_path.parent / path_part
                target = target.resolve()
                assert target.is_file(), f"{css_path.relative_to(react_dist)} references missing file {value}"
                assert _is_within(target, react_dist), f"{css_path.relative_to(react_dist)} escapes dist: {value}"


class TestSpeedTestReport:
    def test_report_exists_under_wiki_audits(self):
        candidates = _local_first_report_candidates()

        assert candidates, "CH-27 must ship a speed-test report under wiki/audits/"
        for report in candidates:
            text = report.read_text(encoding="utf-8")
            assert len(text.strip()) >= 300, f"{report.relative_to(REPO_ROOT)} is too short to be a report"
            lowered = text.lower()
            assert any(
                token in lowered
                for token in (
                    "ch-27",
                    "local-first",
                    "local first",
                    "google fonts",
                    "fonts.googleapis",
                    "local font",
                    "local asset",
                )
            ), f"{report.relative_to(REPO_ROOT)} does not identify the local-first change"

    def test_report_records_timings_and_baseline_comparison(self):
        candidates = _local_first_report_candidates()
        assert candidates

        external_tokens = ("google", "fonts.googleapis", "remote", "external", "cdn", "baseline", "before")
        local_tokens = ("local", "self-host", "self host", "host", "after")

        def has_comparison(text: str) -> bool:
            lowered = text.lower()
            timing = re.search(r"\d+(?:\.\d+)?\s*(?:ms|s)\b", lowered)
            return bool(
                timing
                and any(token in lowered for token in external_tokens)
                and any(token in lowered for token in local_tokens)
            )

        assert any(has_comparison(report.read_text(encoding="utf-8")) for report in candidates), (
            "the report must contain measured timings and a remote-versus-local comparison"
        )


class TestWikiPageForTicket:
    def test_session_page_is_discoverable_by_ticket(self):
        page = _local_first_wiki_page()

        assert page.exists()
        assert page.suffix == ".md"
        assert _is_within(page, WIKI_DIR / "pages")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*\.md", page.name), page.name

        parsed = wiki_service.parse_page_file(page)
        assert parsed is not None
        assert "CH-27" in (parsed["meta"].get("tickets") or [])

    def test_new_page_is_okf_conformant(self):
        page = _local_first_wiki_page()
        text = page.read_text(encoding="utf-8")

        assert wiki_service.validate_page(text, path=page) == []
        report = wiki_service.validate_bundle(wiki_root=WIKI_DIR)
        relative = page.resolve().relative_to(WIKI_DIR.resolve()).as_posix()
        assert relative not in report["violations"]

    def test_new_page_has_required_sections_and_title(self):
        page = _local_first_wiki_page()
        parsed = wiki_service.parse_page_file(page)
        assert parsed is not None
        body = parsed["body"]
        lines = {line.strip() for line in body.splitlines()}

        for heading in WIKI_REQUIRED_SECTIONS:
            assert heading in lines, f"missing required section {heading}"
        title = str(parsed["meta"].get("title") or "").strip()
        assert title
        h1s = [line.strip() for line in body.splitlines() if line.strip().startswith("# ")]
        assert h1s
        assert h1s[0].removeprefix("# ").strip() == title

    async def test_page_is_catalogued_and_index_links_resolve(self):
        page = _local_first_wiki_page()
        index = await wiki_service.read_index(index_path=WIKI_DIR / "INDEX.md")

        assert f"pages/{page.name}" in index
        links = re.findall(r"\]\(/?pages/([^)\s#]+\.md)\)", index)
        assert links
        missing = [link for link in links if not (WIKI_DIR / "pages" / link).is_file()]
        assert missing == []

    def test_page_cross_links_resolve_and_reference_the_audit_report(self):
        page = _local_first_wiki_page()
        text = page.read_text(encoding="utf-8")
        parsed = wiki_service.parse_page_file(page)
        assert parsed is not None
        meta = parsed["meta"]
        body = parsed["body"]

        def related_exists(entry: object) -> bool:
            raw = str(entry).strip().lstrip("/")
            if raw.startswith(("pages/", "archive/")):
                return (WIKI_DIR / raw).is_file()
            name = raw if raw.endswith(".md") else f"{raw}.md"
            return (WIKI_DIR / "pages" / name).is_file() or (WIKI_DIR / "archive" / name).is_file()

        for entry in meta.get("related") or []:
            assert related_exists(entry), f"related page does not exist: {entry}"
            stem = str(entry).strip().lstrip("/")
            stem = stem.removeprefix("pages/").removeprefix("archive/")
            stem = stem.removesuffix(".md")
            resolved = wiki_service.resolve_wikilink(stem, wiki_root=WIKI_DIR)
            assert (WIKI_DIR / resolved.lstrip("/")).is_file(), f"resolve_wikilink points nowhere: {entry}"

        assert re.search(r"\[\[[^\]]+\]\]", body) is None, "body must not use [[wikilink]] links"
        for link in re.findall(r"\]\((/pages/[^)\s#]+\.md|/archive/[^)\s#]+\.md)\)", body):
            assert (WIKI_DIR / link.lstrip("/")).is_file(), f"body link does not resolve: {link}"

        reports = _local_first_report_candidates()
        assert reports
        assert any(report.name in text or report.relative_to(REPO_ROOT).as_posix() in text for report in reports), (
            "the wiki page must reference the speed-test audit report"
        )


class TestReactTestsStayOffline:
    def test_component_tests_do_not_depend_on_remote_assets(self):
        test_files = [
            path
            for path in _frontend_files(suffixes=(".ts", ".tsx"), include_tests=True, roots=(SRC_DIR,))
            if ".test." in path.name or path.name == "test-setup.ts"
        ]

        assert test_files
        for path in test_files:
            text = path.read_text(encoding="utf-8")
            lowered = text.lower()
            assert "fonts.googleapis" not in lowered, f"{path.relative_to(REPO_ROOT)} references Google Fonts"
            assert "fonts.gstatic" not in lowered, f"{path.relative_to(REPO_ROOT)} references Google Fonts"
            assert "document.fonts" not in lowered, f"{path.relative_to(REPO_ROOT)} loads fonts over the network"
            remote_asset = re.search(r"""https?://[^\s'"`)]+\.(?:css|woff2?|ttf|otf|eot)\b""", text, re.I)
            assert remote_asset is None, f"{path.relative_to(REPO_ROOT)} references a remote asset"
