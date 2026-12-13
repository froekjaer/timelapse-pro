"""
TimeLapse Pro — Edge Image Injector
=====================================
Tager et Armbian/Ubuntu base-image og injicerer TimeLapse Pro edge-agenten
ind i root-partitionen. Producerer et flashbart .img.gz klar til SSD.

Kræver:
  - Docker Desktop (kører Linux VM — giver adgang til losetup inde i
    --privileged containers, selv på macOS)
  - curl eller wget til download af base-image
  - Nok diskplads: base-image (~600 MB) + rootfs (~400 MB) + output (~1 GB)

Flow:
  1. Download base-image for target (Armbian / Ubuntu Server) — cachet lokalt
  2. Udpak .xz/.gz til .img (bruges af losetup)
  3. Kør injection via Docker --privileged:
       - losetup + kpartx → mount root-partition
       - Udpak vores rootfs-tarball (kun timelapse-stier)
       - Injicér bootstrap.yaml (headend_url + batch bootstrap token)
       - Enable timelapse-bootstrap.service via symlink
       - umount + losetup detach
  4. Komprimér output til .img.gz
  5. SHA-256 + GPG-signér manifest

Brug fra Python:
  from headend.tools.inject_edge_image import inject_edge_image
  result = inject_edge_image(
      target="rpi4",
      rootfs_tar="/tmp/timelapse-edge-rpi4-20240614120000.rootfs.tar.gz",
      bootstrap_token="btk-abc123",
      headend_url="http://127.0.0.1:8000/api",
      progress_cb=print,
  )

Brug fra CLI:
  python inject_edge_image.py --target rpi4 \\
      --rootfs /tmp/timelapse-edge-rpi4-20240614120000.rootfs.tar.gz \\
      # token via TIMELAPSE_BOOTSTRAP_TOKEN env, never argv
"""

from __future__ import annotations

import gzip
import hashlib
import json
import lzma
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

# ── Helpers ───────────────────────────────────────────────────────────────────

def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _sign_manifest(
    manifest_json: str,
    gpg_key_id: str | None,
    progress: Callable[[str], None],
) -> tuple[str, str]:
    if not gpg_key_id:
        raise RuntimeError(
            "GPG release-nøgle mangler; flashbare Edge-images må ikke "
            "publiceres med hash-only trust"
        )
    tmp = ""
    try:
        gpg_home = os.environ.get("GNUPGHOME", os.path.expanduser("~/.gnupg"))
        gpg_env = {**os.environ, "GNUPGHOME": gpg_home, "GPG_TTY": ""}

        # Dræb eksisterende agent så en ny starter med allow-loopback-pinentry fra config
        subprocess.run(
            ["gpgconf", "--homedir", gpg_home, "--kill", "gpg-agent"],
            env=gpg_env, capture_output=True, timeout=5,
        )

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(manifest_json)
            tmp = f.name
        result = subprocess.run(
            ["gpg", "--homedir", gpg_home,
             "--batch", "--yes", "--armor",
             "--no-tty",
             "--pinentry-mode", "loopback",
             "--local-user", gpg_key_id,
             "--detach-sign", "--output", "-", tmp],
            capture_output=True, text=True, timeout=20,
            env=gpg_env,
        )
        if result.returncode == 0 and result.stdout.strip():
            progress(f"✅ GPG-signatur OK (nøgle {gpg_key_id[:16]}…)")
            return result.stdout.strip(), gpg_key_id
        raise RuntimeError(f"GPG-signering fejlede: {result.stderr[-300:]}")
    except Exception as exc:
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"GPG-signering utilgængelig: {exc}") from exc
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)


def _require_pinned_base_image(target: dict) -> str:
    target_id = str(target.get("id") or "unknown")
    expected = str(target.get("base_image", {}).get("sha256") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError(
            f"Base-image for target '{target_id}' mangler en valideret SHA-256. "
            "Registrér en versionsfast fil og checksum i target.yaml før build."
        )
    return expected


def _verify_base_image_archive(
    archive_path: Path,
    expected_sha256: str,
    progress: Callable[[str], None],
) -> None:
    actual = _sha256_file(archive_path)
    if actual != expected_sha256:
        raise RuntimeError(
            f"Base-image checksum matcher ikke for {archive_path.name}: "
            f"forventet {expected_sha256}, fik {actual}"
        )
    progress(f"✅ Base-image SHA-256 verificeret: {actual[:16]}…")


def _validate_bootstrap_token(token: str) -> None:
    if token and not re.fullmatch(r"[A-Za-z0-9._~-]{8,512}", token):
        raise ValueError(
            "Bootstrap-token indeholder ugyldige tegn eller har ugyldig længde"
        )


def _validate_headend_url(headend_url: str) -> str:
    """Enrollment carries a bootstrap token and returns an API token.

    Require HTTPS for any non-loopback Headend so individual provisioning
    material is never sent in clear text. Loopback HTTP stays allowed for
    local lab builds only.
    """
    parsed = urllib.parse.urlparse(str(headend_url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return str(headend_url).rstrip("/")
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}:
        return str(headend_url).rstrip("/")
    raise ValueError(
        "headend_url skal være HTTPS (kun loopback må bruge HTTP til lab): "
        f"{headend_url!r}"
    )


def _verify_rootfs_input(
    rootfs_path: Path,
    *,
    target: str,
    expected_sha256: str = "",
    expected_target: str = "",
) -> str:
    """Fail closed if the rootfs tarball is not the one that was built.

    The rootfs filename embeds its target; when the caller knows the
    signed rootfs SHA-256 / target (the Headend build pipeline does),
    both must match before anything is injected into a flashable image.
    """
    if expected_target and expected_target != target:
        raise ValueError(
            f"Rootfs-target {expected_target!r} matcher ikke image-target {target!r}"
        )
    if f"-{target}-" not in rootfs_path.name:
        raise ValueError(
            f"Rootfs-filnavn {rootfs_path.name!r} indeholder ikke target {target!r}; "
            "nægter at injicere et rootfs bygget til anden hardware"
        )
    actual = _sha256_file(rootfs_path)
    if expected_sha256 and actual != expected_sha256.lower():
        raise ValueError(
            f"Rootfs SHA-256 matcher ikke den signerede build: "
            f"forventet {expected_sha256}, fik {actual}"
        )
    return actual


def _validate_tunnel_settings(
    *,
    device_private_key: str,
    remote_port: int,
    headend_host: str,
    headend_port: int,
    headend_user: str,
) -> None:
    configured = bool(device_private_key or remote_port)
    if not configured:
        return
    if not device_private_key or not remote_port:
        raise ValueError("Reverse tunnel kræver både device-nøgle og remote port")
    if not headend_host or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", headend_host):
        raise ValueError("Reverse tunnel kræver et gyldigt Headend-hostnavn")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,31}", headend_user):
        raise ValueError("Reverse tunnel kræver en gyldig, dedikeret Headend-bruger")
    if not 1024 <= int(remote_port) <= 65535:
        raise ValueError("Reverse tunnel remote port skal være mellem 1024 og 65535")
    if int(headend_port) in {21, 22, 80, 443, 8080}:
        raise ValueError(
            "Headend tunnel-port må ikke bruge de reserverede porte "
            "21, 22, 80, 443 eller 8080"
        )
    if not 1024 <= int(headend_port) <= 65535:
        raise ValueError("Headend SSH-port skal være mellem 1024 og 65535")


def _validated_boot_overlays(target: dict) -> list[str]:
    """Return safe, de-duplicated board overlays from the signed target file."""
    raw = target.get("boot_overlays") or []
    if not isinstance(raw, list):
        raise ValueError("boot_overlays skal være en liste")
    overlays: list[str] = []
    for value in raw:
        overlay = str(value).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", overlay):
            raise ValueError(f"Ugyldigt boot overlay: {overlay!r}")
        if overlay not in overlays:
            overlays.append(overlay)
    return overlays


def _load_target(target_id: str, repo_root: Path) -> dict:
    path = repo_root / "headend" / "tools" / "hardware" / target_id / "target.yaml"
    if not path.exists():
        raise FileNotFoundError(f"target.yaml ikke fundet: {path}")
    return yaml.safe_load(path.read_text()) or {}


def _find_repo_root() -> Path:
    p = Path(__file__).resolve()
    for parent in p.parents:
        if (parent / ".git").exists():
            return parent
    return p.parent.parent.parent


# ── Download & cache base-image ───────────────────────────────────────────────

def _download_base_image(
    target: dict,
    cache_dir: Path,
    progress: Callable[[str], None],
) -> Path:
    """
    Downloader og cacher base-image for dette target.
    Returnerer sti til det udpakkede .img.

    Cacher i cache_dir/{target_id}/{filename} — downloader kun hvis ikke
    allerede til stede (eller sha256 ikke matcher).
    """
    base = target.get("base_image", {})
    url  = base.get("url")
    extract = base.get("extract", "xz")   # "xz" eller "gz"
    target_id = target.get("id", "unknown")
    expected_sha256 = _require_pinned_base_image(target)

    if not url:
        raise ValueError(f"Ingen base_image.url i target '{target_id}'")

    # ── Google Drive URL-detektion ───────────────────────────────────────────
    # Google Drive kræver bekræftelsestoken for store filer — brug gdown.
    _GDRIVE_PATTERNS = [
        r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)",
        r"drive\.google\.com/uc\?.*id=([a-zA-Z0-9_-]+)",
        r"drive\.usercontent\.google\.com/download\?.*id=([a-zA-Z0-9_-]+)",
    ]
    _gdrive_id = None
    for _pat in _GDRIVE_PATTERNS:
        _m = re.search(_pat, url)
        if _m:
            _gdrive_id = _m.group(1)
            break

    gdrive_filename = base.get("filename")   # kan sættes i target.yaml hvis kendt

    if _gdrive_id:
        # Google Drive download via gdown
        try:
            import gdown  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Python-pakken 'gdown' mangler på Headend. Installér den via "
                "det kontrollerede Headend-release, ikke dynamisk under build."
            ) from exc

        cache_subdir = cache_dir / target_id
        cache_subdir.mkdir(parents=True, exist_ok=True)

        # Hent filnavn fra Google Drive metadata hvis ikke sat i target.yaml
        if not gdrive_filename:
            progress(f"   Henter filnavn fra Google Drive (id={_gdrive_id})...")
            try:
                _info = gdown.download(
                    id=_gdrive_id, output=str(cache_subdir) + "/",
                    quiet=True, resume=True,
                )
                gdrive_filename = Path(_info).name if _info else None
            except Exception as _e:
                progress(f"   ⚠️  gdown metadata fejlede ({_e})")

        url_filename = gdrive_filename or f"orangepi4pro-image.img.xz"
        cached_compressed = cache_subdir / url_filename

        img_name = str(base.get("extracted_filename") or "")
        if not img_name:
            img_name = url_filename
            for ext in (".xz", ".gz", ".zst", ".7z"):
                if img_name.endswith(ext):
                    img_name = img_name[:-len(ext)]
                    break
            else:
                img_name = img_name if img_name.endswith(".img") else img_name + ".img"
            if not img_name.endswith(".img"):
                img_name = img_name + ".img"
        cached_img = cache_subdir / img_name

        # GO gate (2026-12-13, fund 3): the extracted .img in cache is NOT
        # covered by the archive checksum. Never return it as-is -- a
        # tampered/corrupt extraction would otherwise be signed into the
        # flashable image. Always re-extract from the verified archive.
        if cached_img.exists():
            cached_img.unlink()

        if not cached_compressed.exists():
            progress(f"⬇️  Downloader fra Google Drive (id={_gdrive_id})...")
            progress(f"   Kan tage flere minutter ved stor fil...")
            _dl = gdown.download(
                id=_gdrive_id,
                output=str(cached_compressed),
                quiet=False, resume=True,
            )
            if not _dl or not Path(_dl).exists():
                raise RuntimeError(f"gdown download fejlede for Google Drive id={_gdrive_id}")
            cached_compressed = Path(_dl)
            progress(f"✅ Download færdig: {cached_compressed.name}")
        else:
            progress(f"✅ Komprimeret image cachet: {cached_compressed.name}")

    else:
        # ── Normal HTTP-download ─────────────────────────────────────────────
        # Filnavn fra URL
        url_filename = url.split("/")[-1].split("?")[0]

        # Armbian rolling release URLs har ingen filendelse (fx Trixie_current_minimal).
        _KNOWN_EXTS = (".xz", ".gz", ".zst", ".7z", ".img", ".zip")
        if not any(url_filename.endswith(ext) for ext in _KNOWN_EXTS):
            progress(f"   URL mangler filendelse — søger faktisk filnavn via HEAD...")
            try:
                req = urllib.request.Request(url, method="HEAD")
                with urllib.request.urlopen(req, timeout=30) as resp:
                    cd = resp.headers.get("Content-Disposition", "")
                    m = re.search(r'filename=["\']?([^"\';\r\n]+)', cd)
                    if m:
                        url_filename = m.group(1).strip()
                        progress(f"   Content-Disposition filnavn: {url_filename}")
                    else:
                        inferred = resp.url.split("/")[-1].split("?")[0]
                        if inferred and "." in inferred:
                            url_filename = inferred
                            progress(f"   Faktisk filnavn (redirect-URL): {url_filename}")
            except Exception as exc:
                progress(f"   ⚠️  HEAD-request fejlede ({exc}) — bruger URL-stub som filnavn")

        cache_subdir = cache_dir / target_id
        cache_subdir.mkdir(parents=True, exist_ok=True)
        cached_compressed = cache_subdir / url_filename

        img_name = url_filename
        ext_stripped = False
        for ext in (".xz", ".gz", ".zst"):
            if img_name.endswith(ext):
                img_name = img_name[:-len(ext)]
                ext_stripped = True
                break
        if not ext_stripped:
            img_name = img_name + ".img"
        cached_img = cache_subdir / img_name

        # GO gate (2026-12-13, fund 3): the extracted .img in cache is NOT
        # covered by the archive checksum. Never return it as-is -- a
        # tampered/corrupt extraction would otherwise be signed into the
        # flashable image. Always re-extract from the verified archive.
        if cached_img.exists():
            cached_img.unlink()

        if not cached_compressed.exists():
            progress(f"⬇️  Downloader base-image: {url_filename}")
            progress(f"   URL: {url}")
            progress(f"   Kan tage flere minutter...")

            def _reporthook(count, block_size, total_size):
                if total_size > 0 and count % 200 == 0:
                    pct = min(100, int(count * block_size * 100 / total_size))
                    mb  = count * block_size // (1024 * 1024)
                    progress(f"   {pct}% ({mb} MB)...")

            urllib.request.urlretrieve(url, cached_compressed, _reporthook)
            progress(f"✅ Download færdig: {cached_compressed.name}")
        else:
            progress(f"✅ Komprimeret image cachet: {cached_compressed.name}")

    _verify_base_image_archive(cached_compressed, expected_sha256, progress)

    # Udpak — bruger Python lzma/gzip i stedet for subprocess for at undgå
    # platform-specifikke exit-kode problemer (macOS xz kræver .xz filendelse).
    size_compressed = cached_compressed.stat().st_size
    progress(f"📦 Udpakker {cached_compressed.name} ({size_compressed // (1024*1024)} MB komprimeret) → {cached_img.name}...")
    if extract == "xz":
        with lzma.open(str(cached_compressed), "rb") as fin, open(cached_img, "wb") as fout:
            shutil.copyfileobj(fin, fout)
    elif extract == "gz":
        with gzip.open(str(cached_compressed), "rb") as fin, open(cached_img, "wb") as fout:
            shutil.copyfileobj(fin, fout)
    elif extract == "zst":
        # Python mangler built-in zstd — brug subprocess zstd
        subprocess.run(
            ["zstd", "--decompress", "--stdout", str(cached_compressed)],
            stdout=open(cached_img, "wb"), check=True,
        )
    elif extract == "7z":
        try:
            import py7zr  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Python-pakken 'py7zr' mangler på Headend. Installér den via "
                "det kontrollerede Headend-release, ikke dynamisk under build."
            ) from exc
        progress(f"   Udpakker .7z (kan tage et øjeblik)...")
        with py7zr.SevenZipFile(str(cached_compressed), mode="r") as zf:
            names = zf.getnames()
            # Find .img filen i arkivet
            img_entries = [n for n in names if n.endswith(".img")]
            if not img_entries:
                raise RuntimeError(f"Ingen .img fil fundet i {cached_compressed.name}: {names}")
            img_entry = img_entries[0]
            progress(f"   Udpakker: {img_entry}")
            zf.extract(targets=[img_entry], path=str(cache_subdir))
        # Flyt til forventet sti hvis nødvendigt
        extracted = cache_subdir / img_entry
        if extracted != cached_img:
            extracted.rename(cached_img)
    else:
        raise ValueError(f"Ukendt extract-format: {extract}")

    if not cached_img.exists():
        raise FileNotFoundError(f"Forventet udpakket image ikke fundet: {cached_img}")

    size_mb = cached_img.stat().st_size // (1024 * 1024)
    progress(f"✅ Base-image udpakket: {cached_img.name} ({size_mb} MB)")
    return cached_img


