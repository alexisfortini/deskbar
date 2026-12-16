# Security Policy

## Scope

Deskbar runs locally on your Windows desktop with no telemetry, cloud sync, or outbound connections except optional, user-initiated GitHub Releases update checks (`DESKBAR_GITHUB_REPO`).

## Update Verification

When downloading an installer update via GitHub Releases, Deskbar:

1. Accepts release and asset URLs only from `https://github.com/`.
2. Requires a matching `SHA256SUMS.txt` release asset alongside `Deskbar-Setup-<version>.exe`.
3. Verifies the downloaded executable's SHA-256 hash before launching it.

## Reporting a Vulnerability

If you discover a security issue (such as installer verification bypass, command injection, or unsafe privilege handling), please open a private security advisory on GitHub instead of posting public exploit details.
