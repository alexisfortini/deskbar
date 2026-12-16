# Deskbar Design System (`DESIGN.md`)

A calm, monochrome-first Windows 11 flyout utility designed for speed, legibility, and zero visual clutter.

## Visual Principles

1. **Monochrome base, single deliberate accent.** Sliders, progress fills, and network telemetry stay neutral gray/silver so your eyes land only on active tabs, selected states, and primary toggles.
2. **One job per control group.** Related actions sit inside hairline-separated groups with generous whitespace rather than borders around every row.
3. **Opaque, sharp rendering.** Uses native Windows 11 rounded corners (`DWMWCP_ROUND`) and an opaque surface so ClearType text stays crisp at every DPI, paired with elevated overlay surfaces, scrims, top catchlight borders, and Windows High Contrast adaptation.
4. **Adaptive by hardware and state.** Missing capabilities (disconnected Bluetooth, laptops without DDC/CI, PCs without RGB hardware, uninstalled vendor utilities) step aside automatically.

## Tokens

### Surfaces & Ink

| Token | Dark (Default) | Light | Role |
| --- | --- | --- | --- |
| Background canvas | `#090A0E` | `#FAFAFB` | Primary flyout surface |
| Subtle fill | `#12141A` | `#F1F2F5` | Inputs, preset tiles, segmented track |
| Hover fill | `#191C24` | `#E7E9EE` | Interactive hover surface |
| Pressed fill | `#212530` | `#DCE0E8` | Instant pointer-down surface |
| Elevated surface | `#171A23` | `#FFFFFF` | Command palette, menus, toasts |
| Hairline border | `rgba(255,255,255,0.08)` | `rgba(17,24,39,0.09)` | Section dividers and flyout edge |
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
