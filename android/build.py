#!/usr/bin/env python3
"""Build the OpenCode Pocket Android APK without Gradle (JDK + Android SDK build-tools only).

Usage (from anywhere):
    python android/build.py

Toolchain lookup (override with env vars if needed):
    POCKET_JDK          default: %LOCALAPPDATA%/Android/jdk17
    POCKET_ANDROID_SDK  default: %LOCALAPPDATA%/Android/Sdk

Output: dist/opencode-pocket-<version>.apk
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

ANDROID_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ANDROID_DIR.parent
BUILD_DIR = ANDROID_DIR / "build"
DIST_DIR = PROJECT_ROOT / "dist"
MANIFEST = ANDROID_DIR / "AndroidManifest.xml"
RES_DIR = ANDROID_DIR / "res"
JAVA_DIR = ANDROID_DIR / "java"
KEY_ALIAS = "pocket"
MIN_API = 29


def keystore_dir() -> Path:
    """Release signing key lives outside the repository (never commit it)."""
    env = os.environ.get("POCKET_KEYSTORE_DIR")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    base = (Path(local) / "Android") if local else (Path.home() / "Android")
    return base / "pocket-keystore"


def version_info() -> tuple[str, int]:
    text = MANIFEST.read_text(encoding="utf-8")
    name = re.search(r'android:versionName="([^"]+)"', text)
    code = re.search(r'android:versionCode="(\d+)"', text)
    return (name.group(1) if name else "0.0.0", int(code.group(1)) if code else 1)


def find_toolchain() -> tuple[Path, Path]:
    local = os.environ.get("LOCALAPPDATA")
    base = (Path(local) / "Android") if local else (Path.home() / "Android")
    jdk = Path(os.environ.get("POCKET_JDK", str(base / "jdk17")))
    sdk = Path(os.environ.get("POCKET_ANDROID_SDK", str(base / "Sdk")))
    return jdk, sdk


def find_build_tools(sdk: Path) -> Path:
    root = sdk / "build-tools"
    if not root.is_dir():
        raise SystemExit(f"Не найдены build-tools в {root}")
    dirs = [p for p in root.iterdir() if p.is_dir() and (p / "aapt2.exe").exists()]
    if not dirs:
        raise SystemExit(f"В {root} нет build-tools с aapt2.exe")
    dirs.sort(key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)] or [0])
    return dirs[-1]


def find_platform_jar(sdk: Path) -> Path:
    root = sdk / "platforms"
    if not root.is_dir():
        raise SystemExit(f"Не найдены platforms в {root}")
    candidates = [p for p in root.iterdir() if p.is_dir() and (p / "android.jar").exists()]
    if not candidates:
        raise SystemExit(f"В {root} нет platforms с android.jar")
    candidates.sort(key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)] or [0])
    return candidates[-1] / "android.jar"


def run(cmd: list[str], **kwargs) -> None:
    printable = " ".join(f'"{c}"' if " " in c else c for c in cmd[:6])
    if len(cmd) > 6:
        printable += f" … (+{len(cmd) - 6})"
    print(">", printable, flush=True)
    result = subprocess.run(cmd, **kwargs)
    if result.returncode != 0:
        raise SystemExit(f"Команда завершилась с кодом {result.returncode}: {printable}")


# ------------------------------------------------------------------ icon (PNG)
def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def make_icon(path: Path, size: int = 72) -> None:
    """Generate a small blue rounded-square icon with a white '>_' prompt."""
    cells = 24
    cell = size // cells
    bg = (31, 78, 121, 255)
    fg = (255, 255, 255, 255)
    transparent = (0, 0, 0, 0)
    # White ">_" prompt strokes in 24x24 grid (col, row).
    strokes: set[tuple[int, int]] = set()
    for i in range(6):
        for t in range(2):
            strokes.add((6 + i, 5 + i + t))      # '>' upper stroke
            strokes.add((6 + i, 17 - i - t))     # '>' lower stroke
    for x in range(13, 20):
        for y in (17, 18):
            strokes.add((x, y))                  # '_' bar
    radius = 5
    pixels = bytearray()
    for y in range(size):
        pixels.append(0)  # filter type: none
        gy = y // cell
        for x in range(size):
            gx = x // cell
            # rounded corners
            inside = True
            if gx < radius and gy < radius:
                inside = (radius - gx) ** 2 + (radius - gy) ** 2 <= radius * radius + 2
            elif gx >= cells - radius and gy < radius:
                inside = (gx - (cells - 1 - radius)) ** 2 + (radius - gy) ** 2 <= radius * radius + 2
            elif gx < radius and gy >= cells - radius:
                inside = (radius - gx) ** 2 + (gy - (cells - 1 - radius)) ** 2 <= radius * radius + 2
            elif gx >= cells - radius and gy >= cells - radius:
                inside = (gx - (cells - 1 - radius)) ** 2 + (gy - (cells - 1 - radius)) ** 2 <= radius * radius + 2
            color = fg if (inside and (gx, gy) in strokes) else (bg if inside else transparent)
            pixels.extend(color)
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
    png += _png_chunk(b"IDAT", zlib.compress(bytes(pixels), 9))
    png += _png_chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


# --------------------------------------------------------------------- signing
def ensure_keystore(jdk: Path, ks_dir: Path) -> None:
    ks_dir.mkdir(parents=True, exist_ok=True)
    keystore = ks_dir / "pocket-release.jks"
    pass_file = ks_dir / "keystore.pass"
    if keystore.exists():
        if not pass_file.exists():
            raise SystemExit(f"Есть {keystore}, но нет {pass_file} — восстановите пароль keystore.")
        return
    password = secrets.token_urlsafe(24)
    pass_file.write_text(password + "\n", encoding="utf-8")
    keytool = jdk / "bin" / "keytool.exe"
    run([
        str(keytool), "-genkeypair", "-v",
        "-keystore", str(keystore), "-storetype", "PKCS12",
        "-alias", KEY_ALIAS, "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
        "-storepass", password, "-keypass", password,
        "-dname", "CN=OpenCode Pocket, OU=Personal, O=Personal, C=RU",
    ])


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    jdk, sdk = find_toolchain()
    java = jdk / "bin" / "java.exe"
    javac = jdk / "bin" / "javac.exe"
    for tool in (java, javac):
        if not tool.exists():
            raise SystemExit(f"Не найден {tool}. Установите JDK 17 в {jdk} или задайте POCKET_JDK.")
    build_tools = find_build_tools(sdk)
    android_jar = find_platform_jar(sdk)
    aapt2 = build_tools / "aapt2.exe"
    zipalign = build_tools / "zipalign.exe"
    d8_jar = build_tools / "lib" / "d8.jar"
    apksigner_jar = build_tools / "lib" / "apksigner.jar"
    for tool in (aapt2, zipalign, d8_jar, apksigner_jar):
        if not tool.exists():
            raise SystemExit(f"Не найден инструмент {tool} (build-tools {build_tools.name}).")

    version_name, version_code = version_info()
    make_icon(RES_DIR / "drawable" / "ic_launcher.png")

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)
    gen_dir = BUILD_DIR / "gen"
    classes_dir = BUILD_DIR / "classes"
    dex_dir = BUILD_DIR / "dex"
    gen_dir.mkdir()
    classes_dir.mkdir()
    dex_dir.mkdir()

    # 1. Resources
    res_zip = BUILD_DIR / "res.zip"
    run([str(aapt2), "compile", "--dir", str(RES_DIR), "-o", str(res_zip)])
    base_apk = BUILD_DIR / "base.apk"
    run([
        str(aapt2), "link", "-o", str(base_apk),
        "-I", str(android_jar),
        "--manifest", str(MANIFEST),
        "--java", str(gen_dir),
        "--min-sdk-version", str(MIN_API),
        "--target-sdk-version", str(MIN_API),
        "--version-code", str(version_code),
        "--version-name", version_name,
        "--auto-add-overlay",
        str(res_zip),
    ])

    # 2. Java sources + generated R.java
    sources = sorted(str(p) for p in JAVA_DIR.rglob("*.java"))
    sources += sorted(str(p) for p in gen_dir.rglob("*.java"))
    run([
        str(javac),
        "-encoding", "UTF-8",
        "--release", "8",
        "-Xlint:-options",
        "-classpath", str(android_jar),
        "-d", str(classes_dir),
    ] + sources)

    # 3. DEX
    class_files = sorted(str(p) for p in classes_dir.rglob("*.class"))
    run([
        str(java), "-cp", str(d8_jar), "com.android.tools.r8.D8",
        "--release", "--min-api", str(MIN_API),
        "--lib", str(android_jar),
        "--output", str(dex_dir),
    ] + class_files)
    dex_file = dex_dir / "classes.dex"
    if not dex_file.exists():
        raise SystemExit("d8 не создал classes.dex")
    print(f"classes.dex: {dex_file.stat().st_size} bytes")

    # 4. Put classes.dex into the APK (keep compression types of aapt2 output)
    unaligned = BUILD_DIR / "unaligned.apk"
    with zipfile.ZipFile(base_apk, "r") as zin, zipfile.ZipFile(unaligned, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            zout.writestr(new_info, data)
        zout.write(dex_file, "classes.dex", compress_type=zipfile.ZIP_DEFLATED)

    aligned = BUILD_DIR / "aligned.apk"
    run([str(zipalign), "-f", "-p", "4", str(unaligned), str(aligned)])

    # 5. Sign (key is stored outside the repo: %LOCALAPPDATA%\Android\pocket-keystore)
    ks_dir = keystore_dir()
    ensure_keystore(jdk, ks_dir)
    keystore = ks_dir / "pocket-release.jks"
    ks_password = (ks_dir / "keystore.pass").read_text(encoding="utf-8").strip()
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_apk = DIST_DIR / f"opencode-pocket-{version_name}.apk"
    if out_apk.exists():
        out_apk.unlink()
    run([
        str(java), "-cp", str(apksigner_jar), "com.android.apksigner.ApkSignerTool", "sign",
        "--ks", str(keystore), "--ks-type", "PKCS12", "--ks-key-alias", KEY_ALIAS,
        "--ks-pass", "pass:" + ks_password,
        "--out", str(out_apk),
        str(aligned),
    ])
    run([
        str(java), "-cp", str(apksigner_jar), "com.android.apksigner.ApkSignerTool", "verify",
        "--verbose", str(out_apk),
    ], stdout=subprocess.DEVNULL)

    size = out_apk.stat().st_size
    digest = hashlib.sha256(out_apk.read_bytes()).hexdigest()
    print()
    print(f"APK: {out_apk}")
    print(f"Размер: {size} байт ({size / 1024:.1f} КБ)")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
