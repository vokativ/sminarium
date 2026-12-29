# AGENTS.md: working on this repository

For people and coding agents. Sminarium turns a spare Android phone or tablet into an always-on computer for your AI agents (Codex, Claude Code, Antigravity, Pi, Mistral Vibe), reachable from the phone you carry. [README.md](README.md) explains the product; [CONTRIBUTING.md](CONTRIBUTING.md) says how to report a problem or propose a change.

## How this repository is made

Development happens in a private repository. Each version arrives here as one commit, and nothing is committed here directly. So:

- Comments and docs mention issue and PR numbers, decision ids (such as D98) and docs that are not published here. They are history, not something you need to follow.
- "The owner" in comments and docs is the project's maintainer. Rules about the owner's tablet or phone are about the project's own test devices, not yours.

## Where things are

- `lab/android-auth-lab`: the Android app, for both roles (the spare device and the daily phone).
- `lab/android-tools-lab`: the command-line tools the app ships, built from Termux recipes.
- `lab/client`: a Python client for the phone link, and its tests.
- `lab/linux-vm`: the optional Linux mode. Testing is paused.
- [docs/LINUX_ENVIRONMENT.md](docs/LINUX_ENVIRONMENT.md) (the bundled Linux environment, shims, and comparison with desktop Linux), [docs/ACP.md](docs/ACP.md) (sessions), [docs/PHONE_CLIENT.md](docs/PHONE_CLIENT.md) (pairing and the phone link), [docs/JOB_API.md](docs/JOB_API.md) (one-shot jobs), [docs/BROWSER.md](docs/BROWSER.md) (the agents' browser).

## Rules for a change

1. Keep `minSdk 30` and one app for both roles.
2. Never print, log or commit a token, a sign-in, a signing key or a personal detail. Use made-up data in tests.
3. Pin every downloaded input by hash, from its official source.
4. Do not patch the agents' programs.
5. Add or update a test with every change in behaviour, and run the checks below. Say what you did not test.
6. The device helpers (`scripts/tablet`, `scripts/oppo`, `scripts/install-and-test`) are for the project's own devices. Use an emulator or your own spare device, and never a device whose sign-ins you want to keep: some device tests remove the app's data.

## Build and run

Tools: Linux on x86-64, JDK 17, Zig 0.15, Go, Python 3.11 or newer, Node with npm (only to download packages), Docker (for the Termux builds in `lab/android-tools-lab/recipes/`), and the Android SDK with Platform 36 and Build Tools 36.0.0. Set `JAVA_HOME` to your JDK 17 and `ANDROID_HOME` to the SDK. Keep about 40 GB free, 10 GB of it for the Docker image.

**A build from an empty machine is your own build, not a copy of the Play release.** The two `inputs.lock.json` files name every file the release was built from, by SHA-256. Termux and Alpine remove old versions from their servers, so many of those files can no longer be downloaded. The steps below take today's versions, each checked against its publisher's checksum, and rewrite the pins and locks **in your checkout**. Do not send those changes back. If you do have the release's files in the cache, skip the first block: the builders then check every one of them against the unchanged locks.

Get the inputs (about 3 GB, plus the Docker image):

```sh
python3 lab/android-auth-lab/stage_harnesses.py                              # the agents, from their official sources
python3 lab/android-auth-lab/stage_base.py --current                        # Node, the musl loader, the QR library
lab/android-tools-lab/recipes/build.sh --current-deps python-cffi python-matplotlib libwebp libandroid-utimes libandroid-complex-math   # in Docker
python3 lab/android-tools-lab/stage.py                                      # the other tools, from Termux
python3 lab/android-tools-lab/build.py --update-lock                        # the toolset's lock first, then the app's
python3 lab/android-auth-lab/build.py --update-lock
```

These are new versions of other people's programs, so an update of theirs can break a step at any time: please open an issue if one does.

Build and install:

```sh
python3 lab/android-auth-lab/build.py             # the app; prints the path of auth-lab.apk
adb install -r <path>/auth-lab.apk                # on each of your two devices
```

Inputs are cached in `~/.phone-agent-harness-cache/`; outputs go to `~/.phone-based-agent-android-lab-*`. The app's licence screen shows the release's versions, not those of your build. `lab/android-auth-lab/licences.py` makes that list and still names some of the release's versions itself, so correct it and run it before you give your build to anyone.

## Tests

```sh
scripts/wscheck --all              # every workstation test, in parallel; needs no device
scripts/wscheck --target <file>    # one test file
```

Some tests skip themselves when a tool is missing, so read the skip count too.

## Licence

AGPL-3.0-only, with the additions in [README.md](README.md#licence). The name and the icon are not licensed: [TRADEMARKS.md](TRADEMARKS.md).