# ── Injection via Docker --privileged ─────────────────────────────────────────

_INJECT_SCRIPT = r"""#!/bin/bash
# TimeLapse injection script — kører inde i privileged Docker container
set -euo pipefail

BASE_IMG="/work/base.img"
ROOTFS_TAR="/work/rootfs.tar.gz"
BOOTSTRAP_YAML="/work/bootstrap.yaml"
# OFFSET_BYTES sættes af Python (MBR-parsing) og sendes som env-var.
# Ingen eksterne tools nødvendig i containeren.

echo "[inject] Monterer root-partition..."
# OFFSET_BYTES er beregnet af Python (_read_partition_offset) og sendt som env-var.
# Ingen sfdisk/fdisk/partscan nødvendig — vi bruger Python-resultatet direkte.
mkdir -p /mnt/root
MOUNT_LOOP=""

if [ -n "${OFFSET_BYTES:-}" ] && [ "${OFFSET_BYTES:-0}" -gt 0 ] 2>/dev/null; then
    echo "[inject] Python-beregnet offset: ${OFFSET_BYTES} bytes"
    TEST_LOOP=$(losetup -f --show --offset "${OFFSET_BYTES}" "$BASE_IMG")
    if mount -t ext4 "$TEST_LOOP" /mnt/root 2>/dev/null; then
        echo "[inject] ✓ Monteret ved offset ${OFFSET_BYTES} bytes"
        MOUNT_LOOP="$TEST_LOOP"
    else
        losetup -d "$TEST_LOOP" 2>/dev/null || true
        echo "[inject]   ADVARSEL: offset-mount fejlede — prøver fallback-offsets..."
    fi
fi

# Fallback: kendte offsets for Ubuntu 22.04 RPi4 preinstalled image
if [ -z "$MOUNT_LOOP" ]; then
    for FALLBACK_OFFSET in 537919488 538968064 1048576; do
        echo "[inject] Prøver fallback offset ${FALLBACK_OFFSET} bytes..."
        TEST_LOOP=$(losetup -f --show --offset "${FALLBACK_OFFSET}" "$BASE_IMG")
        if mount -t ext4 "$TEST_LOOP" /mnt/root 2>/dev/null; then
            echo "[inject] ✓ Monteret ved fallback offset ${FALLBACK_OFFSET} bytes"
            MOUNT_LOOP="$TEST_LOOP"
            break
        else
            losetup -d "$TEST_LOOP" 2>/dev/null || true
        fi
    done
fi

if [ -z "$MOUNT_LOOP" ]; then
    echo "[inject] FEJL: Kunne ikke mounte root-partition som ext4"
    losetup -l 2>/dev/null || true
    exit 1
fi

# ── Opret mappestruktur ──────────────────────────────────────────────────────
echo "[inject] Opretter timelapse mappestruktur..."
mkdir -p /mnt/root/opt/timelapse/edge
mkdir -p /mnt/root/opt/timelapse/venv
mkdir -p /mnt/root/etc/timelapse/device_keys
mkdir -p /mnt/root/etc/timelapse/certs
mkdir -p /mnt/root/data
mkdir -p /mnt/root/run/timelapse

# ── Board overlays ──────────────────────────────────────────────────────────
# Orange Pi's vendor image keeps DT overlays in /boot/orangepiEnv.txt. Merge
# target-required overlays idempotently so existing vendor/hardware overlays
# are preserved. Values are validated by Python before entering this script.
if [ -n "${BOOT_OVERLAYS:-}" ]; then
    BOOT_ENV=/mnt/root/boot/orangepiEnv.txt
    if [ ! -f "$BOOT_ENV" ]; then
        echo "[inject] FEJL: boot overlays krævet, men $BOOT_ENV mangler" >&2
        exit 1
    fi
    EXISTING_OVERLAYS=$(awk -F= '$1 == "overlays" {print $2}' "$BOOT_ENV" | tail -1 | tr ',' ' ')
    MERGED_OVERLAYS=""
    for OVERLAY in $EXISTING_OVERLAYS $BOOT_OVERLAYS; do
        case " $MERGED_OVERLAYS " in
            *" $OVERLAY "*) ;;
            *) MERGED_OVERLAYS="${MERGED_OVERLAYS:+$MERGED_OVERLAYS }$OVERLAY" ;;
        esac
    done
    BOOT_ENV_TMP="${BOOT_ENV}.timelapse.tmp"
    awk '$0 !~ /^overlays=/' "$BOOT_ENV" > "$BOOT_ENV_TMP"
    printf 'overlays=%s\n' "$MERGED_OVERLAYS" >> "$BOOT_ENV_TMP"
    cat "$BOOT_ENV_TMP" > "$BOOT_ENV"
    rm -f "$BOOT_ENV_TMP"
    echo "[inject] Boot overlays: $MERGED_OVERLAYS"
fi

# ── Udpak VORES rootfs (kun timelapse-stier) ────────────────────────────────
# Vi bevarer base-imagets kernel, bootloader og system-filer.
# Kun /opt/timelapse/, /etc/timelapse/, /etc/systemd/system/timelapse-* udpakkes.
echo "[inject] Udpakker TimeLapse filer fra rootfs..."

# List indhold i tar for debugging
echo "[inject] Rootfs indhold (timelapse-relaterede stier):"
tar -tzf "$ROOTFS_TAR" 2>/dev/null | grep -E "^(opt/timelapse|etc/timelapse|etc/systemd/system/timelapse)" | head -30 || true

# Udpak timelapse-specifikke stier
for TAR_PATH in \
    "opt/timelapse" \
    "etc/timelapse" \
    "etc/systemd/system/timelapse-edge.service" \
    "etc/systemd/system/timelapse-bootstrap.service" \
    "etc/systemd/system/timelapse-bt-pan.service" \
    "etc/systemd/system/timelapse-bt-agent.service" \
    "etc/systemd/system/timelapse-ble-technician.service" \
    "etc/systemd/system/timelapse-captive.service" \
    "etc/systemd/system/timelapse-wifi-ap.service" \
    "etc/systemd/system/timelapse-totp.service" \
    "etc/systemd/system/timelapse-timesync.service" \
    "etc/systemd/system/timelapse-timesync.timer" \
    "etc/systemd/system/timelapse-watchdog.service" \
    "etc/systemd/system/timelapse-app-update-guard.service" \
    "etc/systemd/system/timelapse-system-baseline.service" \
    "etc/systemd/system/timelapse-bt-address.service" \
    "etc/systemd/system/timelapse-nightly-reboot.service" \
    "etc/systemd/system/timelapse-nightly-reboot.timer"
do
    echo "[inject] Udpakker: $TAR_PATH"
    tar -xzf "$ROOTFS_TAR" -C /mnt/root \
        --strip-components=0 \
        "$TAR_PATH" 2>/dev/null && echo "[inject]   OK: $TAR_PATH" || \
        echo "[inject]   (ikke fundet i tar — springer over)"
done

# ── gphoto2/libgphoto2 source build (2026-10-01) ────────────────────────────
# Files only (no directory members): listing a directory AND its children
# makes `tar -T` report the children as "Not found" and exit non-zero.
# Dockerfile.edge builds libgphoto2 2.5.34 + gphoto2 2.5.32 into /usr/local
# (deploy/edge/install_gphoto2_from_source.sh) because the Jammy base only has
# 2.5.27 (no Nikon Z30). Only timelapse paths were copied above, so carry the
# source build and its udev rules/hwdb over into the vendor base image too.
# Only for targets whose baseline includes gphoto2 (extra_packages). The
# common injector also serves rpi4/rpi5/orangepi-pc-plus, whose vendor bases
# do not carry the Ubuntu runtime set; they keep the base image's gphoto2.
if ! echo " ${EXTRA_PACKAGES:-} " | grep -q " gphoto2 "; then
    echo "[inject] gphoto2 ikke i target-baseline — source-build injiceres ikke"
    GPHOTO_PATHS=""
else
echo "[inject] Udpakker gphoto2/libgphoto2 (source-build) fra rootfs..."
GPHOTO_PATHS="$(tar -tzf "$ROOTFS_TAR" 2>/dev/null | grep -E '^(usr/local/bin/gphoto2$|usr/local/lib/libgphoto2|usr/local/share/libgphoto2|etc/udev/rules\.d/60-libgphoto2-local\.rules$|etc/udev/hwdb\.d/20-libgphoto2-local\.hwdb$)' | grep -v '/$' || true)"
if [ -n "$GPHOTO_PATHS" ]; then
    printf '%s\n' "$GPHOTO_PATHS" > /tmp/gphoto-paths.txt
    tar -xzf "$ROOTFS_TAR" -C /mnt/root -T /tmp/gphoto-paths.txt
    ldconfig -r /mnt/root 2>/dev/null || true
    if command -v systemd-hwdb >/dev/null 2>&1; then systemd-hwdb --root=/mnt/root update 2>/dev/null || true; fi
    GP_MISSING=""
    for LIB in libusb-1.0.so.0 libexif.so.12 libltdl.so.7 libpopt.so.0 libjpeg.so.8 libreadline.so.8; do
        ls /mnt/root/usr/lib/*-linux-gnu*/"$LIB" /mnt/root/lib/*-linux-gnu*/"$LIB" >/dev/null 2>&1 || GP_MISSING="$GP_MISSING $LIB"
    done
    if [ -n "$GP_MISSING" ]; then
        # Fail closed: an image whose /usr/local/bin/gphoto2 cannot start must
        # not be compressed and signed (inventory would still call it a source
        # build and suppress the missing-package drift).
        echo "[inject]   FEJL: base-imaget mangler runtime-biblioteker til gphoto2:$GP_MISSING — imaget bygges ikke" >&2
        exit 1
    fi
    echo "[inject]   OK: $(printf '%s\n' "$GPHOTO_PATHS" | wc -l | tr -d ' ') gphoto2-stier (libgphoto2 source-build)"
else
    echo "[inject]   ADVARSEL: ingen gphoto2 source-build i rootfs — imaget beholder base-imagets gphoto2"
fi
fi

# ── Bootstrap config ──────────────────────────────────────────────────────────
echo "[inject] Injicerer bootstrap.yaml..."
cp "$BOOTSTRAP_YAML" /mnt/root/etc/timelapse/bootstrap.yaml
chmod 600 /mnt/root/etc/timelapse/bootstrap.yaml

# The image receives a unique, camera-bound break-glass TOTP secret. There is
# deliberately no shared factory default.
BT_TOTP_SECRET="$(cat /work/bt-totp-secret)"
cat > /mnt/root/etc/timelapse/bt-config.yaml << EOF
totp:
  secret: ${BT_TOTP_SECRET:?missing unique device TOTP secret}
  sid: ${BT_TOTP_SID:?missing device TOTP identifier}
management:
  enable_interactive_shell: ${INTERACTIVE_SHELL_ENABLED:-false}
  cert_file: /etc/timelapse/certs/mgmt.crt
  key_file: /etc/timelapse/certs/mgmt.key
EOF
chmod 600 /mnt/root/etc/timelapse/bt-config.yaml

# Local management is issued by the central Edge CA before the image leaves
# the office.  The private key is copied through the privileged build
# container as a temporary file, never exposed as a Docker environment value.
if [[ -n "${LOCAL_MGMT_HOSTNAME:-}" ]]; then
    test -s /work/local-mgmt.crt
    test -s /work/local-mgmt.key
    test -s /work/edge-local-ca.crt
    install -m 0644 /work/local-mgmt.crt /mnt/root/etc/timelapse/certs/mgmt.crt
    install -m 0600 /work/local-mgmt.key /mnt/root/etc/timelapse/certs/mgmt.key
    install -m 0644 /work/edge-local-ca.crt /mnt/root/etc/timelapse/certs/edge-local-ca.crt
    echo "${LOCAL_MGMT_HOSTNAME%.local}" > /mnt/root/etc/hostname
    echo "[inject] CA-udstedt lokal TLS installeret for ${LOCAL_MGMT_HOSTNAME}"
fi

# ── Timelapse bruger ──────────────────────────────────────────────────────────
if ! grep -q "^timelapse:" /mnt/root/etc/passwd 2>/dev/null; then
    echo "[inject] Opretter timelapse bruger..."
    echo "timelapse:x:1001:1001:TimeLapse Pro,,,:/home/timelapse:/bin/bash" \
        >> /mnt/root/etc/passwd
    echo "timelapse:!:1001:" >> /mnt/root/etc/group
    mkdir -p /mnt/root/home/timelapse
fi

# ── Emergency-bruger (break-glass, password-baseret, 2026-08-25) ──────────────
# Password leveres af Headend via BreakGlassAccount-checkout + den konsoliderede
# sync poll (headend/edge_sync.py "break_glass" felt, edge/agent.py::
# _apply_break_glass_password) — samme selvhelbredende mønster som denne fil
# ikke selv genkører for allerede-provisionerede enheder, se
# edge/agent.py::_repair_emergency_breakglass_account() for den vej. UID 1002
# reserveres her for konsistens med de to eksisterende live-enheder.
if ! grep -q "^emergency:" /mnt/root/etc/passwd 2>/dev/null; then
    echo "[inject] Opretter emergency (break-glass) bruger..."
    echo "emergency:x:1002:1002:TimeLapse Pro break-glass emergency access:/home/emergency:/opt/timelapse/edge/scripts/breakglass_shell_wrapper.sh" \
        >> /mnt/root/etc/passwd
    echo "emergency:!:1002:" >> /mnt/root/etc/group
    mkdir -p /mnt/root/home/emergency
    # Password sættes IKKE her — leveres af Headend ved første checkout via
    # den normale sync-kanal. Kontoen findes, men er login-uduelig indtil da.
    if [ -f /mnt/root/etc/shadow ]; then
        sed -i '/^emergency:/d' /mnt/root/etc/shadow
        echo "emergency:!:19000:0:99999:7:::" >> /mnt/root/etc/shadow
    fi
    # Fuld, ubegrænset sudo med vilje (Peter, 2026-08-05: "Break-The-Glass
    # virkelig er hvad ordet siger. Ingen begrænsninger"). Kompenserende
    # kontrol er fuld session-optagelse (breakglass_shell_wrapper.sh), ikke
    # adgangsbegrænsning.
    mkdir -p /mnt/root/etc/sudoers.d
    cat > /mnt/root/etc/sudoers.d/timelapse-breakglass << 'SUDOERS_EOF'
emergency ALL=(ALL) NOPASSWD:ALL
SUDOERS_EOF
    chmod 440 /mnt/root/etc/sudoers.d/timelapse-breakglass
    mkdir -p /mnt/root/var/log.hdd/timelapse/breakglass/sessions
    : > /mnt/root/var/log.hdd/timelapse/breakglass/pending_events.jsonl
fi

# ── Servicetekniker-bruger (RBAC-scopede tekniker-nøgler, 2026-08-19/21) ───────
# Ingen lokal password — al adgang sker via sshd's AuthorizedKeysCommand
# (edge/scripts/technician_authorized_keys.py), der dynamisk resolver hvilke
# personlige nøgler der er gyldige for denne enhed lige nu. Se
# Dokumentation/HANDOVER_LOG.md 2026-08-19/21. IKKE break-glass — det er den
# separate emergency-konto ovenfor. UID 1002 er brugt af emergency; find et
# reelt ledigt UID for servicetekniker fremfor at antage 1003 er frit.
if ! grep -q "^servicetekniker:" /mnt/root/etc/passwd 2>/dev/null; then
    echo "[inject] Opretter servicetekniker bruger..."
    SVCTECH_UID=1003
    while grep -q ":${SVCTECH_UID}:${SVCTECH_UID}:" /mnt/root/etc/passwd 2>/dev/null \
       || grep -q "^[^:]*:[^:]*:${SVCTECH_UID}:" /mnt/root/etc/passwd 2>/dev/null; do
        SVCTECH_UID=$((SVCTECH_UID + 1))
    done
    echo "[inject]   Bruger UID/GID ${SVCTECH_UID}"
    echo "servicetekniker:x:${SVCTECH_UID}:${SVCTECH_UID}:TimeLapse Pro Servicetekniker,,,:/home/servicetekniker:/bin/bash" \
        >> /mnt/root/etc/passwd
    echo "servicetekniker:!:${SVCTECH_UID}:" >> /mnt/root/etc/group
    mkdir -p /mnt/root/home/servicetekniker
    # Låst password — pubkey-only, udelukkende via AuthorizedKeysCommand.
    if [ -f /mnt/root/etc/shadow ]; then
        sed -i '/^servicetekniker:/d' /mnt/root/etc/shadow
        echo "servicetekniker:!:19000:0:99999:7:::" >> /mnt/root/etc/shadow
    fi
    # Snævert scoped NOPASSWD sudo — kun bootstrap_cli.py, aldrig blanket sudo
    # (i modsætning til den nuværende orangepi-konto). bootstrap_cli.py gater
    # selv farlige operationer bag Service Sessions/EdgeServiceGrant.
    mkdir -p /mnt/root/etc/sudoers.d
    cat > /mnt/root/etc/sudoers.d/servicetekniker << 'SUDOERS_EOF'
servicetekniker ALL=(root) NOPASSWD: /opt/timelapse/venv/bin/python3 /opt/timelapse/edge/tools/bootstrap_cli.py*
SUDOERS_EOF
    chmod 440 /mnt/root/etc/sudoers.d/servicetekniker
fi

# ── Aktiver timelapse-bootstrap.service ──────────────────────────────────────
echo "[inject] Aktiverer timelapse-bootstrap.service..."
WANTS_DIR=/mnt/root/etc/systemd/system/multi-user.target.wants
mkdir -p "$WANTS_DIR"

BOOTSTRAP_SVC=/mnt/root/etc/systemd/system/timelapse-bootstrap.service
if [ -f "$BOOTSTRAP_SVC" ]; then
    ln -sf /etc/systemd/system/timelapse-bootstrap.service \
        "$WANTS_DIR/timelapse-bootstrap.service"
    echo "[inject]   timelapse-bootstrap.service aktiveret"
else
    echo "[inject]   ADVARSEL: timelapse-bootstrap.service ikke fundet i rootfs"
    echo "[inject]   Skriver fallback service..."
    cat > "$BOOTSTRAP_SVC" << 'EOF'
[Unit]
Description=TimeLapse Pro — First-boot Enrollment Agent
After=network-online.target
Wants=network-online.target
Before=timelapse-edge.service
ConditionPathExists=!/etc/timelapse/.enrolled

[Service]
Type=oneshot
RemainAfterExit=no
User=root
WorkingDirectory=/opt/timelapse/edge
ExecStart=/opt/timelapse/venv/bin/python /opt/timelapse/edge/scripts/bootstrap_agent.py
TimeoutStartSec=600
StandardOutput=journal
StandardError=journal
SyslogIdentifier=timelapse-bootstrap
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF
    ln -sf /etc/systemd/system/timelapse-bootstrap.service \
        "$WANTS_DIR/timelapse-bootstrap.service"
fi

# First boot must include the complete local technician surface. Previously
# these signed unit files were built but not copied into flashable images.
for UNIT in timelapse-bt-pan.service timelapse-bt-agent.service timelapse-ble-technician.service timelapse-captive.service timelapse-wifi-ap.service timelapse-totp.service; do
    if [ -f "/mnt/root/etc/systemd/system/$UNIT" ]; then
        ln -sf "/etc/systemd/system/$UNIT" "$WANTS_DIR/$UNIT"
        echo "[inject]   $UNIT aktiveret"
    else
        echo "[inject]   ADVARSEL: $UNIT mangler i rootfs"
    fi
done
# System baseline (2026-10-04): watchdog, baseline, unique BT address, and the
# timers (timesync, nightly reboot) — the same set app updates manage.
TIMERS_WANTS_DIR=/mnt/root/etc/systemd/system/timers.target.wants
mkdir -p "$TIMERS_WANTS_DIR"
for UNIT in timelapse-watchdog.service timelapse-system-baseline.service timelapse-bt-address.service timelapse-app-update-guard.service; do
    if [ -f "/mnt/root/etc/systemd/system/$UNIT" ]; then
        ln -sf "/etc/systemd/system/$UNIT" "$WANTS_DIR/$UNIT"
        echo "[inject]   $UNIT aktiveret"
    else
        echo "[inject]   ADVARSEL: $UNIT mangler i rootfs"
    fi
done
for UNIT in timelapse-timesync.timer timelapse-nightly-reboot.timer; do
    if [ -f "/mnt/root/etc/systemd/system/$UNIT" ]; then
        ln -sf "/etc/systemd/system/$UNIT" "$TIMERS_WANTS_DIR/$UNIT"
        echo "[inject]   $UNIT aktiveret"
    else
        echo "[inject]   ADVARSEL: $UNIT mangler i rootfs"
    fi
done

# ── WiFi konfiguration ───────────────────────────────────────────────────────
# WIFI_METHOD/WIFI_SSID/WIFI_COUNTRY via env; the password itself is a
# short-lived file (never a Docker env value inspectable via docker inspect).
WIFI_PASSWORD=""
if [ -f /work/wifi-password ]; then WIFI_PASSWORD="$(cat /work/wifi-password)"; fi
if [ -n "${WIFI_SSID:-}" ] && [ -n "${WIFI_PASSWORD:-}" ]; then
    WIFI_COUNTRY="${WIFI_COUNTRY:-DK}"
    echo "[inject] Konfigurerer WiFi (SSID: ${WIFI_SSID}, metode: ${WIFI_METHOD:-wpa_supplicant})..."

    if [ "${WIFI_METHOD:-wpa_supplicant}" = "netplan" ]; then
        # Ubuntu/netplan metode
        mkdir -p /mnt/root/etc/netplan
        cat > /mnt/root/etc/netplan/60-wifi.yaml << NETPLAN_EOF
network:
  version: 2
  renderer: networkd
  wifis:
    wlan0:
      dhcp4: true
      dhcp6: false
      regulatory-domain: ${WIFI_COUNTRY}
      access-points:
        "${WIFI_SSID}":
          password: "${WIFI_PASSWORD}"
NETPLAN_EOF
        chmod 600 /mnt/root/etc/netplan/60-wifi.yaml
        echo "[inject]   WiFi netplan skrevet: /etc/netplan/60-wifi.yaml"

    else
        # wpa_supplicant metode (Debian + Ubuntu fallback)
        mkdir -p /mnt/root/etc/wpa_supplicant
        cat > /mnt/root/etc/wpa_supplicant/wpa_supplicant.conf << WPA_EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=${WIFI_COUNTRY}

network={
    ssid="${WIFI_SSID}"
    psk="${WIFI_PASSWORD}"
    key_mgmt=WPA-PSK
    scan_ssid=1
}
WPA_EOF
        chmod 600 /mnt/root/etc/wpa_supplicant/wpa_supplicant.conf
        echo "[inject]   WiFi wpa_supplicant.conf skrevet"

        # Aktivér wpa_supplicant service hvis systemd er tilgængeligt
        WANTS_DIR2=/mnt/root/etc/systemd/system/multi-user.target.wants
        mkdir -p "$WANTS_DIR2"
        if [ -f /mnt/root/lib/systemd/system/wpa_supplicant@.service ]; then
            ln -sf /lib/systemd/system/wpa_supplicant@.service \
                "$WANTS_DIR2/wpa_supplicant@wlan0.service" 2>/dev/null || true
            echo "[inject]   wpa_supplicant@wlan0.service aktiveret"
        fi
    fi
else
    echo "[inject] Ingen WiFi konfiguration (WIFI_SSID ikke sat)"
fi

# ── SSH authorized_keys (headend → edge) ─────────────────────────────────────
if [ -n "${HEADEND_SSH_PUBLIC_KEY:-}" ]; then
    echo "[inject] Injecterer headend public key i authorized_keys..."

    # 1) Brugere der allerede eksisterer i /etc/passwd (Armbian, OrangePi, ældre RPi OS)
    for USER_HOME in /mnt/root/home/timelapse /mnt/root/home/pi /mnt/root/home/ubuntu /mnt/root/home/orangepi; do
        USERNAME=$(basename "$USER_HOME")
        UID_ENTRY=$(grep -E "^${USERNAME}:" /mnt/root/etc/passwd 2>/dev/null | cut -d: -f3 || true)
        if [ -n "$UID_ENTRY" ]; then
            mkdir -p "$USER_HOME/.ssh"
            grep -qxF "${HEADEND_SSH_PUBLIC_KEY}" "$USER_HOME/.ssh/authorized_keys" 2>/dev/null \
                || echo "${HEADEND_SSH_PUBLIC_KEY}" >> "$USER_HOME/.ssh/authorized_keys"
            chmod 700 "$USER_HOME/.ssh"
            chmod 600 "$USER_HOME/.ssh/authorized_keys"
            chown -R "${UID_ENTRY}:${UID_ENTRY}" "$USER_HOME/.ssh" 2>/dev/null || true
            echo "[inject]   Key tilføjet for '${USERNAME}' (uid ${UID_ENTRY}): $USER_HOME/.ssh/authorized_keys"
        fi
    done

    # 2) Cloud-init (Ubuntu preinstalled) — opretter ubuntu-brugeren med nøglen
    #    ved første boot, selv om /home/ubuntu endnu ikke eksisterer i raw-imaget.
    if [ -d /mnt/root/etc/cloud ]; then
        mkdir -p /mnt/root/etc/cloud/cloud.cfg.d
        cat > /mnt/root/etc/cloud/cloud.cfg.d/99-timelapse-ssh.cfg << CLOUDINIT_EOF
#cloud-config
# Tilføjet af TimeLapse Pro inject — giver headend SSH adgang til ubuntu-bruger
users:
  - default
  - name: ubuntu
    ssh_authorized_keys:
      - ${HEADEND_SSH_PUBLIC_KEY}
CLOUDINIT_EOF
        echo "[inject]   Cloud-init 99-timelapse-ssh.cfg skrevet (ubuntu user vil få headend key ved boot)"

        # NetworkManager: styr KUN modem-interfaces — lad netplan håndtere eth0/wlan0
        mkdir -p /mnt/root/etc/NetworkManager/conf.d
        cat > /mnt/root/etc/NetworkManager/conf.d/10-timelapse-unmanaged.conf << 'NM_CONF_EOF'
[keyfile]
unmanaged-devices=interface-name:eth*,interface-name:wlan*,interface-name:lo
NM_CONF_EOF
        echo "[inject]   NetworkManager konfigureret (styrer kun modem, ikke eth/wlan)"
    fi
fi

# ── Hardwarekonfiguration ────────────────────────────────────────────────────
# Softwarepakker installeres aldrig fra internettet på Edge. Manglende pakker
# leveres efter enrollment som Headend-signerede offline artifacts.
if echo "${EXTRA_PACKAGES:-}" | grep -q gpsd; then
    mkdir -p /mnt/root/etc/default
    cat > /mnt/root/etc/default/gpsd << 'GPSD_EOF'
# TimeLapse Pro — gpsd konfiguration
START_DAEMON="true"
GPSD_OPTIONS="-n"
DEVICES="/dev/ttyACM0"
USBAUTO="true"
GPSD_SOCKET="/var/run/gpsd.sock"
GPSD_EOF
    echo "[inject]   gpsd konfigureret (/dev/ttyACM0), hvis pakken findes i base eller offline bundle"
fi

# ── Device SSH private key (edge → headend reverse tunnel) ───────────────────
DEVICE_SSH_PRIVATE_KEY=""
if [ -f /work/device-ssh-private-key ]; then DEVICE_SSH_PRIVATE_KEY="$(cat /work/device-ssh-private-key)"; fi
if [ -n "${DEVICE_SSH_PRIVATE_KEY:-}" ] && [ -n "${SSH_TUNNEL_PORT:-}" ]; then
    echo "[inject] Injecterer device SSH private key til reverse tunnel..."
    mkdir -p /mnt/root/etc/timelapse/device_keys
    printf '%s\n' "${DEVICE_SSH_PRIVATE_KEY}" > /mnt/root/etc/timelapse/device_keys/id_ed25519
    chmod 600 /mnt/root/etc/timelapse/device_keys/id_ed25519

    # Tunnel ownership belongs to edge/agent.py.  The historical standalone
    # autossh unit was a competing authority and could fail independently
    # (or reintroduce StrictHostKeyChecking=accept-new) on a fresh image.
    rm -f /mnt/root/etc/systemd/system/timelapse-ssh-tunnel.service \
          /mnt/root/etc/systemd/system/multi-user.target.wants/timelapse-ssh-tunnel.service
    echo "[inject]   Agent-owned SSH tunnel retained; legacy unit removed"
fi

# ── Unique machine-id per device ─────────────────────────────────────────────
# The Orange Pi base image ships a fixed /etc/machine-id (Edge2 still had the
# base image's from 2025-06-12), so every flashed Edge shared it (DHCP client
# id, journald, D-Bus). An empty file makes systemd generate a fresh one on
# first boot (2026-10-04).
: > /mnt/root/etc/machine-id
rm -f /mnt/root/var/lib/dbus/machine-id
ln -sf /etc/machine-id /mnt/root/var/lib/dbus/machine-id 2>/dev/null || true
echo "[inject] machine-id nulstillet (genereres ved første boot)"

# ── SSH hardening ─────────────────────────────────────────────────────────────
SSHD_CONFIG=/mnt/root/etc/ssh/sshd_config
if [ -f "$SSHD_CONFIG" ]; then
    echo "[inject] SSH hardening..."
    sed -i \
        -e 's/^#\?PermitRootLogin.*/PermitRootLogin no/' \
        -e 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' \
        "$SSHD_CONFIG"

    # Ubuntu preinstalled image har cloud-img-override der underkender ovenstående.
    # Fjern eller overskriv den så vores sshd_config faktisk gælder.
    SSHD_CONF_D=/mnt/root/etc/ssh/sshd_config.d
    if [ -f "$SSHD_CONF_D/60-cloudimg-settings.conf" ]; then
        rm -f "$SSHD_CONF_D/60-cloudimg-settings.conf"
        echo "[inject]   Fjernet cloud-img SSH override (60-cloudimg-settings.conf)"
    fi
    # Sørg for ingen anden fil i sshd_config.d sætter PasswordAuthentication
    for f in "$SSHD_CONF_D"/*.conf; do
        [ -f "$f" ] || continue
        sed -i 's/^PasswordAuthentication.*/# &/' "$f" 2>/dev/null || true
    done

    # Servicetekniker: pubkey-only via AuthorizedKeysCommand, resolved
    # dynamically per-device from RBAC-replicated technician keys (never a
    # static file). Must stay a Match block appended at file end — anything
    # after a Match applies only within it, so this can never accidentally
    # widen global sshd policy. See edge/scripts/technician_authorized_keys.py.
    if ! grep -q "^Match User servicetekniker$" "$SSHD_CONFIG" 2>/dev/null; then
        cat >> "$SSHD_CONFIG" << 'SSHD_MATCH_EOF'

Match User servicetekniker
    AuthorizedKeysCommand /usr/bin/python3 /opt/timelapse/edge/scripts/technician_authorized_keys.py %u
    AuthorizedKeysCommandUser nobody
    PasswordAuthentication no
SSHD_MATCH_EOF
        echo "[inject]   sshd Match-blok for servicetekniker tilføjet"
    fi

    # Emergency: password-baseret break-glass — global PasswordAuthentication
    # no ovenfor gælder ikke her, kun for denne ene konto.
    if ! grep -q "^Match User emergency$" "$SSHD_CONFIG" 2>/dev/null; then
        cat >> "$SSHD_CONFIG" << 'SSHD_MATCH_EOF'

Match User emergency
    PasswordAuthentication yes
SSHD_MATCH_EOF
        echo "[inject]   sshd Match-blok for emergency tilføjet"
    fi
fi

# ── Clone / identity hardening (2026-12-13 GO review, fund 6) ───────────────
# A flashable image is built for ONE physical Edge (expected_device_id).
# Strip anything that would let a cloned medium reuse another device's
# identity: vendor SSH host keys (regenerated by sshd/ssh-keygen on first
# boot where absent -- verified in acceptance test), enrollment markers
# and per-device tokens that may have leaked into a base/rootfs.
rm -f /mnt/root/etc/ssh/ssh_host_*_key /mnt/root/etc/ssh/ssh_host_*_key.pub
rm -f /mnt/root/etc/timelapse/.enrolled \
      /mnt/root/etc/timelapse/node-agent.conf \
      /mnt/root/opt/timelapse/edge/api_token.txt \
      /mnt/root/opt/timelapse/edge/bootstrap.yaml
echo "[inject] SSH host keys + enrollment state fjernet (unik identitet ved første boot)"
# Lock vendor account passwords (known factory defaults). Pubkey login
# for the Headend key above keeps working; password auth is already off
# globally except the emergency break-glass account.
if [ -f /mnt/root/etc/shadow ]; then
    for VENDOR_USER in orangepi pi ubuntu; do
        if grep -q "^${VENDOR_USER}:" /mnt/root/etc/shadow; then
            sed -i "s|^${VENDOR_USER}:[^:]*:|${VENDOR_USER}:!:|" /mnt/root/etc/shadow
            echo "[inject] Vendor-konto ${VENDOR_USER}: password låst"
        fi
    done
fi

# ── Flashable-image package SBOM + extra_packages gate (fund 4) ────────────
# The signed manifest must describe THIS image, not the Docker rootfs.
# Inventory the mounted vendor rootfs dpkg database; the host side parses
# this TSV, embeds it in the signed manifest and fails closed before
# compression/signing if a target-required package is absent (gphoto2 may
# be satisfied by the source build in /usr/local injected above).
dpkg-query --admindir=/mnt/root/var/lib/dpkg -W \
    -f='${Package}\t${Version}\t${Architecture}\t${Status}\n' \
    > /work/flashable-packages.tsv
if [ -x /mnt/root/usr/local/bin/gphoto2 ]; then
    printf 'gphoto2\tsource-build\tarm64\tinstall ok installed\n' >> /work/flashable-packages.tsv
fi
echo "[inject] Pakke-inventar fra flashbart image: $(wc -l < /work/flashable-packages.tsv) linjer"

# ── Rettigheder ───────────────────────────────────────────────────────────────
echo "[inject] Sætter rettigheder..."
chown -R 1001:1001 \
    /mnt/root/opt/timelapse \
    /mnt/root/etc/timelapse \
    /mnt/root/data \
    /mnt/root/run/timelapse \
    /mnt/root/home/timelapse \
    2>/dev/null || true
SVCTECH_ACTUAL_UID=$(grep "^servicetekniker:" /mnt/root/etc/passwd 2>/dev/null | cut -d: -f3)
if [ -n "$SVCTECH_ACTUAL_UID" ]; then
    chown -R "${SVCTECH_ACTUAL_UID}:${SVCTECH_ACTUAL_UID}" /mnt/root/home/servicetekniker 2>/dev/null || true
fi
chmod 700 /mnt/root/etc/timelapse/device_keys

# ── Unmount ───────────────────────────────────────────────────────────────────
echo "[inject] Unmounter..."
sync
umount /mnt/root
losetup -d "$MOUNT_LOOP"
echo "[inject] INJECTION_OK"
"""


