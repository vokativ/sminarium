# Art prompts: every picture the app draws, where it is, and how it was made

Written on 14 November 2026 for the owner's words of 13 November 2026. The style is in [ART_STYLE.md](ART_STYLE.md); every prompt below is written in its terms. The pictures are in `lab/android-auth-lab/assets/art/`; a contact sheet of all of them is [art/gallery.png](art/gallery.png).

![All the illustrations](art/gallery.png)

## What had placeholder art, and what it is now

| Place | Was | Now |
|---|---|---|
| The two roles of the host's first run (`FirstRunActivity.roleHalf`) | `FirstRunArt.RoleArt`: boxes drawn in code with "Placeholder art" written on them | `role-device`, `role-phone` |
| The steps of a sign-in, the Copy button, copying the address (`PhoneActivity.showSteps`) | `SignInArt`, then seven `step-*` pictures and `copy-page`, `copy-address` (14 November 2026) | **removed 21 November 2026**: the owner's approved, blurred screenshots (`assets/signin`, `signin_shots.py`, #140 R6-14) replaced them |
| The agents' tiles ("shields") on the sign-in list (`PhoneActivity.cardView`) | the tile's mark was already final (`Glyphs.mark`: our own monograms); only a caption "Placeholder art" under the grid said otherwise | caption removed. **No generated picture:** see below |
| "Get the app" store-link code (`FirstRunActivity.renderApp`, `PairActivity`) | a hatched square with "Placeholder art" (until release 2 (1.1)) | **a real QR code since release 3 (1.2)** (owner, 15 December 2026): `QrView` encodes https://sminarium.com/ (`FirstRunActivity.appCode`), and the website links to the store. A QR is data, not an illustration: an image model must never draw one |

**Why the agents' tiles are not generated.** The tiles are the app's own monograms, drawn in code (`Glyphs.java`): an original silhouette per agent, a two-letter code or a sign, an outline, the company's colour. They are crisp at any size, carry their code from `Wording`, work in grayscale (each agent has its own silhouette) and are tested for contrast. A model-drawn "shield" would have to be six consistent marks in six company colours without copying anyone's logo, and could not be told apart from a lookalike by anyone reading the picture: the owner's naming rules and the brand disclaimer (`Wording.BRAND_DISCLAIMER`) put that risk on us. The generated art therefore never draws an agent, a company or a vendor mark.

## Shared text of every request

The tool (`generate_image`) takes `subject`, `scene`, `composition`, `lighting`, `style`, `aspect_ratio`, `image_size`. These three are the same in every request; each picture adds its own `subject`, `composition`, aspect and its outline weight.

