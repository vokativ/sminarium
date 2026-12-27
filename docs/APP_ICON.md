# The app's launcher icon

**Status: chosen by the owner on 28 November 2026 (icon 02, on night indigo), replacing "Three waves" (D85).** He had asked for more space between the interwoven parts and a different background; "Two wisps" on night indigo was picked from four designs and four fields. Not seen on a screen with themed icons on (an emulator would not theme any icon); a check on a phone is still open.

## What it shows

A house, the same silhouette as before, standing in a night field with a soft square of warm light in it. Two separate wisps of light flow round it, a cream one and an ice-blue one, each thin at its tail, bright at its head, with a soft glow around it. They never touch or cross, so there is clear air between them. Why: the device lives at home (house), it is a screen (the square of light), and the light is something alive that can reach out and do things. Not a provider's logo, not a robot, not a sparkle.

The owner, 28 November 2026 And about the green field So the field is night indigo `#171C4A`, with no green, no crescent or star, no arch or dome (the roof is a plain pitched triangle with slightly softened corners; the glow is a square, never a crescent). The house body is a lifted indigo `#262F74`, the wisps cream `#FFF3D6` and ice-blue `#C4E8F7`, the glow amber `#F7D58C` with a `#FFF8E6` core. These colours are new for the icon only; the app's own screens (palette in [ART_STYLE.md](ART_STYLE.md)) are untouched by this change.

The art is one drawing for every size, as before: two independent reads found that Android cannot choose art by rendered size (resources follow screen density). The wisps are thick enough to survive 48 px, the glow is a stack of translucent shapes, and the house body keeps the silhouette readable where the wisps leave gaps.

## How it was chosen

The exploration (design sheets, masks, themed layers, a 48 px home-screen row next to made-up neighbours, and the merged icon for reference) is in `private-artifacts/owner-review/2026-11-28-icon-wisps/` (git-ignored; `make_wisps.py` is there, random seed 197965779, which drives each wisp's sway phase and start jitter). Four designs: 01 Three feathers, 02 Two wisps, 03 One long wisp, 04 Four wisps with motes; four fields: night indigo, dusk violet, warm charcoal-navy, app cream. The `review` role (openai-codex/gpt-6.2-sol, run ad hoc, two rounds) picked 02 on night indigo both times; it read the first draft's flame glow as a candle or lantern and an orbit design as a crescent or dome, so both were removed. It found no Quran or prayer-app read in the revised designs. The producer is anthropic/claude-sonnet-5-5.

## Files (all in `lab/android-auth-lab/`)

| File | What |
|---|---|
| `icon/foreground.svg`, `background.svg`, `monochrome.svg` | the sources of truth (the Play icon is composed from foreground + background) |
| `icon/svg_to_resources.py` | turns them into everything below (needs `rsvg-convert` and ImageMagick); run it after changing an SVG. The foreground may use `path`, `circle` and `rect` with `fill`, `fill-opacity` and `stroke` |
| `res/drawable/ic_launcher_foreground.xml`, `ic_launcher_background.xml` | VectorDrawables (108 dp canvas, art inside the 66 dp safe circle; translucent layers as `fillAlpha`) |
| `res/drawable-nodpi/ic_launcher_monochrome.png` | the themed-icon layer for Android 13+, 648 px, black on transparent. A bitmap on purpose: the soft glow is partial opacity in a luminance mask |
| `res/mipmap-anydpi/ic_launcher.xml`, `ic_launcher_round.xml` | the adaptive icon (background, foreground, monochrome) |
| `play/ic_launcher-512.png` | the Play listing icon: 512 x 512, 32-bit PNG with alpha, full-bleed square, no mask, no shadow |

minSdk is 30, so adaptive icons (API 26) are always available and there are no legacy PNG mipmaps. `AndroidManifest.xml` sets `android:icon` and `android:roundIcon`; `build.py` compiles `res/` into the APK and records its files in the build provenance; `bundle.py` compiles it into the bundle's base module.

## Tested

See the PR. Not tested by a person: how the icon reads next to a user's real home screen, and the themed icon with a real wallpaper tint.