def _read_partition_offset(img_path: Path, part_num: int, progress: Callable[[str], None]) -> int:
    """
    Returnér byte-offset til partition `part_num` i et disk-image.
    Understøtter både MBR og GPT (auto-detect via GPT-signatur ved LBA 1).

    GPT layout:
      LBA 0 (byte 0):    Protective MBR
      LBA 1 (byte 512):  GPT Header — signatur "EFI PART" i første 8 bytes
      LBA 2+:            Partition entries (128 bytes/entry, typisk 128 entries)

    GPT partition entry (128 bytes):
      bytes  0-15:  Type GUID
      bytes 16-31:  Partition GUID
      bytes 32-39:  First LBA (little-endian uint64)
      bytes 40-47:  Last LBA
      bytes 48-55:  Attributes
      bytes 56-127: Name (UTF-16LE)

    MBR layout:
      byte 446:  Partition table (4 entries à 16 bytes)
      entry[n] bytes 8-11: LBA start (little-endian uint32)
    """
    with open(img_path, "rb") as f:
        # Check for GPT signature at LBA 1
        f.seek(512)
        gpt_sig = f.read(8)
        is_gpt = gpt_sig == b"EFI PART"

        if is_gpt:
            progress(f"   Partitionstabel: GPT")
            # GPT header (LBA 1 = byte 512)
            f.seek(512)
            hdr = f.read(92)
            # partition_entry_lba (bytes 72-79)
            pe_lba   = int.from_bytes(hdr[72:80], "little")
            pe_count = int.from_bytes(hdr[80:84], "little")
            pe_size  = int.from_bytes(hdr[84:88], "little")

            if part_num < 1 or part_num > pe_count:
                raise RuntimeError(f"GPT: partition {part_num} findes ikke (count={pe_count})")

            entry_offset = pe_lba * 512 + (part_num - 1) * pe_size
            f.seek(entry_offset)
            entry = f.read(pe_size)

            # Tjek at det ikke er en tom entry (type GUID = alle nuller)
            if entry[:16] == b"\x00" * 16:
                raise RuntimeError(f"GPT partition {part_num} er tom (type GUID = 0)")

            first_lba = int.from_bytes(entry[32:40], "little")
            offset_bytes = first_lba * 512
            progress(f"   GPT partition {part_num} offset: {offset_bytes} bytes (LBA {first_lba})")

        else:
            progress(f"   Partitionstabel: MBR")
            mbr_entry_offset = 446 + (part_num - 1) * 16
            f.seek(mbr_entry_offset)
            entry = f.read(16)
            first_lba = int.from_bytes(entry[8:12], "little")
            offset_bytes = first_lba * 512
            progress(f"   MBR partition {part_num} offset: {offset_bytes} bytes (LBA {first_lba})")

    if offset_bytes == 0:
        raise RuntimeError(
            f"Partition {part_num} LBA=0 — image er muligvis ikke et gyldigt disk-image"
        )
    return offset_bytes


