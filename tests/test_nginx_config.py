from pathlib import Path


CONFIGS_DIR = Path(__file__).resolve().parents[1] / "configs"
NGINX_CONF = CONFIGS_DIR / "nginx.conf"
THEME_CSS = CONFIGS_DIR / "rq-theme.css"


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
