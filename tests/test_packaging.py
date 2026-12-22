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


def _build():
    import importlib.util
    spec = importlib.util.spec_from_file_location("lzflug_build", WURZEL / "packaging/build.py")
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def test_release_reicht_alle_signier_secrets_durch():
    """Fehlt auch nur eines im Workflow, signiert der Bau still ad hoc."""
    lauf = (WURZEL / ".github/workflows/release.yml").read_text(encoding="utf-8")
    for name in _build().SIGNIER_SECRETS:
        assert f"secrets.{name}" in lauf, name


def test_ohne_secrets_keine_signierung(monkeypatch):
    b = _build()
    for name in b.SIGNIER_SECRETS:
        monkeypatch.delenv(name, raising=False)
    with b.mac_signierung() as sig:
        assert sig is None


def test_abbruch_raeumt_schluesselbund_und_dateien_auf(monkeypatch):
    """Scheitert das Signieren, darf kein Schluessel im Temp-Ordner liegen bleiben."""
    import base64
    import pytest
    b = _build()
    for name in b.SIGNIER_SECRETS:
        monkeypatch.setenv(name, base64.b64encode(b"x").decode())
    aufrufe, ordner = [], []

    def falsch(*a, **k):
        aufrufe.append(a)
        if a[1] == "list-keychains" and "-s" not in a:
            return '    "/Users/a b/login.keychain-db"\n'
        if a[1] == "create-keychain":
            ordner.append(Path(a[-1]).parent)
        if a[1] == "import":
            raise RuntimeError("falsches Passwort")
        return ""

    monkeypatch.setattr(b, "lauf", falsch)
    monkeypatch.setattr(b.subprocess, "run", lambda a, **k: aufrufe.append(tuple(a)))
    with pytest.raises(RuntimeError, match="falsches Passwort"):
        with b.mac_signierung():
            pass
    assert ordner and not ordner[0].exists()
    assert ("security", "list-keychains", "-d", "user", "-s", "/Users/a b/login.keychain-db") in aufrufe
    assert any(a[1] == "delete-keychain" for a in aufrufe)


def test_macho_dateien_die_tiefsten_zuerst(tmp_path):
    b = _build()
    for pfad, kopf in (("a", b"\xcf\xfa\xed\xfe"), ("t/i/ef.so", b"\xca\xfe\xba\xbe"), ("text", b"#!/b")):
        d = tmp_path / pfad
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_bytes(kopf + b"0000")
    assert [d.name for d in b.macho_dateien(tmp_path)] == ["ef.so", "a"]