def _inject_via_docker(
    base_img: Path,
    rootfs_tar: Path,
    output_img: Path,
    bootstrap_yaml: str,
    target: dict,
    progress: Callable[[str], None],
    wifi_ssid: str = "",
    wifi_password: str = "",
    wifi_country: str = "DK",
    headend_ssh_pubkey: str = "",
    device_ssh_privkey: str = "",
    ssh_tunnel_port: int = 0,
    tunnel_headend_host: str = os.getenv("TIMELAPSE_TUNNEL_HOST", ""),
    tunnel_headend_port: int = int(os.getenv("TIMELAPSE_TUNNEL_PORT", "9022")),
    tunnel_headend_user: str = os.getenv("TIMELAPSE_TUNNEL_USER", "tunnel"),
    interactive_shell_enabled: bool = False,
    bt_totp_secret: str = "",
    bt_totp_sid: str = "",
    local_mgmt_hostname: str = "",
    local_mgmt_cert_pem: str = "",
    local_mgmt_key_pem: str = "",
    edge_local_ca_pem: str = "",
) -> dict:
    """
    Injectér agent-filer i base-image via Docker --privileged.

    Bruger 'docker cp' i stedet for volume-mounts for at undgå macOS
    VirtioFS/gRPC-FUSE synk-problemer hvor nyskrevne filer ikke er synlige
    i containeren. Flowet er:
      1. Start detached privileged container (sleep 600)
      2. docker cp: base.img + rootfs.tar.gz + bootstrap.yaml → container
      3. docker exec -i: kør inject-script via stdin
      4. docker cp: modificeret base.img ← container
      5. docker stop + rm
    """
    _root_part_cfg = target.get("base_image", {}).get("root_partition")
    root_part = str(_root_part_cfg) if _root_part_cfg is not None else "auto"

    progress(f"   Root partition: {'auto-detect' if root_part == 'auto' else 'p' + root_part}")
    progress(f"   Starter privileged container (ubuntu:22.04)...")

    # ── 0. Læs partition-offset (MBR eller GPT) direkte i Python ─────────────
    _part_num = int(root_part) if root_part != "auto" else 1
    offset_bytes = _read_partition_offset(base_img, _part_num, progress)

    # ── 1. Start detached container ──────────────────────────────────────────
    wifi_method = target.get("wifi_method", "wpa_supplicant")
    extra_packages = " ".join(target.get("extra_packages", []))
    boot_overlays = " ".join(_validated_boot_overlays(target))
    docker_cmd = [
        "docker", "run", "-d", "--privileged",
        "-e", f"OFFSET_BYTES={offset_bytes}",
        "-e", f"EXTRA_PACKAGES={extra_packages}",
        "-e", f"BOOT_OVERLAYS={boot_overlays}",
        "-e", f"WIFI_METHOD={wifi_method}",
        "-e", f"WIFI_SSID={wifi_ssid}",
        "-e", f"WIFI_COUNTRY={wifi_country or 'DK'}",
        "-e", f"HEADEND_SSH_PUBLIC_KEY={headend_ssh_pubkey}",
        "-e", f"SSH_TUNNEL_PORT={ssh_tunnel_port}",
        "-e", f"TUNNEL_HEADEND_HOST={tunnel_headend_host}",
        "-e", f"TUNNEL_HEADEND_PORT={tunnel_headend_port}",
        "-e", f"TUNNEL_HEADEND_USER={tunnel_headend_user}",
        "-e", f"INTERACTIVE_SHELL_ENABLED={'true' if interactive_shell_enabled else 'false'}",
        "-e", f"BT_TOTP_SID={bt_totp_sid}",
        "-e", f"LOCAL_MGMT_HOSTNAME={local_mgmt_hostname}",
        "ubuntu:22.04", "sleep", "3600",
    ]
    start = subprocess.run(
        docker_cmd,
        capture_output=True, text=True, check=True,
    )
    container_id = start.stdout.strip()
    progress(f"   Container: {container_id[:12]}")

    try:
        # ── 2. Opret /work og kopier filer ind med docker cp ─────────────────
        subprocess.run(
            ["docker", "exec", container_id, "mkdir", "-p", "/work"],
            check=True, capture_output=True,
        )

        progress(f"   Kopierer base-image til container ({base_img.stat().st_size // (1024*1024)} MB)...")
        subprocess.run(
            ["docker", "cp", str(base_img), f"{container_id}:/work/base.img"],
            check=True, capture_output=True,
        )

        progress(f"   Kopierer rootfs tarball til container...")
        subprocess.run(
            ["docker", "cp", str(rootfs_tar), f"{container_id}:/work/rootfs.tar.gz"],
            check=True, capture_output=True,
        )

        # bootstrap.yaml via tempfil → docker cp
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as _f:
            _f.write(bootstrap_yaml)
            _bstp_tmp = _f.name
        try:
            subprocess.run(
                ["docker", "cp", _bstp_tmp, f"{container_id}:/work/bootstrap.yaml"],
                check=True, capture_output=True,
            )
        finally:
            os.unlink(_bstp_tmp)

        # TLS material is deliberately transferred as short-lived files rather
        # than Docker environment variables, which are inspectable by local
        # Docker users for the lifetime of a container.
        for filename, content in {
            # Secrets travel as short-lived files, never Docker env values.
            "wifi-password": wifi_password,
            "bt-totp-secret": bt_totp_secret,
            "device-ssh-private-key": device_ssh_privkey,
            "local-mgmt.crt": local_mgmt_cert_pem,
            "local-mgmt.key": local_mgmt_key_pem,
            "edge-local-ca.crt": edge_local_ca_pem,
        }.items():
            if not content:
                continue
            with tempfile.NamedTemporaryFile("w", suffix=f"-{filename}", delete=False, encoding="ascii") as temp_file:
                temp_file.write(content)
                temp_name = temp_file.name
            try:
                subprocess.run(
                    ["docker", "cp", temp_name, f"{container_id}:/work/{filename}"],
                    check=True, capture_output=True,
                )
            finally:
                os.unlink(temp_name)

        # ── 3. Kør inject-script via stdin ────────────────────────────────────
        progress(f"   Kører inject-script...")
        result = subprocess.run(
            ["docker", "exec", "-i", container_id, "bash", "-s"],
            input=_INJECT_SCRIPT,
            capture_output=True,
            text=True,
            timeout=600,
        )

        for line in (result.stdout + result.stderr).splitlines():
            if line.strip():
                progress(f"   {line}")

        if result.returncode != 0:
            raise RuntimeError(f"Injection fejlede (rc={result.returncode})")
        if "INJECTION_OK" not in result.stdout:
            raise RuntimeError("Injection script returnerede ikke INJECTION_OK")

        # ── 4. Kopiér modificeret image ud ───────────────────────────────────
        progress(f"   Kopierer modificeret image ud af container ({base_img.stat().st_size // (1024*1024)} MB)...")
        cp_result = subprocess.run(
            ["docker", "cp", f"{container_id}:/work/base.img", str(output_img)],
            capture_output=True, text=True, timeout=1800,
        )
        if cp_result.returncode != 0:
            raise RuntimeError(
                f"docker cp ud fejlede (rc={cp_result.returncode}): "
                f"{(cp_result.stderr or cp_result.stdout or '').strip()[:500]}"
            )

        # Package inventory of the flashable image itself (fund 4).
        sbom_tsv = Path(tempfile.mkdtemp(prefix="timelapse-sbom-")) / "packages.tsv"
        cp_sbom = subprocess.run(
            ["docker", "cp", f"{container_id}:/work/flashable-packages.tsv", str(sbom_tsv)],
            capture_output=True, text=True, timeout=120,
        )
        if cp_sbom.returncode != 0 or not sbom_tsv.exists():
            raise RuntimeError("Kunne ikke hente pakke-inventar fra flashbart image; SBOM ville være ufuldstændig")
        os_packages = []
        for line in sbom_tsv.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) == 4 and parts[3].endswith("installed"):
                os_packages.append({"name": parts[0], "version": parts[1], "arch": parts[2]})
        if not os_packages:
            raise RuntimeError("Tom pakke-SBOM fra flashbart image; imaget signeres ikke")
        required = list(target.get("extra_packages", []) or [])
        present = {pkg["name"] for pkg in os_packages}
        missing = [pkg for pkg in required if pkg not in present]
        if missing:
            raise RuntimeError(
                f"extra_packages mangler i det flashbare image: {missing}. "
                "Levér pakkerne i base-image/offline bundle eller fjern de "
                "afhængige units -- imaget bygges ikke med manglende afhængigheder."
            )
        progress(f"✅ Injection OK (SBOM: {len(os_packages)} OS-pakker fra flashbart image)")
        return {"os_packages": os_packages, "required_extra_packages": required,
                "missing_extra_packages": []}

    finally:
        # ── 5. Stop + fjern container ─────────────────────────────────────────
        subprocess.run(["docker", "stop", container_id], capture_output=True)
        subprocess.run(["docker", "rm",  container_id], capture_output=True)


