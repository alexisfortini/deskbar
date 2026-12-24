# 📐 Deskbar Design System

A calm, monochrome-first desktop flyout utility for **Windows 11** and **macOS** designed for speed, legibility, and zero visual clutter.

---

## 🎨 Principles

1. **Compact `378 × 490` zero-scroll discipline.** Every primary workflow fits cleanly inside the flyout with `verticalScrollBar().maximum() == 0` and zero text clipping across Windows `100%` / `150%` DPI and macOS Retina `2.0×` DPR.
2. **Depth suited to each OS.** Layered opaque obsidian/light surfaces on Windows preserve crisp ClearType text, while native AppKit vibrancy blends seamlessly into the macOS desktop.
3. **Monochrome base, deliberate accent.** Capsule sliders, bento telemetry bars, and sparklines stay neutral so accent color lands only on active states, key toggles, and semantic alerts (`75%` amber / `90%` coral).
4. **Adaptive by hardware and state.** Missing capabilities (disconnected Bluetooth, laptops without DDC/CI, machines without RGB hardware, uninstalled vendor tools) step aside automatically.

---

## 🪟 Platform Surface Treatment

| Platform | Window Frame | Material / Depth | Typography |
| --- | --- | --- | --- |
| **Windows 11** | Crisp opaque canvas with DWM rounded corners & subtle border | Layered `#0B0D12` / `#13161E` (dark) and `#EBEEF3` / `#FFFFFF` (light) with `1px` top catchlight | `Segoe UI Variable Display` & `Segoe UI Variable Text` (ClearType-safe) |
| **macOS** | Borderless floating panel with native rounded corner mask & drop shadow | AppKit `NSVisualEffectView` vibrancy via `backdrop.py` | `SF Pro` (`NSFont` system font stack) at Retina `2.0×` DPR |

---

## 🎛️ Design Tokens

### Surfaces & Ink

| Token | Dark (Default) | Light | Role |
| --- | --- | --- | --- |
| Background canvas | `#0B0D12` | `#EBEEF3` | Primary flyout canvas |
| Elevated card | `#13161E` | `#FFFFFF` | Section cards with top catchlight |
| Subtle fill | `#181C26` | `#EEF0F4` | Bento tiles, preset pills, segmented track |
| Hover fill | `#202532` | `#E4E7EE` | Interactive hover surface |
| Pressed fill | `#282E3D` | `#D8DCE6` | Instant pointer-down surface |
| Elevated overlay | `#191D28` | `#FFFFFF` | Command palette, menus, toasts, onboarding |
| Hairline border | `rgba(255,255,255,0.055)` | `rgba(17,24,39,0.065)` | Card dividers and flyout edge |
| Primary text | `#F4F5F7` | `#111827` | Headings, active labels, values |
| Secondary text | `#9CA3AF` | `#4B5563` | Descriptions, metadata, icons |

### Typography Hierarchy

- **Section headers (`14px`, Semibold, `-0.2px` tracking):** Establish visual grouping without heavy boxes.
- **Rows & interactive labels (`13px`, Medium, `0px` tracking):** Balance scannability and compactness.
- **Metadata, pills & tabular values (`11–12px`, `+0.1–0.3px` tracking):** Tabular numerals prevent horizontal jitter during live telemetry updates.
- **Compact chip toggles (`chipToggle` role):** Zero vertical bloat so inline controls like the Wallpaper **Sync** chip stay centered at `20px` height.

---

## 🌈 Curated Accents

- **Blue (default):** `#0A84FF` dark / `#0070F3` light
- **Indigo:** `#5E6AD2` dark / `#4F46E5` light
- **Emerald:** `#10B981` dark / `#059669` light
- **Monochrome:** `#F4F5F7` dark (`#07080A` thumb) / `#111827` light

---

## 🌌 GPU Shader Wallpaper Language

The six [abstract wallpapers](../README.md#-live--4k-gpu-shader-wallpapers) use a small set of visual cues from mission control displays. A silhouette, a flowing signal or an orbital path holds the eye. Leave space around it for icons. Keep highlights narrow, motion slow and the background quiet.

| Preset | Form |
| --- | --- |
| **Spectrum** | Broad satin folds with fine highlights extending across the entire display |
| **Aurora** | Translucent curtains with fine vertical detail |
| **Eclipse** | A moving crescent and a fine opposite rim of light |
| **Orbit** | Nine tilting paths with one traveling point per ring |
| **Prism** | Two translucent triangular prisms with a beam passing through their faces |
| **Starlight** | A drifting band of points that brighten and fade independently |

All six traverse the full color wheel. The anchor hue follows the associated RGB effect, with additional colors spread around that hue. Geometry has its own clock so a faster color cycle never speeds up the movement. Fixed dithering keeps gradients smooth without adding animation to the background. Settings uses the software renderer for small previews, leaving OpenGL idle until needed.

---

## ⚡ Motion & Micro-Interactions

- **Keyboard summon (`Ctrl+Shift+Space`) & command bar (`Ctrl+K` / `⌘K`):** `0ms` instantaneous focus response paired with a smooth scrim overlay.
- **Symmetric tray flyout:** `140ms` `OutCubic` opacity + `6px` lift on open and symmetric fade on close (automatically respects OS reduced-motion settings).
- **Critically damped springs (`damping 1.0`):** Velocity-preserving `SpringValue` animations drive toggles (with pointer-down stretch & 1:1 drag), tab indicators, segmented controls, sub-view slides, and telemetry bars.
- **Direct manipulation & forgiveness:** Leading-edge throttled sliders (`35ms` audio / `75ms` display) respond immediately on drag, while non-modal completion toasts provide one-click Undo for wallpapers and hidden sync tasks.
