# Our own Termux packages

Termux recipes for packages that neither Termux main nor TUR provides. They are cross-compiled for aarch64 on the workstation with Termux's official build system, against the same Termux `python` (3.14.6-1) and `python-numpy` (2.5.4) the lab ships.

| Package | Version | Recipe | Why |
|---|---|---|---|
| `python-cffi` | 2.1.1 | [`python-cffi/build.sh`](python-cffi/build.sh) (setuptools wheel, like Termux's `python-kiwisolver`) | Termux compiles cffi on the user's phone through pip; `python-cryptography` needs it |
| `python-matplotlib` | 3.11.2 | [`python-matplotlib/build.sh`](python-matplotlib/build.sh) (meson-python, like Termux's `python-contourpy` and TUR's `python-pandas`) | Not packaged anywhere; built against Termux's FreeType, libraqm and Qhull, Agg backend only |
| `libwebp` | 1.6.0 | Termux's own recipe in the pinned termux-packages tree, unmodified | Termux's `.deb` (NDK r27c) has 4 KB-aligned `libwebp`, `libwebpmux`, `libwebpdemux`, `libsharpyuv` (backlog §15, 22 November 2026) |
| `libandroid-utimes` | 0.4 | the same, unmodified | Termux's `.deb` (NDK r26b) is 4 KB-aligned; Pandoc needs it |
| `libandroid-complex-math` | 0.2 | the same, unmodified | Termux's `.deb` (NDK r26b) is 4 KB-aligned; SciPy needs it |

A name with a directory here is built from our recipe; a name without one is built from the recipe in the pinned termux-packages tree as it is (`build.sh` checks that it exists). Rebuilding a Termux package keeps Termux's version and `.deb` file name.

## Build

```sh
lab/android-tools-lab/recipes/build.sh python-cffi python-matplotlib libwebp libandroid-utimes libandroid-complex-math
python3 lab/android-tools-lab/stage.py                  # a full stage (takes whatever Termux publishes that day), or
python3 lab/android-tools-lab/stage.py --local-only     # only swap our rebuilt .debs into the existing stage, nothing else
python3 lab/android-tools-lab/build.py --update-lock   # commit inputs.lock.json (the auth lab checks the toolset against it)
```

- **Build system:** [termux-packages](https://github.com/termux/termux-packages) at commit `e71e4cd408f82f53ff0063be22745f6495357f60` (16 October 2026), fetched as a source tarball and checked by SHA-256. NDK r30, API 24.
- **Container:** `ghcr.io/termux/package-builder@sha256:44999857244619e25bc8e3427904a16d36cc0c0e087704af039e5bdf94814ac9`, run with termux-packages' seccomp profile and FUSE (as its `scripts/run-docker.sh` does, without the sudo/AppArmor steps).
- **Dependencies** are downloaded inside the container by `build-package.sh -I` from packages.termux.dev. termux-packages checks the repository's GPG-signed `Release` file and each `.deb`'s SHA-256.
- **Outputs:**
  - `.deb` files go to `~/.phone-based-agent-android-lab-tools/local-debs/`;
  - [`record-build.py`](record-build.py) writes [`local-packages.json`](local-packages.json): hash, size, control fields, recipe hash, termux-packages commit, builder image, build log hash, the dependency versions the build used, and every ELF's 16 KB alignment and `DT_NEEDED`;
  - it refuses a build made against a different `python` or `python-numpy` than `inputs.json` pins;
  - it refuses a package with any ELF whose LOAD segments are not 16 KB-aligned (NDK r30 links 16 KB by default; our two recipes also pass `-Wl,-z,max-page-size=16384`);
  - the build logs (curl progress removed) are in [`logs/`](logs/).
- **`stage.py`** installs a local package only if the `.deb` matches `local-packages.json`.

A rebuild is not byte-for-byte reproducible, so rebuilding updates `local-packages.json`; commit it with the new logs.