# ── Komprimering ──────────────────────────────────────────────────────────────

def _compress_image(img_path: Path, gz_path: Path, progress: Callable[[str], None]) -> None:
    """Komprimér .img til .img.gz med pigz (parallel) eller gzip."""
    progress(f"   Komprimerer {img_path.name} → {gz_path.name}...")
    compressor = "pigz" if shutil.which("pigz") else "gzip"
    progress(f"   Bruger: {compressor}")
    with open(gz_path, "wb") as out_f:
        subprocess.run(
            [compressor, "-9", "-c", str(img_path)],
            stdout=out_f,
            check=True,
        )
    size_mb = gz_path.stat().st_size // (1024 * 1024)
    progress(f"✅ Komprimeret: {gz_path.name} ({size_mb} MB)")


# ── Public API ────────────────────────────────────────────────────────────────

def inject_edge_image(
    target: str,
    rootfs_tar: str | Path,
    headend_url: str,
    bootstrap_token: str = "",
    gpg_key_id: str | None = None,
    progress_cb: Callable[[str], None] = print,
    repo_root: str | None = None,
    output_dir: str | None = None,
    base_image_cache: str | None = None,
    wifi_ssid: str = "",
    wifi_password: str = "",
    wifi_country: str = "DK",
    headend_ssh_pubkey: str = "",
    device_ssh_privkey: str = "",
    ssh_tunnel_port: int = 0,
    tunnel_headend_host: str = os.getenv("TIMELAPSE_TUNNEL_HOST", ""),
    tunnel_headend_port: int = int(os.getenv("TIMELAPSE_TUNNEL_PORT", "9022")),
    tunnel_headend_user: str = os.getenv("TIMELAPSE_TUNNEL_USER", "tunnel"),
    interactive_shell_enabled: bool = False,
    bt_totp_secret: str = "",
    bt_totp_sid: str = "",
    local_mgmt_hostname: str = "",
    local_mgmt_cert_pem: str = "",
    local_mgmt_key_pem: str = "",
    edge_local_ca_pem: str = "",
    expected_device_id: str = "",
    expected_rootfs_sha256: str = "",
    expected_rootfs_target: str = "",
    version: str = "",
    source_commit: str = "",
    source_branch: str = "",
) -> dict:
    """
    Injectér edge-agent i base-image og producér flashbart .img.gz.

    Args:
        target:               Hardware target ID ("rpi4", "orangepi-pc-plus", …)
        rootfs_tar:           Sti til rootfs.tar.gz fra build_edge_image()
        headend_url:          URL til headend API (bages ind i bootstrap.yaml)
        bootstrap_token:      Bootstrap-token der bages ind (tom = placeholder)
        gpg_key_id:           GPG-nøgle til manifest-signering
        progress_cb:          Callback for output
        repo_root:            Git-repo root (None = auto-detect)
        output_dir:           Output-mappe (None = tmp)
        base_image_cache:     Mappe til cache af downloadede base-images
        wifi_ssid:            WiFi netværksnavn (bages ind hvis sat)
        wifi_password:        WiFi adgangskode
        wifi_country:         WiFi landekode (default: DK)
        headend_ssh_pubkey:   Headend Ed25519 public key → device authorized_keys
        device_ssh_privkey:   Device Ed25519 private key (PEM) → /etc/timelapse/device_keys/id_ed25519
        ssh_tunnel_port:      Remote port til reverse SSH tunnel (fx 2202)
        tunnel_headend_host:  Headend hostname til tunnel (default: TIMELAPSE_TUNNEL_HOST)
        tunnel_headend_port:  Dedikeret Headend SSH port (default: 9022)
        tunnel_headend_user:  Headend SSH bruger (default: TIMELAPSE_TUNNEL_USER)

    Returnerer dict med stier, sha256, manifest etc.
    """
    root        = Path(repo_root or _find_repo_root())
    rootfs_path = Path(rootfs_tar)
    out_dir     = Path(output_dir or tempfile.mkdtemp(prefix=f"timelapse-flash-{target}-"))
    cache_dir   = Path(base_image_cache or (root / ".base_image_cache"))
    out_dir.mkdir(parents=True, exist_ok=True)

    if not rootfs_path.exists():
        raise FileNotFoundError(f"rootfs.tar.gz ikke fundet: {rootfs_path}")
    headend_url = _validate_headend_url(headend_url)
    if target in {"orangepi-pc-plus", "rpi5"}:
        raise RuntimeError(
            f"Target '{target}' er blokeret indtil base/Dockerfile-mismatch er "
            "rettet og verificeret (Edge GO-plan 2026-12-13)."
        )
    rootfs_sha256 = _verify_rootfs_input(
        rootfs_path, target=target,
        expected_sha256=expected_rootfs_sha256,
        expected_target=expected_rootfs_target,
    )
    _validate_bootstrap_token(bootstrap_token)
    _validate_tunnel_settings(
        device_private_key=device_ssh_privkey,
        remote_port=ssh_tunnel_port,
        headend_host=tunnel_headend_host,
        headend_port=tunnel_headend_port,
        headend_user=tunnel_headend_user,
    )
    if not bt_totp_secret or not bt_totp_sid:
        raise ValueError("Flashable image kræver en unik, provisioneret BT TOTP-secret og identifikator")
    tls_values = (local_mgmt_hostname, local_mgmt_cert_pem, local_mgmt_key_pem, edge_local_ca_pem)
    if any(tls_values) and not all(tls_values):
        raise ValueError("Lokal TLS skal indeholde hostname, certifikat, nøgle og CA-certifikat samlet")
    if not all(tls_values):
        raise ValueError("Flashable image kræver et centralt CA-udstedt lokalt TLS-certifikat")
    if not expected_device_id.strip():
        raise ValueError("Flashable image kræver forventet fysisk Edge-ID til MAC-binding")
    normalized_device_id = "".join(ch for ch in expected_device_id.lower() if ch.isalnum())
    if normalized_device_id.startswith("tl"):
        normalized_device_id = normalized_device_id[2:]
    if local_mgmt_hostname != f"tl-{normalized_device_id}.local":
        raise ValueError("Lokalt TLS-hostname matcher ikke den forventede Edge-ID")

    tgt          = _load_target(target, root)
    boot_overlays = _validated_boot_overlays(tgt)
    display_name = tgt.get("display_name", target)
    arch         = tgt.get("arch", "arm64")

    # Jetson: ikke understøttet her
    if tgt.get("base_image", {}).get("type") == "install_script":
        raise RuntimeError(
            f"Target '{target}' bruger install-script, ikke image-injection.\n"
            f"Se: headend/tools/hardware/{target}/install_timelapse_edge.sh"
        )

    timestamp   = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    artifact_id = f"TL-FLASH-IMG-{target.upper()}-{timestamp}"
    img_name    = f"timelapse-edge-{target}-{timestamp}.img"
    gz_name     = f"timelapse-edge-{target}-{timestamp}.img.gz"
    img_path    = out_dir / img_name
    gz_path     = out_dir / gz_name

    progress_cb(f"🔧 Starter image-injection [{artifact_id}]")
    progress_cb(f"   Target:      {display_name} ({arch})")
    progress_cb(f"   Rootfs:      {rootfs_path.name}")
    progress_cb(f"   Headend URL: {headend_url}")
    progress_cb(f"   Token:       {'(bages ind)' if bootstrap_token else '(placeholder)'}")

    # ── Step 1: Download base-image ────────────────────────────────────────
    progress_cb(f"\n⬇️  Step 1/4: Henter base-image for {display_name}...")
    base_img = _download_base_image(tgt, cache_dir, progress_cb)

    # Kopier base-image til output-dir (injection modificerer filen in-place)
    # VIGTIGT: Tjek at eksisterende work_img har korrekt størrelse — en delvis
    # kopi fra en tidligere afbrudt build ville ellers blive brugt ukritisk.
    work_img = out_dir / base_img.name
    base_size = base_img.stat().st_size
    if work_img.exists() and work_img.stat().st_size != base_size:
        progress_cb(f"   ⚠️  Eksisterende work_img er {work_img.stat().st_size // (1024*1024)} MB"
                    f" (forventet {base_size // (1024*1024)} MB) — sletter og kopierer igen...")
        work_img.unlink()
    if not work_img.exists():
        progress_cb(f"   Kopierer base-image til output-mappe ({base_size // (1024*1024)} MB)...")
        shutil.copy2(base_img, work_img)

    # ── Step 2: Byg bootstrap.yaml til injection ───────────────────────────
    progress_cb(f"\n📄 Step 2/4: Bygger bootstrap.yaml...")
    effective_token = bootstrap_token or "${BOOTSTRAP_TOKEN}"
    bootstrap_yaml_content = (
        f"# TimeLapse Pro bootstrap config — bagt ind i image {artifact_id}\n"
        f"# Genereret: {_now_utc()}\n"
        + yaml.safe_dump(
            {
                "headend_url": headend_url,
                "bootstrap_token": effective_token,
                "expected_device_id": expected_device_id.strip(),
            },
            sort_keys=False,
        )
    )
    if not bootstrap_token:
        bootstrap_yaml_content += (
            "# VIGTIGT: Erstat ${BOOTSTRAP_TOKEN} med et gyldigt token\n"
            "# Brug: headend UI → Provisioning → Opret batch-token\n"
            "# Eller kør: python inject_edge_image.py --patch-token <img.gz> <token>\n"
        )
    progress_cb(f"   Headend URL: {headend_url}")
    progress_cb("   Token: (bages ind, værdi logges ikke)" if bootstrap_token else "   Token: (placeholder)")

    # ── Step 3: Docker injection ───────────────────────────────────────────
    progress_cb(f"\n🔨 Step 3/4: Injecterer agent via Docker --privileged...")
    if wifi_ssid:
        progress_cb(f"   WiFi: {wifi_ssid} ({tgt.get('wifi_method', 'wpa_supplicant')} / {wifi_country})")
    if headend_ssh_pubkey:
        progress_cb(f"   SSH authorized_keys: headend pubkey bages ind")
    if device_ssh_privkey and ssh_tunnel_port:
        progress_cb(f"   SSH reverse tunnel: port {ssh_tunnel_port} → {tunnel_headend_host}")
    inject_sbom = _inject_via_docker(
        base_img             = work_img,
        rootfs_tar           = rootfs_path,
        output_img           = img_path,
        bootstrap_yaml       = bootstrap_yaml_content,
        target               = tgt,
        progress             = progress_cb,
        wifi_ssid            = wifi_ssid,
        wifi_password        = wifi_password,
        wifi_country         = wifi_country,
        headend_ssh_pubkey   = headend_ssh_pubkey,
        device_ssh_privkey   = device_ssh_privkey,
        ssh_tunnel_port      = ssh_tunnel_port,
        tunnel_headend_host  = tunnel_headend_host,
        tunnel_headend_port  = tunnel_headend_port,
        tunnel_headend_user  = tunnel_headend_user,
        interactive_shell_enabled = interactive_shell_enabled,
        bt_totp_secret       = bt_totp_secret,
        bt_totp_sid          = bt_totp_sid,
        local_mgmt_hostname  = local_mgmt_hostname,
        local_mgmt_cert_pem  = local_mgmt_cert_pem,
        local_mgmt_key_pem   = local_mgmt_key_pem,
        edge_local_ca_pem    = edge_local_ca_pem,
        expected_device_id   = expected_device_id,
    )

    # Ryd midlertidig work_img
    if work_img != img_path:
        work_img.unlink(missing_ok=True)

    # ── Step 4: Komprimér + signér ────────────────────────────────────────
    progress_cb(f"\n📦 Step 4/4: Komprimerer og signerer...")
    _compress_image(img_path, gz_path, progress_cb)
    img_path.unlink()   # fjern ukomprimeret .img

    sha256 = _sha256_file(gz_path)
    size_mb = gz_path.stat().st_size // (1024 * 1024)
    progress_cb(f"   sha256: {sha256[:32]}…")

    # Manifest
    manifest = {
        "schema":        "timelapse.flashable_image.v1",
        "artifact_id":   artifact_id,
        "artifact_type": "flashable_disk_image",
        "target": {
            "id":           tgt.get("id", target),
            "display_name": display_name,
            "arch":         arch,
            "soc":          tgt.get("soc"),
        },
        "image": {
            "filename":   gz_name,
            "format":     "raw_disk_image_gzip",
            "sha256":     sha256,
            "size_bytes": gz_path.stat().st_size,
        },
        "base_image": {
            "source": tgt.get("base_image", {}).get("url"),
            "filename": tgt.get("base_image", {}).get("filename"),
            "archive_sha256": tgt.get("base_image", {}).get("sha256"),
            "checksum_verified": True,
        },
        "hardware_configuration": {
            "boot_overlays": boot_overlays,
        },
        "version": version or source_commit,
        "source": {
            "commit": source_commit,
            "branch": source_branch,
        },
        "source_rootfs": {
            "filename": rootfs_path.name,
            "sha256": rootfs_sha256,
            "target": target,
        },
        # SBOM generated from the flashable image's own dpkg database
        # during injection -- this signed manifest therefore covers the
        # exact .img.gz above (image.sha256) and its package content.
        "sbom": {
            "os_packages": inject_sbom["os_packages"],
            "required_extra_packages": inject_sbom["required_extra_packages"],
            "missing_extra_packages": inject_sbom["missing_extra_packages"],
        },
        "provisioning": {
            "individual": True,
            "expected_device_id": expected_device_id,
            "headend_url_scheme": urllib.parse.urlparse(headend_url).scheme,
            "credential_package": True,
            "delete_after_flash": True,
        },
        "headend_url":   headend_url,
        "local_management": {
            "hostname": local_mgmt_hostname,
            "certificate_authority": "TimeLapse Pro Edge Local CA",
            "expected_device_id": expected_device_id,
        },
        "token_baked_in": bool(bootstrap_token),
        "flash_instructions": {
            "linux_mac": f"gunzip -c {gz_name} | sudo dd of=/dev/sdX bs=4M status=progress",
            "windows":   f"Brug balenaEtcher: https://etcher.balena.io — åbn {gz_name}",
            "note":      "Erstat /dev/sdX med din SSD (tjek med lsblk / Diskværktøj)"
        },
        "enrollment": {
            "method":        "zero_touch",
            "first_boot":    "timelapse-bootstrap.service starter automatisk",
            "headend_action": "Enheden vises under 'Ikke-tildelt enheder' i headend UI",
        },
        "created_at": _now_utc(),
    }
    manifest_json = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
    signature, signed_by = _sign_manifest(manifest_json, gpg_key_id, progress_cb)
    manifest["signature"] = signature
    manifest["signed_by"] = signed_by

    manifest_path = out_dir / f"{artifact_id}.manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    progress_cb(f"✅ Manifest skrevet: {manifest_path.name}")

    result = {
        "artifact_id":    artifact_id,
        "target":         target,
        "display_name":   display_name,
        "arch":           arch,
        "filename":       gz_name,
        "output_path":    str(gz_path),
        "sha256":         sha256,
        "size_bytes":     gz_path.stat().st_size,
        "size_mb":        size_mb,
        "manifest_path":  str(manifest_path),
        "signature":      signature,
        "signed_by":      signed_by,
        "token_baked_in": bool(bootstrap_token),
        "created_at":     manifest["created_at"],
        "flash_instructions": manifest["flash_instructions"],
        "version":        manifest["version"],
        "source_commit":  source_commit,
        "sbom_os_count":  len(inject_sbom["os_packages"]),
    }

    progress_cb(f"\n🎉 Flashbart image klar!")
    progress_cb(f"   Fil:     {gz_name} ({size_mb} MB)")
    progress_cb(f"   sha256:  {sha256[:32]}…")
    progress_cb(f"   Flash:   gunzip -c {gz_name} | sudo dd of=/dev/sdX bs=4M status=progress")
    progress_cb(f"   Windows: Brug balenaEtcher")
    return result