- **`scene`** (the background; the build makes this colour transparent, so it must be one flat colour): Plain flat background of ONE solid colour #EEEAE2 filling the whole image edge to edge: no vignette, no gradient, no texture, no floor line, no wall.
- **`lighting`:** No lighting effects. At most one flat soft oval ground shadow in slightly darker sand under standing objects.
- **`style`** (the style guide as an instruction, with the negatives folded in): Flat vector illustration, soft rounded shapes, one uniform dark warm-charcoal outline (#24251F) with round caps and round joins, limited palette only: deep teal #006B63 as the accent, pale teal #E1EFEB, cream #FFFEFA, sand #EEEAE2, warm grey #626257, and at most one small soft amber #F2DEAF highlight. Flat fills, no gradients, no textures, no 3D, no perspective, front view. Absolutely no text, no letters, no digits, no logos, no brand marks, no faces, no hands, no QR-like patterns, no red, no green, no watermark. Outline thickness (per picture, below). Corner radius about 16 percent of each box's shorter side.

Icon compositions used the sentence "Square, one single icon-like object group centred, filling about 70 percent of the frame, at least 14 percent empty margin on every side, nothing cropped." (the wide ones, "fills about 80 percent of the frame width, at least 10 percent empty margin on every side").

## How the files are made and shipped

1. The tool returns a WebP (about 1250 to 1450 px, 650 to 730 KB). Raw takes are kept in `private-artifacts/art/raw/` of the working checkout, not in git.
2. `python3 lab/android-auth-lab/art_process.py <take> <name> --box WxH` makes the model's background colour transparent (a flood fill from the four corners, 3 % tolerance, so the same colour inside a drawing stays), trims the empty border, fits the picture into the box and writes `assets/art/<name>.webp` (lossy quality 88, lossless alpha). Icons: a 384 x 384 box; role pictures: 960 x 720; the two wide ones keep their own shape at 960 px wide.
3. `build.py` packs `assets/art/*.webp` into the APK, stored (they are compressed already). `tests/test_art.py` checks that `Art.java`, the folder and this document name the same pictures, that each file has an alpha channel, and that the total stays under 1.5 MB.
4. In the app, `Art.Picture` draws a picture with its aspect kept, never wider than a stated width, never taller than the room the screen leaves (the role pictures in landscape are at most 30 % of the screen height, so both buttons stay in view); `SignInArt.Steps` fits each icon into its tile. A picture that cannot be read draws nothing; the screen's words are complete without it.

Total: 170 KB for the 11 pictures.

## The pictures

### `role-device`

- **Where:** `lab/android-auth-lab/src/FirstRunActivity.java:171` (`roleHalf`, called with `device = true` from `renderRole`, line 155); was `FirstRunArt.RoleArt`.
- **What it must say:** This device is the spare one: it stays at home, on a shelf, plugged into the wall, and the agents run on it.
- **File:** `lab/android-auth-lab/assets/art/role-device.webp`, 960x720 px, 36.8 KB (lossy WebP, lossless alpha).
- **Size on a phone** (1080 x 2400, 420 dpi = 411 x 914 dp; upright and on its side): card 183 x 137 dp (480 x 360 px) in the left half, side by side with the other card; in landscape the card is at most 30 % of the screen height.
- **Size on a tablet** (2560 x 1600, 276 dpi = 1484 x 927 dp; landscape and upright): portrait: card about 380 x 285 dp (655 x 490 px); landscape: card at most 371 x 278 dp (640 x 480 px), left-aligned over its caption.
- **Light / dark:** light only: the app has no dark theme (`Ui.java`: "Light mode only").
- **Prompt** (the request's `subject`, `composition`, `aspect_ratio`, `image_size`; the shared `scene`, `lighting` and `style` below are added, with this picture's outline weight):

  > A spare tablet standing upright on a simple light-wood shelf at home: teal frame, cream screen showing a pale teal chat bubble above three teal dots. A short grey cable runs from the tablet's right edge to a wall power socket drawn as a rounded white square on the right, with its plug in it. A small potted plant with teal leaves stands on the shelf to the left of the tablet. Calm, cosy, at home, plugged in. There is NO window, NO lamp, nothing else. Nothing written.
  >
  > Composition: 4:3 landscape, scene centred with at least 10 percent empty margin on every side, everything fully inside the frame.  Aspect ratio 4:3, size 1536x1024.  Outline: about 3 percent of the image height..

- **Negative prompt:** the tool has no negative field, so the negatives are written into `style` as "no ..." (below), and these are the things to refuse on a re-roll: text, letters, digits, words, captions, logos, brand marks, trademarks, vendor icons, faces, hands, fingers, photographs, 3D, gradients, glow, drop shadows, textures, noise, watermark, signature, QR code, barcode, red, green, warning triangle, any real name, email, address or code, thick cropped edges, objects touching the image border.
- **Provenance:** model `openai-codex/gpt-image-2` (the tool reports `gpt-image-2-codex`), generated 14 November 2026 through omp's `generate_image`; kept take `role-device-v2.webp` (tool quality: low); processed with `lab/android-auth-lab/art_process.py` (background colour to alpha, trim, fit).

### `role-phone`

- **Where:** `lab/android-auth-lab/src/FirstRunActivity.java:171` (`roleHalf`, `device = false`, line 160); was `FirstRunArt.RoleArt`.
- **What it must say:** This is the phone you carry: you give tasks from it (the bubble) and they go to the device at home (the dotted line to the house).
- **File:** `lab/android-auth-lab/assets/art/role-phone.webp`, 960x720 px, 33.1 KB (lossy WebP, lossless alpha).
- **Size on a phone** (1080 x 2400, 420 dpi = 411 x 914 dp; upright and on its side): card 183 x 137 dp in the right half.
- **Size on a tablet** (2560 x 1600, 276 dpi = 1484 x 927 dp; landscape and upright): same as the tablet picture, in the right half.
- **Light / dark:** light only: the app has no dark theme (`Ui.java`: "Light mode only").
- **Prompt** (the request's `subject`, `composition`, `aspect_ratio`, `image_size`; the shared `scene`, `lighting` and `style` below are added, with this picture's outline weight):

  > The phone you carry: an upright rounded cream phone with a charcoal outline and a teal screen holding a white chat bubble with three teal dots, standing centred. A pale teal speech bubble with three dots floats above and to the right of it. From the phone a soft dotted curved line in warm grey leads to the right to a small simple house shape with a teal roof, meaning tasks sent from here go to the device at home. A small amber sparkle near the bubble. Nothing written.
  >
  > Composition: 4:3 landscape, scene centred with at least 10 percent empty margin on every side, everything fully inside the frame.  Aspect ratio 4:3, size 1536x1024.  Outline: about 3 percent of the image height..

- **Negative prompt:** the tool has no negative field, so the negatives are written into `style` as "no ..." (below), and these are the things to refuse on a re-roll: text, letters, digits, words, captions, logos, brand marks, trademarks, vendor icons, faces, hands, fingers, photographs, 3D, gradients, glow, drop shadows, textures, noise, watermark, signature, QR code, barcode, red, green, warning triangle, any real name, email, address or code, thick cropped edges, objects touching the image border.
- **Provenance:** model `openai-codex/gpt-image-2` (the tool reports `gpt-image-2-codex`), generated 14 November 2026 through omp's `generate_image`; kept take `role-phone-v1.webp` (tool quality: low); processed with `lab/android-auth-lab/art_process.py` (background colour to alpha, trim, fit).


## Regenerating one

Call `generate_image` with the picture's `subject` and `composition` from its entry, the shared `scene`, `lighting` and `style`, the aspect and size; look at the take against [ART_STYLE.md](ART_STYLE.md) (no words, one outline weight, the palette, margins, nothing touching the edge); run `art_process.py`; update the provenance line here (take, date, quality). If the model draws text, a logo, a QR-like pattern, a face or a hand, throw the take away. Do not edit a take by hand.
