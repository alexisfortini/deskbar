# Security Policy

## Scope

Deskbar runs locally on your desktop (Windows 11 or macOS) with no telemetry, cloud sync, or outbound connections except optional, user-initiated GitHub Releases update checks (`DESKBAR_GITHUB_REPO`).

## Update Verification

When downloading an installer update via GitHub Releases, Deskbar:

1. Accepts release and asset URLs only from `https://github.com/`.
2. Requires a matching checksum asset alongside the installer:
   - **Windows:** `Deskbar-Setup-<version>.exe` + `SHA256SUMS.txt`
   - **macOS:** `Deskbar-<version>-macOS-<arch>.dmg` + `SHA256SUMS-macOS.txt` (or `SHA256SUMS.txt`)
3. Verifies the downloaded file's SHA-256 hash before launching it (Windows runs the installer; macOS opens the verified `.dmg` in Finder).

## macOS Permissions & Signing

- Global hotkeys use Carbon `RegisterEventHotKey`, which requires **no** Accessibility or Input Monitoring permissions.
- Light/Dark mode and wallpaper updates invoke `osascript` against `System Events`, which may prompt once for macOS Automation permission.
- Ad-hoc signed local/CI macOS builds do not include an Apple Developer ID signature; users should verify the SHA-256 checksum from `SHA256SUMS-macOS.txt` before bypassing Gatekeeper.

## Reporting a Vulnerability

If you discover a security issue (such as installer verification bypass, command injection, or unsafe privilege handling), please open a private security advisory on GitHub instead of posting public exploit details.