def patch_token_in_image(
    img_gz: Path,
    new_token: str,
    progress_cb: Callable[[str], None] = print,
) -> Path:
    """
    Bager et bootstrap-token ind i et eksisterende .img.gz på én linje.
    Producerer en ny fil: {original}-patched.img.gz

    Bruges hvis image blev bygget uden token (placeholder).
    Kræver Docker --privileged.
    """
    raise RuntimeError(
        "patch-token er deaktiveret: det ændrer et signeret flashbart image "
        "uden ny manifest-signatur/SBOM. Byg et nyt individuelt image med "
        "inject_edge_image i stedet."
    )
    _validate_bootstrap_token(new_token)  # pragma: no cover
    out = img_gz.parent / img_gz.name.replace(".img.gz", f"-token.img.gz")
    work_dir = Path(tempfile.mkdtemp(prefix="timelapse-patch-"))
    try:
        progress_cb(f"🔑 Patcher token ind i {img_gz.name}...")
        work_img  = work_dir / "base.img"
        work_gz   = work_dir / img_gz.name

        shutil.copy2(img_gz, work_gz)
        progress_cb(f"   Udpakker .img.gz...")
        subprocess.run(["gunzip", "-k", str(work_gz)], check=True, cwd=work_dir)

        # Find .img file
        img_files = list(work_dir.glob("*.img"))
        if not img_files:
            raise FileNotFoundError("Ingen .img fil fundet efter gunzip")
        work_img = img_files[0]

        # Patch bootstrap.yaml i root-partition via Docker
        patch_script = f"""#!/bin/bash
set -euo pipefail
mkdir -p /mnt/root
MOUNT_LOOP=""
for OFFSET in 537919488 538968064 1048576; do
    TL=$(losetup -f --show --offset "$OFFSET" /work/base.img)
    if mount -t ext4 "$TL" /mnt/root 2>/dev/null; then
        MOUNT_LOOP="$TL"; break
    else
        losetup -d "$TL" 2>/dev/null || true
    fi
done
[ -z "$MOUNT_LOOP" ] && {{ echo "FEJL: ingen ext4 partition"; exit 1; }}
# Erstat token
if [ -f /mnt/root/etc/timelapse/bootstrap.yaml ]; then
    sed -i 's|bootstrap_token:.*|bootstrap_token: "{new_token}"|' \\
        /mnt/root/etc/timelapse/bootstrap.yaml
    echo "Token patchet"
else
    echo "bootstrap.yaml ikke fundet — skriver ny"
    mkdir -p /mnt/root/etc/timelapse
    cat > /mnt/root/etc/timelapse/bootstrap.yaml << 'BSEOF'
bootstrap_token: "{new_token}"
BSEOF
fi
sync; umount /mnt/root; losetup -d "$MOUNT_LOOP"
echo PATCH_OK
"""
        (work_dir / "patch.sh").write_text(patch_script)
        result = subprocess.run(
            ["docker", "run", "--rm", "--privileged",
             "-v", f"{work_dir}:/work",
             "--workdir", "/work",
             "ubuntu:22.04", "bash", "patch.sh"],
            capture_output=True, text=True, timeout=120,
        )
        for line in (result.stdout + result.stderr).splitlines():
            if line.strip():
                progress_cb(f"   {line}")
        if result.returncode != 0 or "PATCH_OK" not in result.stdout:
            raise RuntimeError("Token-patch fejlede")

        progress_cb(f"   Komprimerer...")
        with open(out, "wb") as f:
            subprocess.run(["gzip", "-9", "-c", str(work_img)], stdout=f, check=True)

        progress_cb(f"✅ Patchet image: {out.name}")
        return out
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    root    = _find_repo_root()
    targets = sorted(
        p.parent.name
        for p in (root / "headend" / "tools" / "hardware").glob("*/target.yaml")
    )

    parser = argparse.ArgumentParser(description="Injectér TimeLapse edge-agent i base-image")
    sub = parser.add_subparsers(dest="cmd")

    # inject
    p_inject = sub.add_parser("inject", help="Injicér rootfs i base-image")
    p_inject.add_argument("--target",          required=True, choices=targets)
    p_inject.add_argument("--rootfs",          required=True, help="Sti til rootfs.tar.gz")
    p_inject.add_argument("--headend-url",     default=os.environ.get("TIMELAPSE_HEADEND_URL", "http://127.0.0.1:8000/api"))
    p_inject.add_argument("--bootstrap-token-env", default="TIMELAPSE_BOOTSTRAP_TOKEN",
                          help="Env-var med bootstrap-token (aldrig token i argv)")
    p_inject.add_argument("--gpg-key",         default=os.environ.get("TIMELAPSE_GPG_KEY"))
    p_inject.add_argument("--output-dir",      default=None)
    p_inject.add_argument("--cache-dir",       default=None, help="Cache-mappe til base-images")

    # patch-token
    p_patch = sub.add_parser("patch-token", help="Erstat token-placeholder i eksisterende .img.gz")
    p_patch.add_argument("image",  help="Sti til .img.gz")

    args = parser.parse_args()

    if args.cmd == "inject":
        result = inject_edge_image(
            target          = args.target,
            rootfs_tar      = args.rootfs,
            headend_url     = args.headend_url,
            bootstrap_token=os.environ.get(args.bootstrap_token_env, ""),
            gpg_key_id      = args.gpg_key,
            output_dir      = args.output_dir,
            base_image_cache= args.cache_dir,
        )
        print(json.dumps(result, indent=2))

    elif args.cmd == "patch-token":
        out = patch_token_in_image(Path(args.image), "")
        print(f"Patchet image: {out}")

    else:
        parser.print_help()
