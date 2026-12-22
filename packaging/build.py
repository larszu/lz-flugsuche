"""Baut die verteilbare App mit PyInstaller – lokal und in .github/workflows/release.yml.

Aufruf: python packaging/build.py [VERSION]
Ergebnis in release/:
  macOS   LZ-Flugsuche-<ver>-mac-<arch>.dmg  (App-Bundle, ad-hoc signiert)
  Windows LZ-Flugsuche-<ver>-win-x64.exe     (eine Datei, ohne Konsolenfenster)
  Linux   LZ-Flugsuche-<ver>-linux-<arch>.tar.gz
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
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
MACHO = {bytes.fromhex(m) for m in ("feedface", "feedfacf", "cefaedfe", "cffaedfe", "cafebabe", "cafebabf")}


def lauf(*befehl: str, versuche: int = 1) -> str:
    """Fuehrt aus und zeigt im Fehlerfall die Meldung des Programms, nicht nur den Rueckgabewert.

    Die Argumente bleiben aus der Meldung heraus: darin stehen Passwoerter.
    """
    for versuch in range(1, versuche + 1):
        e = subprocess.run(befehl, capture_output=True, text=True)
        if e.returncode == 0:
            return e.stdout
        meldung = (e.stderr.strip() or e.stdout.strip())
        # Nur der Zeitstempeldienst von Apple faellt gelegentlich aus; alles andere ist ein echter Fehler.
        if "timestamp" not in meldung.lower() or versuch == versuche:
            raise RuntimeError(f"{befehl[0]} {befehl[1]} fehlgeschlagen: {meldung}")
        time.sleep(5 * versuch)
    raise AssertionError("unerreichbar")


def macho_dateien(app: Path) -> list[Path]:
    """Alle Mach-O-Dateien im Bundle, die tiefsten zuerst."""
    teile = []
    for d in app.rglob("*"):
        if d.is_file() and not d.is_symlink():
            with d.open("rb") as f:
                if f.read(4) in MACHO:
                    teile.append(d)
    return sorted(teile, key=lambda d: len(d.parts), reverse=True)


@contextlib.contextmanager
def mac_signierung():
    """Schluesselbund und Schluessel fuer die Dauer des Baus; None ohne vollstaendigen Satz Secrets.

    Raeumt immer auf, auch bei Abbruch: Suchliste zurueck, Bund und Schluesseldateien weg.
    Siehe lz-lizenz/docs/signierung.md.
    """
    if not all(os.environ.get(k) for k in SIGNIER_SECRETS):
        print("macOS: kein vollstaendiger Satz Signier-Secrets - ad hoc signiert, nicht notarisiert")
        yield None
        return
    vorher = re.findall(r'"([^"]+)"', lauf("security", "list-keychains", "-d", "user"))
    with tempfile.TemporaryDirectory() as tmp:
        bund, p12, p8 = (Path(tmp) / n for n in ("bau.keychain-db", "zert.p12", "schluessel.p8"))
        try:
            p12.write_bytes(base64.b64decode(os.environ["MAC_CERT_P12_BASE64"]))
            p8.write_bytes(base64.b64decode(os.environ["APPLE_API_KEY_P8_BASE64"]))
            passwort = secrets.token_hex(32)
            lauf("security", "create-keychain", "-p", passwort, str(bund))
            # Ohne diese Zeile sperrt sich der Bund nach fuenf Minuten, mitten im Signieren.
            lauf("security", "set-keychain-settings", "-lut", "21600", str(bund))
            lauf("security", "unlock-keychain", "-p", passwort, str(bund))
            # codesign sucht in der Suchliste, --keychain allein genuegt nicht.
            lauf("security", "list-keychains", "-d", "user", "-s", str(bund), *vorher)
            lauf("security", "import", str(p12), "-k", str(bund),
                 "-P", os.environ["MAC_CERT_PASSWORD"], "-T", "/usr/bin/codesign")
            lauf("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:",
                 "-s", "-k", passwort, str(bund))
            # Der Fingerabdruck ist eindeutig, auch wenn zwei Zertifikate gleich heissen.
            treffer = re.search(r'([0-9A-F]{40}) "(Developer ID Application: [^"]*)"',
                                lauf("security", "find-identity", "-v", "-p", "codesigning", str(bund)))
            if not treffer:
                raise RuntimeError('In der .p12 steckt kein gueltiges "Developer ID Application".')
            print(f"macOS: {treffer.group(2)}, Notarisierung mit notarytool")
            yield {"bund": str(bund), "identitaet": treffer.group(1), "p8": str(p8)}
        finally:
            subprocess.run(["security", "list-keychains", "-d", "user", "-s", *vorher], capture_output=True)
            subprocess.run(["security", "delete-keychain", str(bund)], capture_output=True)


def mac_signieren(app: Path, rechte: Path, sig: dict | None) -> None:
    """Signiert das Bundle mit der Developer ID, ohne Zertifikat ad hoc.

    Die Notarisierung verlangt, dass jede eingebettete Mach-O-Datei einzeln signiert ist.
    Von innen nach aussen, weil das Signieren von Teilen eine aeussere Signatur bricht
    (`--deep` ist zum Signieren abgekuendigt). Entitlements gehoeren nur an das Bundle.
    """
    if sig is None:
        lauf("codesign", "--force", "--deep", "--sign", "-", str(app))
    else:
        befehl = ["codesign", "--force", "--options", "runtime", "--timestamp",
                  "--keychain", sig["bund"], "--sign", sig["identitaet"]]
        teile = macho_dateien(app)
        for datei in teile:
            lauf(*befehl, str(datei), versuche=4)
        lauf(*befehl, "--entitlements", str(rechte), str(app), versuche=4)
        print(f"  {len(teile)} eingebettete Mach-O-Dateien signiert")
    lauf("codesign", "--verify", "--deep", "--strict", str(app))


def mac_notarisieren(einreichen: Path, anheften: Path, sig: dict | None) -> None:
    """Reicht bei notarytool ein und heftet das Ergebnis an."""
    if sig is None:
        return
    zugang = ["--key", sig["p8"], "--key-id", os.environ["APPLE_API_KEY_ID"],
              "--issuer", os.environ["APPLE_API_ISSUER"]]
    # notarytool endet je nach Fassung auch bei "Invalid" mit 0, deshalb den Status selbst lesen.
    e = json.loads(lauf("xcrun", "notarytool", "submit", str(einreichen), *zugang,
                        "--wait", "--output-format", "json"))
    if e.get("status") != "Accepted":
        print(lauf("xcrun", "notarytool", "log", e["id"], *zugang))
        raise RuntimeError(f"Notarisierung abgelehnt: {e.get('status')}")
    lauf("xcrun", "stapler", "staple", str(anheften))
    lauf("xcrun", "stapler", "validate", str(anheften))
    print(f"  notarisiert und geheftet: {anheften.name}")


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
    # App-Icon aus der Familie (larszu/lz-icons); Linux kennt keine --icon-Option.
    symbole = WURZEL / "packaging"
    if system == "Darwin":
        args[5:5] = ["--windowed", "--osx-bundle-identifier", "de.zumpelars.flugsuche",
                     "--icon", str(symbole / "icon.icns")]
    elif system == "Windows":
        args[5:5] = ["--onefile", "--noconsole", "--icon", str(symbole / "icon.ico")]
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
        dmg = AUS / f"{NAME}-{v}-mac-{arch}.dmg"
        dmg.unlink(missing_ok=True)
        with mac_signierung() as sig:
            mac_signieren(app, WURZEL / "packaging" / "entitlements.mac.plist", sig)
            lauf("hdiutil", "create", "-volname", NAME, "-srcfolder", str(app), "-ov", "-format", "UDZO", str(dmg))
            # Die DMG wird eingereicht und bekommt die Heftung; das Bundle darin ist schon signiert.
            mac_notarisieren(dmg, dmg, sig)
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
