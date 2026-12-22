"""Lightweight GitHub Releases update checker (no personal defaults hardcoded)."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import pathlib
import platform
import re
import sys
import tempfile
import urllib.error
import urllib.request

GITHUB_REPO_ENV = "DESKBAR_GITHUB_REPO"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_VER_RE = re.compile(r"(\d+)")
_INSTALLER_NAME_RE = re.compile(r"^Deskbar-Setup-[A-Za-z0-9._-]+\.exe$")
_MACOS_INSTALLER_NAME_RE = re.compile(r"^Deskbar-[A-Za-z0-9._-]+-macOS-([A-Za-z0-9._-]+)\.dmg$")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[* ]?(.+?)\s*$")
_MAX_INSTALLER_BYTES = 150 * 1024 * 1024
_UNIVERSAL_ARCHES = frozenset({"universal", "universal2"})


def _active_installer_regex() -> re.Pattern[str]:
    return _MACOS_INSTALLER_NAME_RE if sys.platform == "darwin" else _INSTALLER_NAME_RE


def macos_installer_arch(filename: str) -> str:
    """Return the normalized architecture token embedded in a macOS DMG filename."""
    name = pathlib.PurePosixPath(str(filename or "")).name
    m = _MACOS_INSTALLER_NAME_RE.match(name)
    return m.group(1).strip().lower() if m else ""


def is_compatible_macos_installer(filename: str, machine: str | None = None) -> bool:
    """Return True iff the macOS DMG filename matches the host CPU architecture (or is universal)."""
    dmg_arch = macos_installer_arch(filename)
    if not dmg_arch:
        return False
    host = (platform.machine() if machine is None else machine).strip().lower()
    if host in {"arm64", "aarch64"}:
        accepted = {"arm64", "aarch64"} | _UNIVERSAL_ARCHES
    elif host in {"x86_64", "amd64", "i386"}:
        accepted = {"x86_64", "amd64", "intel"} | _UNIVERSAL_ARCHES
    else:
        return False
    return dmg_arch in accepted


@dataclass
class UpdateCheckResult:
    status: str  # "up_to_date", "update_available", "unconfigured", "error"
    latest_version: str = ""
    release_url: str = ""
    message: str = ""
    installer_url: str = ""
    installer_name: str = ""
    checksums_url: str = ""


def parse_version(raw: str) -> tuple[int, ...]:
    nums = [int(part) for part in _VER_RE.findall(str(raw or "").strip())]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    a = parse_version(latest)
    b = parse_version(current)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return a_pad > b_pad


def clean_repo_slug(raw: str) -> str:
    slug = str(raw or "").strip().strip("/")
    return slug if _REPO_RE.match(slug) else ""


def check_for_update(current_version: str, repo: str = "", timeout: float = 5.0) -> UpdateCheckResult:
    target = clean_repo_slug(repo) or clean_repo_slug(os.environ.get(GITHUB_REPO_ENV, ""))
    if not target:
        return UpdateCheckResult("unconfigured", message="Local build")

    api_url = f"https://api.github.com/repos/{target}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": f"Deskbar/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return UpdateCheckResult("error", message="Could not reach GitHub")

    if not isinstance(payload, dict):
        return UpdateCheckResult("error", message="Invalid release response")

    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    latest = tag.lstrip("vV").strip()
    html_url = str(payload.get("html_url") or "").strip()
    if html_url and not html_url.startswith("https://github.com/"):
        html_url = ""
    if not latest:
        return UpdateCheckResult("error", message="Release version missing")

    if is_newer_version(latest, current_version):
        installer_url = ""
        installer_name = ""
        checksums_url = ""
        mac_sums_url = ""
        arch_hint = platform.machine().lower() if sys.platform == "darwin" else ""
        installer_re = _active_installer_regex()
        for asset in payload.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            name = pathlib.PurePosixPath(str(asset.get("name") or "")).name
            url = str(asset.get("browser_download_url") or "").strip()
            if not url.startswith("https://github.com/"):
                continue
            if installer_re.match(name):
                if sys.platform == "darwin":
                    if not is_compatible_macos_installer(name):
                        continue
                    dmg_arch = macos_installer_arch(name)
                    cur_arch = macos_installer_arch(installer_name) if installer_name else ""
                    if not installer_url or (
                        cur_arch in _UNIVERSAL_ARCHES and dmg_arch not in _UNIVERSAL_ARCHES
                    ):
                        installer_url = url
                        installer_name = name
                elif not installer_url:
                    installer_url = url
                    installer_name = name
            elif sys.platform == "darwin" and name.upper() == "SHA256SUMS-MACOS.TXT" and not mac_sums_url:
                mac_sums_url = url
            elif name.upper() == "SHA256SUMS.TXT" and not checksums_url:
                checksums_url = url
        if sys.platform == "darwin" and mac_sums_url:
            checksums_url = mac_sums_url
        return UpdateCheckResult(
            "update_available",
            latest_version=latest,
            release_url=html_url or f"https://github.com/{target}/releases/latest",
            message=f"Update {latest} available",
            installer_url=installer_url,
            installer_name=installer_name,
            checksums_url=checksums_url,
        )
    return UpdateCheckResult(
        "up_to_date",
        latest_version=latest,
        release_url=html_url,
        message="Up to date",
    )


def parse_sha256sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for line in str(text or "").splitlines():
        m = _SHA256_LINE_RE.match(line.strip())
        if not m:
            continue
        digest, raw_name = m.group(1).lower(), m.group(2).strip()
        filename = pathlib.PurePosixPath(pathlib.PureWindowsPath(raw_name.lstrip("./")).name).name
        if filename:
            sums[filename] = digest
    return sums


def verify_sha256(path: pathlib.Path, expected_hex: str) -> bool:
    expected = str(expected_hex or "").strip().lower()
    if len(expected) != 64:
        return False
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower() == expected


def download_and_verify_installer(
    result: UpdateCheckResult,
    dest_dir: pathlib.Path | None = None,
    timeout: float = 30.0,
) -> pathlib.Path:
    """Download Deskbar setup executable and verify it against SHA256SUMS.txt."""
    name = pathlib.PurePosixPath(str(result.installer_name or "")).name
    if (
        not result.installer_url.startswith("https://github.com/")
        or not result.checksums_url.startswith("https://github.com/")
        or not _active_installer_regex().match(name)
    ):
        raise ValueError("Missing verified GitHub installer asset metadata")
    if sys.platform == "darwin" and not is_compatible_macos_installer(name):
        raise ValueError(f"Incompatible macOS installer architecture: {name}")

    headers = {"User-Agent": f"Deskbar/{result.latest_version or '0'}"}
    sums_req = urllib.request.Request(result.checksums_url, headers=headers)
    with urllib.request.urlopen(sums_req, timeout=timeout) as resp:
        sums_text = resp.read(256 * 1024).decode("utf-8", errors="replace")
    sums = parse_sha256sums(sums_text)
    expected_hash = sums.get(name)
    if not expected_hash:
        raise ValueError(f"Checksum for {name} missing from SHA256SUMS.txt")

    target_dir = dest_dir or (pathlib.Path(tempfile.gettempdir()) / "DeskbarUpdates")
    target_dir.mkdir(parents=True, exist_ok=True)
    dest_path = target_dir / name
    part_path = target_dir / f"{name}.part"
    if part_path.exists():
        part_path.unlink()

    dl_req = urllib.request.Request(result.installer_url, headers=headers)
    total = 0
    try:
        with urllib.request.urlopen(dl_req, timeout=timeout) as resp, part_path.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_INSTALLER_BYTES:
                    raise ValueError("Installer download exceeded safety size limit")
                out.write(chunk)
        if not verify_sha256(part_path, expected_hash):
            raise ValueError("Installer SHA-256 verification failed")
        os.replace(part_path, dest_path)
        return dest_path
    except Exception:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise
