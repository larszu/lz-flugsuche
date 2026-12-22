"""Der Mac-Build muss die Version ins App-Bundle schreiben."""
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent


def test_mac_build_setzt_version_im_bundle():
    """Ohne plutil-Schritt steht 0.0.0 im Bundle, obwohl die DMG die Version traegt."""
    quelle = (WURZEL / "packaging/build.py").read_text(encoding="utf-8")
    assert '"plutil", "-replace", schluessel, "-string", v' in quelle
    assert '"CFBundleShortVersionString", "CFBundleVersion"' in quelle


def test_version_an_einer_stelle():
    init = (WURZEL / "lzflug/__init__.py").read_text(encoding="utf-8")
    pyproject = (WURZEL / "pyproject.toml").read_text(encoding="utf-8")
    import re
    v_init = re.search(r'__version__ = "([^"]+)"', init).group(1)
    v_proj = re.search(r'(?m)^version = "([^"]+)"', pyproject).group(1)
    assert v_init == v_proj, f"{v_init} != {v_proj}"
