# Art style: the app's illustrations

Written on 14 November 2026, after the owner's words of 13 November 2026. The prompts are in [ART_PROMPTS.md](ART_PROMPTS.md). This guide is derived from the app as it is (`lab/android-auth-lab/src/Ui.java`, `Glyphs.java`, `FirstRunArt.java`, `SignInArt.java`), not from a taste.

## The one style

**Flat vector, warm and calm.** Soft rounded shapes, one even dark outline, a small palette taken from the app, no gradients, no textures, no 3D, no words. It should look like it was drawn for the screen it sits on: like the app's own cards, tiles and badges, with a little more warmth.

The person it is for: non-technical, 25 to 50, on a phone or a tablet, reading the picture beside a plain sentence. The picture says one thing. It never needs a caption to be understood, and it never carries the sentence.

## Palette (from `Ui.java`; the app is light only, there is no dark theme)

| Role in a picture | Colour | Hex |
|---|---|---|
| Outline and darkest ink | warm charcoal (`TEXT`) | `#24251F` |
| Main accent: devices' screens, buttons, checks, the thing to look at | teal (`ACCENT`) | `#006B63` |
| Light accent fill | pale teal (`USER_BG`) | `#E1EFEB` |
| Light surfaces (screens, sheets, cards) | cream (`SURFACE`) | `#FFFEFA` |
| Panel and background tint | sand (`SURFACE2`) | `#EEEAE2` |
| The page's own background | paper (`PAGE`) | `#F8F6F1` |
| Secondary lines and shadows | warm grey (`MUTED`) | `#626257` |
| One small highlight, at most one per picture: "look here" | soft amber (`NEEDS_BAND` / `NEEDS_TINT`) | `#F2DEAF` / `#FFF2D8` |
| Link-like blue, only when a browser is drawn | `LINK` | `#075D78` |

Amber is the app's "needs you" colour and is never an action colour: use it only as a soft halo or tint behind the one thing the user must look at. Red and green are not used (they are the app's states: do not suggest "failed" or "done" by colour; a check is teal).

## Shapes, line and corners

- **Outline:** one weight for the whole picture, about 2.5 to 3 % of the picture's height (4 % for the small step icons), round caps and round joins, colour `#24251F`. The app's cards and tiles use a 1 to 2 dp outline in the same warm family.
- **Corners:** generously rounded. A box's corner radius is about 16 % of its shorter side (the app's buttons are 14 dp, cards 16 dp, step tiles 16 % of their side). No sharp corners except a plug's pins.
- **Shapes:** simple, geometric, a little chunky, symmetrical where it can be: a tablet, a phone, a window, a sheet, a bubble. Details are dots, bars and blank lines, never letters.
- **Fills:** flat. At most one soft flat ground shadow (an oval of `#EEEAE2`, slightly darker than the background) under standing objects.
- **Perspective:** none. Front view, the way the app draws a phone or a tablet.
- **Typography feel:** the app speaks in Android's plain sans at 16 sp, with bold only for the action. The pictures match it by being plain: no decoration, no flourish.

## Backgrounds

The pictures are placed on the app's cards (`SURFACE2`) or the page (`PAGE`). They are generated on one flat background colour (`#EEEAE2`, edge to edge) and the build makes that colour transparent, so a picture sits on either one. Nothing in the picture may touch the edge: keep at least 8 % of empty margin on every side. There are no dark variants because the app has none; if a dark theme comes, the pictures are regenerated with `#24251F`-family backgrounds and a light outline, from the same prompts.

## Do

- One idea per picture; the same devices look the same everywhere (the tablet is always teal-framed with a cream screen, the phone is always cream with a charcoal outline and a teal screen).
- Show the action as shapes: a tap as a small round pointer, a copy as two overlapping sheets, "approved" as a teal disc with a white check.
- Keep detail large enough to read at 64 dp (about 170 px on a phone, 112 px on a tablet at normal density): nothing thinner than the outline.
- Keep contrast: charcoal outline on every shape, teal `#006B63` against cream `#FFFEFA` is about 6.3 : 1; pale teal and sand tints are for fills only, never for the thing that must be seen.
- Make every picture work in grayscale: the meaning is in the shape, not the hue.
- Use blanks for personal things: an empty avatar, blank grey bars where an address would be, dots where a code would be.

## Don't

- **No words, letters, digits or symbols that read as text inside any picture.** Words come from the app (it translates, scales and reads them aloud). A "Copy" button is drawn as its icon.
- **No logos, trademarks or lookalikes**: nothing of OpenAI, Anthropic, Google, Mistral, Chrome, Android or any phone maker. Browsers are generic windows, phones and tablets are generic rounded rectangles with no brand mark. The agents' tiles stay our own monograms (`Glyphs.java`: original silhouettes with a two-letter code, "not logos and copy no vendor mark"); the brand disclaimer under them still applies (`Wording.BRAND_DISCLAIMER`).
- **No real account, email, name, token, code or address**, and no QR-like pattern that could be scanned or mistaken for one.
- No people's faces; no hands with fingers (a round pointer stands for a tap).
- No gradients, glows, drop shadows, glass, 3D, photographic textures, noise, watermarks or signatures.
- No red or green status colours, no warning triangles, no sad or alarming scenes: the app is calm.
- No picture the screen needs in order to make sense: the screen's words must still be complete if the image fails to load.

## How the pictures are used

Pictures live in `lab/android-auth-lab/assets/art/` as lossless WebP with transparency, at one size (about 2.7 times the largest size the layout shows), and are drawn by `ArtView` with the aspect kept: never stretched, never larger than the layout's own maximum (a column of at most 560 dp), never taller than the room the screen leaves for the buttons. Every picture has a content description from `Wording`. The pictures are decoration plus meaning, never the only carrier: the sentence beside them says the same.

Regenerating: the prompt, the negative prompt and the model are recorded per picture in [ART_PROMPTS.md](ART_PROMPTS.md); keep that table up to date when a picture changes.
