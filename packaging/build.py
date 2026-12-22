"""Baut die verteilbare App mit PyInstaller – lokal und in .github/workflows/release.yml.

Aufruf: python packaging/build.py [VERSION]
Ergebnis in release/:
  macOS   LZ-Flugsuche-<ver>-mac-<arch>.dmg  (App-Bundle, ad-hoc signiert)
  Windows LZ-Flugsuche-<ver>-win-x64.exe     (eine Datei, ohne Konsolenfenster)
  Linux   LZ-Flugsuche-<ver>-linux-<arch>.tar.gz
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent
NAME = "LZ-Flugsuche"
AUS = WURZEL / "release"


def version_setzen(v: str) -> None:
    for datei, muster, ersatz in [
        (WURZEL / "lzflug" / "__init__.py", r'__version__ = "[^"]*"', f'__version__ = "{v}"'),
        (WURZEL / "pyproject.toml", r'(?m)^version = "[^"]*"', f'version = "{v}"'),
    ]:
        datei.write_text(re.sub(muster, ersatz, datei.read_text(encoding="utf-8"), count=1), encoding="utf-8")


SIGNIER_SECRETS = ("MAC_CERT_P12_BASE64", "MAC_CERT_PASSWORD", "APPLE_API_KEY_P8_BASE64",
                   "APPLE_API_KEY_ID", "APPLE_API_ISSUER")


def mac_signieren(app: Path, rechte: Path) -> bool:
    """Signiert das Bundle mit der Developer ID, sonst ad hoc. Gibt zurueck, ob richtig signiert wurde.

    Mit Hardened Runtime muss jede eingebettete Mach-O-Datei einzeln signiert sein, sonst
    lehnt die Notarisierung ab. Von innen nach aussen, weil das Signieren eines Frameworks
    die Signaturen darin sonst wieder aufbricht (`--deep` ist zum Signieren abgekuendigt).
    Siehe lz-lizenz/docs/signierung.md.
    """
    if not all(os.environ.get(k) for k in SIGNIER_SECRETS):
        print("macOS: kein vollstaendiger Satz Signier-Secrets - ad hoc signiert, nicht notarisiert")
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        return False

    import base64, secrets, tempfile
    ordner = Path(tempfile.mkdtemp())
    bund = ordner / "bau.keychain-db"
    p12, p8 = ordner / "zert.p12", ordner / "schluessel.p8"
    p12.write_bytes(base64.b64decode("".join(os.environ["MAC_CERT_P12_BASE64"].split())))
    p8.write_bytes(base64.b64decode("".join(os.environ["APPLE_API_KEY_P8_BASE64"].split())))
    passwort = secrets.token_hex(32)
    lauf = lambda *a: subprocess.run(list(a), check=True, capture_output=True)
    try:
        lauf("security", "create-keychain", "-p", passwort, str(bund))
        lauf("security", "unlock-keychain", "-p", passwort, str(bund))
        vorhanden = subprocess.run(["security", "list-keychains", "-d", "user"],
                                   capture_output=True, text=True, check=True).stdout.replace('"', "").split()
        lauf("security", "list-keychains", "-d", "user", "-s", str(bund), *vorhanden)
        lauf("security", "import", str(p12), "-k", str(bund),
             "-P", os.environ["MAC_CERT_PASSWORD"], "-T", "/usr/bin/codesign")
        lauf("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:",
             "-s", "-k", passwort, str(bund))
        gefunden = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning", str(bund)],
                                  capture_output=True, text=True, check=True).stdout
        treffer = re.search(r'"(Developer ID Application: [^"]*)"', gefunden)
        if not treffer:
            raise SystemExit('In der .p12 steckt kein "Developer ID Application".')
        identitaet = treffer.group(1)
        print(f"macOS: {identitaet}, Notarisierung mit notarytool")

        befehl = ["codesign", "--force", "--options", "runtime", "--timestamp",
                  "--keychain", str(bund), "--sign", identitaet, "--entitlements", str(rechte)]
        teile = [d for d in app.rglob("*") if d.is_file() and not d.is_symlink()
                 and b"Mach-O" in subprocess.run(["file", "-b", str(d)], capture_output=True).stdout]
        for datei in sorted(teile, key=lambda d: len(d.parts), reverse=True):
            lauf(*befehl, str(datei))
        lauf(*befehl, str(app))
        lauf("codesign", "--verify", "--deep", "--strict", str(app))
        print(f"  {len(teile)} eingebettete Mach-O-Dateien signiert")

        globals()["_NOTAR"] = (ordner, p8)
        return True
    except Exception:
        subprocess.run(["security", "delete-keychain", str(bund)], capture_output=True)
        shutil.rmtree(ordner, ignore_errors=True)
        raise


def mac_notarisieren(einreichen: Path, anheften: Path) -> None:
    """Reicht bei notarytool ein und heftet das Ergebnis an."""
    ordner, p8 = globals()["_NOTAR"]
    try:
        subprocess.run(["xcrun", "notarytool", "submit", str(einreichen), "--key", str(p8),
                        "--key-id", os.environ["APPLE_API_KEY_ID"],
                        "--issuer", os.environ["APPLE_API_ISSUER"], "--wait"], check=True)
        subprocess.run(["xcrun", "stapler", "staple", str(anheften)], check=True)
        subprocess.run(["xcrun", "stapler", "validate", str(anheften)], check=True)
    finally:
        subprocess.run(["security", "delete-keychain", str(ordner / "bau.keychain-db")], capture_output=True)
        shutil.rmtree(ordner, ignore_errors=True)


def lizenzen() -> Path:
    ziel = WURZEL / "build" / "THIRD-PARTY-LICENSES.txt"
    ziel.parent.mkdir(exist_ok=True)
    teile = [
        "Drittanbieter-Komponenten von LZ-Flugsuche / Third-party components\n",
        "Public Sans – SIL Open Font License 1.1 – https://github.com/uswds/public-sans\n",
        "Flughafendaten: OurAirports (gemeinfrei / public domain) – https://ourairports.com/data/\n",
        "Python – PSF License – https://docs.python.org/3/license.html\n\n",
    ]
    r = subprocess.run([sys.executable, "-m", "piplicenses", "--with-license-file", "--no-license-path",
                        "--format=plain-vertical", "--ignore-packages", "lz-flugsuche", "pyinstaller",
                        "pyinstaller-hooks-contrib", "pip-licenses", "pytest"],
                       capture_output=True, text=True, check=True)
    ziel.write_text("".join(teile) + r.stdout, encoding="utf-8")
    return ziel


def main() -> None:
    if len(sys.argv) > 1:
        version_setzen(sys.argv[1].lstrip("v"))
    v = re.search(r'__version__ = "([^"]+)"', (WURZEL / "lzflug" / "__init__.py").read_text()).group(1)

    system = platform.system()
    arch = {"x86_64": "x64", "AMD64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    sep = ";" if system == "Windows" else ":"
    lic = lizenzen()
    shutil.rmtree(WURZEL / "dist", ignore_errors=True)
    AUS.mkdir(exist_ok=True)

    args = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--name", NAME,
        "--add-data", f"{WURZEL / 'lzflug' / 'static'}{sep}lzflug/static",
        "--add-data", f"{WURZEL / 'lzflug' / 'data'}{sep}lzflug/data",
        "--add-data", f"{lic}{sep}.",
        "--add-data", f"{WURZEL / 'LICENSE'}{sep}.",
        "--collect-data", "babel",
        "--collect-all", "curl_cffi",
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "lzflug",
        str(WURZEL / "packaging" / "start.py"),
    ]
    if system == "Darwin":
        args[5:5] = ["--windowed", "--osx-bundle-identifier", "de.zumpelars.flugsuche"]
    elif system == "Windows":
        args[5:5] = ["--onefile", "--noconsole"]
    else:
        args[5:5] = ["--onefile"]
    subprocess.run(args, cwd=WURZEL, check=True)

    if system == "Darwin":
        app = WURZEL / "dist" / f"{NAME}.app"
        # PyInstaller schreibt ohne diese Angabe 0.0.0 in das Bundle; vor dem Signieren setzen,
        # sonst bricht das Aendern der Info.plist die Signatur wieder auf.
        plist = app / "Contents" / "Info.plist"
        for schluessel in ("CFBundleShortVersionString", "CFBundleVersion"):
            subprocess.run(["plutil", "-replace", schluessel, "-string", v, str(plist)], check=True)
        signiert = mac_signieren(app, WURZEL / "packaging" / "entitlements.mac.plist")
        dmg = AUS / f"{NAME}-{v}-mac-{arch}.dmg"
        dmg.unlink(missing_ok=True)
        subprocess.run(["hdiutil", "create", "-volname", NAME, "-srcfolder", str(app), "-ov", "-format", "UDZO", str(dmg)], check=True)
        if signiert:
            # Die DMG wird eingereicht und bekommt die Heftung; das Bundle darin ist schon signiert.
            mac_notarisieren(dmg, dmg)
        print(dmg)
    elif system == "Windows":
        exe = AUS / f"{NAME}-{v}-win-{arch}.exe"
        shutil.copy2(WURZEL / "dist" / f"{NAME}.exe", exe)
        print(exe)
    else:
        tgz = AUS / f"{NAME}-{v}-linux-{arch}.tar.gz"
        with tarfile.open(tgz, "w:gz") as t:
            t.add(WURZEL / "dist" / NAME, arcname=f"{NAME}/{NAME}")
            t.add(lic, arcname=f"{NAME}/THIRD-PARTY-LICENSES.txt")
            t.add(WURZEL / "LICENSE", arcname=f"{NAME}/LICENSE")
        print(tgz)


if __name__ == "__main__":
    main()
