# Sminarium

**Turn a spare Android phone or tablet into an always-on computer for your AI agents — controlled securely from your daily phone, using the subscriptions you already pay for.**

> **Project status (December 2026):** [Sminarium is on Google Play](https://play.google.com/store/apps/details?id=com.vulcanusholdings.phoneisenough) since 24 December 2026 (3 (1.2), built from `lab/android-auth-lab`). It is tested on emulators and on real devices, a Pixel Tablet among them. The Play app is one Android 11+ (`minSdk 30`) app for both roles, with downloadable agent modules. The host needs [64-bit ARM Android](docs/MIN_ANDROID_VERSION.md).

<p align="center">
  <img src="docs/readme/hero-paradigm.png" alt="Illustration comparing a heavy desktop computer setup with a calm spare phone at home connected to your daily phone" width="900">
</p>

---

## Why an Old Phone?

Running your own always-on agents can mean buying a dedicated computer and configuring remote access. A spare Android phone or tablet already has a screen, battery, and Wi-Fi.

Reuse a compatible device or look for a used one. The [622 candidate models](docs/ANDROID_CANDIDATE_MODELS.md) are a starting point, not a compatibility list; the [five-market used phone guide](docs/SECOND_HAND_PHONE_MARKET.html) covers reuse and shopping (it is interactive: GitHub shows only its source, so download the file and open it in your browser). Run agent harnesses directly on the spare device with your existing accounts:

- **Lower financial barrier:** Reuse a phone you already own (`$0`) or a modest refurbished Android device instead of dedicated desktop hardware and separate API token billing.
- **Simple setup:** Install the same app on both devices, pair by QR or 6-digit code, and sign in through your mobile browser.
- **Keep useful hardware in service:** Leave the spare device plugged in with the screen off.
- **Direct phone link:** The app stores sessions, files, and sign-ins on your spare device. Your phones don't need a relay from us; agents still send task data to their own providers ([privacy policy](https://sminarium.com/privacy/)).

<p align="center">
  <img src="docs/readme/paradigm-shift.svg" alt="Comparison between the old dedicated computer paradigm and Sminarium" width="960">
</p>

---

## How It Works

Install the same app on both devices and pick each device's role. The easy way is [Google Play](https://play.google.com/store/apps/details?id=com.vulcanusholdings.phoneisenough). To build the lab APK yourself instead, you need JDK 17, Python 3, Go, Zig 0.15, Docker, and the Android SDK with Platform 36 and Build Tools 36.0.0. Stage the inputs first (`stage_harnesses.py`, then the toolset's `stage.py` and `build.py`), then run `python3 lab/android-auth-lab/build.py`; the commands are in [Build and run](AGENTS.md#build-and-run). Install the printed `auth-lab.apk` on each of your two devices with `adb install -r <path>` (USB debugging on). The `scripts/tablet` and `scripts/install-and-test` helpers are for the project's own test tablet, not your devices. On the spare device's pairing step, skip "Don't have the app yet?" (its code opens sminarium.com, for the Google Play app) and pair with the QR or the 6-digit code. The screens and steps below follow [first run and pairing](docs/PHONE_CLIENT.md#6-first-run-two-phases-then-the-rest).

1. **Prepare the spare phone or tablet (Host):** Plug it in, turn on **Always on**, and connect it to home Wi-Fi. Your own Tailscale network can reach it when you're away.
2. **Pair your daily phone (Client):** Scan the single-use QR code (valid for five minutes) or enter the 6-digit code (verified using SPAKE2). The paired devices verify each other's keys over TLS 1.3 ([pairing protocol](docs/PHONE_CLIENT.md#3-pairing-and-revoke)).
3. **Sign in with your accounts:** Open each provider's sign-in page in your mobile browser. The account pairings below don't require separate API keys.
4. **Start a task:** Carry on a conversation, change the model while the task is **Resting**, open **✦ Superpowers**, watch or use the agent's browser page, and preview generated images, PDFs, HTML reports, or SVGs.

<p align="center">
  <img src="docs/readme/setup-flow.svg" alt="Four-step setup: plug in a spare Android device, pair by QR or 6-digit code, sign in with your accounts, and control tasks from your daily phone" width="960">
</p>

### System Architecture

<p align="center">
  <img src="docs/readme/architecture.svg" alt="System architecture showing daily phone client, direct mTLS 1.3 link, and spare Android host with 5 agent harnesses, toolset, and pba-browser" width="960">
</p>

---

## What It Looks Like

<p align="center">
  <img src="docs/readme/app-screens.png" alt="Four app screens: the daily phone's Tasks tab with search, agent filters and grouped tasks; the Superpowers sheet with model and effort; a taken-over browser page with Give it back; and the spare tablet's dashboard" width="960">
</p>

<p align="center"><sub>Screens from emulators with made-up tasks and a test host; no real accounts.</sub></p>

---

## Key Capabilities

### Five Supported Agent Harnesses

Run these five harnesses on the spare device using these account pairings:

| Harness | Subscription / Account | Notes |
|---|---|---|
| **Codex** | ChatGPT plan | First-party device-code OAuth |
| **Claude Code** | Claude plan | First-party OAuth; supported tasks can continue in the Claude app |
| **Antigravity** | Google account | First-party OAuth |
| **Pi** | ChatGPT (`openai`) | Official OpenAI "Sign in with ChatGPT" integration |
| **Mistral Vibe** | Mistral account | [On-demand module](docs/PLAY_MODULES.md) in the Play app |

*Oh My Pi (`omp`) is paused, not offered or shipped. Its code remains behind an internal switch.*

### Built-In Computer Toolset & Live Browser (`pba-browser`)

- **Computer toolset (`lab/android-tools-lab`):** Includes `bash`, `ripgrep`, `git`, `curl`, `fd`, `jq`, `yq`, `sqlite3`, `pandoc`, `typst`, Poppler, `qpdf`, `ffmpeg`, and ImageMagick. Python 3 includes NumPy, pandas, SciPy, Matplotlib, pypdf, fpdf2, and the Paper Office forks for Word, PowerPoint, and Excel files. See [how Sminarium's Linux environment works](docs/LINUX_ENVIRONMENT.md) for how this Termux-derived userland is built, how it compares to normal Linux, and the diagrams under the hood.
- **Agents' WebView browser (`pba-browser`):** Agents can inspect HTML reports they create or browse public `https://` pages (`shot`, `text`, `pdf`, `snapshot`, `click`, `fill`). The WebView filter refuses device-local and private-network addresses on a best-effort basis; it is not LAN isolation, and some traffic (such as WebSocket connections) can't be filtered. Don't open untrusted pages on a network you care about. See the [limits in docs/BROWSER.md](docs/BROWSER.md#what-a-page-may-reach).
- **Live browser preview and takeover:** Tap **Watch** on the chat card to open the live view, or open **Live Browser** from **✦ Superpowers**. Tap **Use the page** to scroll, tap, or type; while you hold it, the agent's browser commands wait. Tap **Give it back** when you're done. A waiting command can return early, so the agent may need to retry it; the task doesn't always resume on its own. Typing is blocked only in password inputs and in fields the page marks as one-time codes or as card number, security code or expiry date; any other field (a cardholder name, an unmarked text box) takes your typing, and the agent can see it, for example in its next screenshot. Don't enter sensitive information in the shared browser.

<p align="center">
  <img src="docs/readme/browser-takeover-flow.svg" alt="The agent opens a page, Watch opens the live view, Use the page takes control and pauses the agent's browser commands, and Give it back lets the agent retry; text you type stays visible to the agent" width="960">
</p>

### Multi-Conversation & Multi-Task Experience

- **Conversations-first 2-tab home (`Tasks` / `Device & Setup`):** Opens directly into search, agent filter chips, and separate conversations grouped by *whose move it is* (**Needs you**, **Working on it**, **Didn't finish**, **Done**), keeping pairing health, sign-ins, and preferences neatly tucked on the second tab ([docs/ACP.md](docs/ACP.md), [docs/ACP_CLIENT.md](docs/ACP_CLIENT.md)).
- **Chat and the `✦ Superpowers` sheet:** The **Brain** section holds model and thinking-level controls. When a task is **Resting**, a model change takes effect on the next message. The sheet also gives access to files and branching; supported agents can take mid-turn steering from the reply composer.
- **Parallel tasks and output previews:** The host recommends a limit of one to three tasks at once based on RAM. Extra tasks wait for a slot. Preview images, PDFs, HTML, and SVGs on your daily phone. HTML and SVG previews are rendered on the host.

<p align="center">
  <img src="docs/readme/daily-experience.png" alt="Illustration of the redesigned daily phone workflow: task-first search and filters, ultra-calm chat with the Superpowers bottom sheet, and live browser takeover linked to the spare device" width="900">
</p>

### Direct Security & Optional Linux Mode

- **No Sminarium relay:** The two devices talk over home Wi-Fi or your own Tailscale network using mutual TLS 1.3, with pinned ECDSA P-256 keys in Android Keystore ([docs/PHONE_CLIENT.md](docs/PHONE_CLIENT.md)).
- **Optional Linux mode (`lab/linux-vm`):** Secondary backend using Google's Linux Terminal VM (Debian) on supported Android 15+ devices with AVF ([docs/LINUX_VM_MODE.md](docs/LINUX_VM_MODE.md)). Testing is paused. Compare it with the primary app-mode environment in [docs/LINUX_ENVIRONMENT.md](docs/LINUX_ENVIRONMENT.md).

---

## Documentation

| Document | Topic |
|---|---|
| [AGENTS.md](AGENTS.md) | Build, test and rules for contributors and coding agents |
| [docs/LINUX_ENVIRONMENT.md](docs/LINUX_ENVIRONMENT.md) | How the bundled Linux environment works, its diagrams, and how it compares to desktop Linux and Linux VM mode |
| [docs/ACP.md](docs/ACP.md) & [docs/ACP_CLIENT.md](docs/ACP_CLIENT.md) | Multi-turn session protocol and mobile client screens |
| [docs/BROWSER.md](docs/BROWSER.md) | Built-in `pba-browser` and live page takeover |
| [docs/PHONE_CLIENT.md](docs/PHONE_CLIENT.md) | mTLS 1.3 pairing, first run, sign-in, and connection protocol (the older [docs/PHONE_FLOW.md](docs/PHONE_FLOW.md) is an unimplemented historical draft) |
| [docs/PLAY_MODULES.md](docs/PLAY_MODULES.md) | On-demand modules and Play constraints |
| [docs/ANDROID_CANDIDATE_MODELS.md](docs/ANDROID_CANDIDATE_MODELS.md) & [docs/SECOND_HAND_PHONE_MARKET.html](docs/SECOND_HAND_PHONE_MARKET.html) | Android 11+ candidate devices and second-hand market research |
| [docs/ART_STYLE.md](docs/ART_STYLE.md) & [docs/MISTRAL_VIBE.md](docs/MISTRAL_VIBE.md) | Visual illustration guide and Mistral Vibe integration details |
| [docs/LINUX_VM_MODE.md](docs/LINUX_VM_MODE.md) & [docs/LINUX_VM_SPIKE.md](docs/LINUX_VM_SPIKE.md) | Optional Linux VM backend (`agentd`; testing paused per D91) |

---

## Repository Layout

- Website — <https://sminarium.com> (home, privacy policy, source offer) lives in its own public repository, [`vokativ/sminarium.com`](https://github.com/vokativ/sminarium.com).
- `lab/android-auth-lab` — Primary Android app (host & client roles, always-on service, ACP broker, `pba-browser`, sign-in flows, and suite runners).
- `lab/android-tools-lab` — Cross-compiled Termux `arm64-v8a` toolset and on-device selftest.
- `lab/android-lab-common` — Shared Java environment, process supervision, and build/ledger helpers.
- `lab/linux-vm` — Optional Debian Terminal VM backend (`agentd`; testing paused per D91).
- `lab/client` — Python client (`phonelink.py`, ACP end-to-end tests) and job API conformance checks ([docs/JOB_API.md](docs/JOB_API.md)).
- `lab/android-omp-probe`, `lab/android-pi-node-probe`, `lab/android-play-probe` — Active packaging/build probes (archived historical probes sit at tag `archive/pre-streamline-2026-12-08`).
- `scripts/` — Device locks (`scripts/tablet`, `scripts/oppo`), `scripts/install-and-test`, `scripts/plan`, `scripts/wscheck`, and review tooling.
- `docs/` — Architecture specs and `docs/readme/` visuals.

---

## Privacy

Keep API/OAuth credentials, signing keys, browser profiles, messages, device captures, and unredacted test artifacts out of Git. Use synthetic data in fixtures. Private logs go to `private-artifacts/` (git-ignored).

---

## Licence

Copyright Vulcanus Holdings, Inc. The public repository is [`vokativ/sminarium`](https://github.com/vokativ/sminarium).

- **The project:** GNU Affero General Public License version 3 only ([LICENSE](LICENSE), the FSF text, sha256 `0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0`). If you change the app and let other people use your version, including over a network, you have to offer them its source code.
- **The Play library exception:** an extra permission under section 7 of that licence, so the Google Play build can include Google's Play Feature Delivery library, whose source is not public ([PLAY-LIBRARY-EXCEPTION.txt](PLAY-LIBRARY-EXCEPTION.txt)).
- **The shims:** the four small compatibility libraries the app loads into the agents' own processes (`exec-compat`, `exe-override`, `omp-compat`, `glibc-compat` under `lab/*/native/`) are MIT ([LICENSES/MIT.txt](LICENSES/MIT.txt)), so loading them puts no condition on the agents.
- **Third-party programs** the app ships keep their own licences. The app lists every one, with its source code address and the written source offers, under Settings and about, then Licences (built by `lab/android-auth-lab/licences.py`).
- **The name and the icon** are not licensed, and the icon artwork (`lab/android-auth-lab/icon/*.svg` and the launcher and Play images made from it) is not under the AGPL: a published copy needs its own name, icon and application id ([TRADEMARKS.md](TRADEMARKS.md)).
- **Source of a released build:** each version of the app on Google Play has a tag in the public repository (`v1.2` for version 1.2). <https://sminarium.com/source/> links to it and lists the source of the third-party programs.

[REUSE.toml](REUSE.toml) maps every path to its licence in machine-readable form.

**Numbers and names you cannot look up.** The code and docs are written in a private repository. Issue and PR numbers, decision ids (such as D98) and some docs named in the text belong to it and are not published.
