"""Old addresses of docs pages on hillab.run still lead to them."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("website_build", ROOT / "website" / "build.py")
assert spec and spec.loader
website = importlib.util.module_from_spec(spec)
spec.loader.exec_module(website)


def built(out: Path) -> Path:
    for old in website.AT_ROOT:
        page = out / "docs" / website.MOVED.get(old, old) / "index.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.touch()
    return out


def test_every_old_address_has_a_source_page() -> None:
    for old in website.AT_ROOT:
        assert (ROOT / "docs" / f"{website.MOVED.get(old, old)}.md").is_file(), old


def test_old_address_redirects_into_the_docs(tmp_path: Path) -> None:
    website.redirect(built(tmp_path))
    page = (tmp_path / "install" / "index.html").read_text(encoding="utf-8")
    assert 'content="0; url=/docs/install/"' in page
    assert 'rel="canonical" href="https://hillab.run/docs/install/"' in page
    assert "location.hash" in page


def test_renamed_page_redirects_from_both_its_old_addresses(tmp_path: Path) -> None:
    website.redirect(built(tmp_path))
    for address in ("mcp", "docs/mcp"):
        page = (tmp_path / address / "index.html").read_text(encoding="utf-8")
        assert 'content="0; url=/docs/ai-tools/"' in page


def test_missing_target_fails_the_build(tmp_path: Path) -> None:
    built(tmp_path)
    (tmp_path / "docs" / "install" / "index.html").unlink()
    with pytest.raises(SystemExit, match="install"):
        website.redirect(tmp_path)
