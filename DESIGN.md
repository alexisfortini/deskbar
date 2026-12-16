# Deskbar Design System (`DESIGN.md`)

A calm, monochrome-first Windows 11 flyout utility designed for speed, legibility, and zero visual clutter.

## Principles

1. **Layered obsidian depth without blur.** Opaque surfaces (`#0B0D12` dark / `#F2F4F7` light) paired with elevated section cards (`#13161E` / `#FFFFFF`) and `1px` top catchlight borders preserve crisp Windows ClearType rendering while creating unmistakable visual hierarchy.
2. **Monochrome base, deliberate accent.** Capsule sliders, bento telemetry bars, and sparklines stay neutral so accent color lands only on active states, key toggles, and semantic alerts (`75%` amber / `90%` coral).
3. **Adaptive by hardware and state.** Missing capabilities (disconnected Bluetooth, laptops without DDC/CI, PCs without RGB hardware, uninstalled vendor utilities) step aside automatically.

## Tokens

### Surfaces & Ink

| Token | Dark (Default) | Light | Role |
| --- | --- | --- | --- |
| Background canvas | `#0B0D12` | `#F2F4F7` | Primary flyout canvas |
| Elevated card | `#13161E` | `#FFFFFF` | Section cards with top catchlight |
| Subtle fill | `#181C26` | `#EEF0F4` | Bento tiles, preset pills, segmented track |
| Hover fill | `#202532` | `#E4E7EE` | Interactive hover surface |
| Pressed fill | `#282E3D` | `#D8DCE6` | Instant pointer-down surface |
| Elevated overlay | `#191D28` | `#FFFFFF` | Command palette, menus, toasts, onboarding |
| Hairline border | `rgba(255,255,255,0.08)` | `rgba(17,24,39,0.09)` | Card dividers and flyout edge |
| Primary text | `#F4F5F7` | `#111827` | Headings, active labels, values |
| Secondary text | `#9CA3AF` | `#4B5563` | Descriptions, metadata, icons |

### Typography Hierarchy

- **Section headers (`14px`, Semibold, `-0.2px` tracking):** `Segoe UI Variable Display` establishes visual grouping without extra borders.
- **Rows & interactive labels (`13px`, Medium, `0px` tracking):** `Segoe UI Variable Text` balances scannability and compactness.
- **Metadata, pills & tabular values (`11–12px`, `+0.1–0.3px` tracking):** OpenType tabular numerals prevent horizontal jitter during live updates.

### Curated Accents

- **Blue (default):** `#0A84FF` dark / `#0070F3` light
- **Indigo:** `#5E6AD2` dark / `#4F46E5` light
- **Emerald:** `#10B981` dark / `#059669` light
- **Monochrome:** `#F4F5F7` dark (`#07080A` thumb) / `#111827` light

## Motion & Responsiveness

- **Keyboard summon (`Ctrl+Shift+Space`) & command bar (`Ctrl+K`):** `0ms` instantaneous focus response, paired with a spring-eased scrim overlay.
- **Symmetric tray flyout:** `140ms` `OutCubic` opacity + `6px` lift on open and symmetric downward fade on close (disabled when Windows animations are turned off).
- **Critically damped springs (`damping 1.0`):** Velocity-preserving `SpringValue` animations drive toggles (with pointer-down stretch & 1:1 drag), tab indicators, segmented controls, sub-view slides, and telemetry bars.
- **Direct manipulation & forgiveness:** Leading-edge throttled sliders (`35ms` audio / `75ms` display) respond immediately on drag, while non-modal completion toasts provide one-click Undo for wallpapers and hidden sync tasks.
