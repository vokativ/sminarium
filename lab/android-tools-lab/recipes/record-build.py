#!/usr/bin/env python3
"""Record one package built by recipes/build.sh: copy its .deb to the local package directory and write its
hash, control fields, ELF alignment, the build log's hash and the dependency versions it was built against into
recipes/local-packages.json. stage.py installs local packages only if they match this manifest.

Usage: record-build.py <package> <termux-packages/output> <build log>
"""
import gzip
import hashlib
import importlib.util
import json
import re
import shutil
import sys
import io
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent
MANIFEST = HERE / "local-packages.json"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stage = load("tools_stage", LAB / "stage.py")
build = load("tools_build", LAB / "build.py")


def control_fields(data):
    """Fields of the control file in a .deb."""
    position = 8
    while position < len(data):
        header = data[position:position + 60]
        size, name = int(header[48:58]), header[:16].decode().strip().rstrip("/")
        position += 60
        if name.startswith("control.tar"):
            with tarfile.open(fileobj=io.BytesIO(data[position:position + size]), mode="r:*") as archive:
                for member in archive:
                    if member.name.lstrip("./") == "control":
                        text = archive.extractfile(member).read().decode()
                        return dict(line.split(": ", 1) for line in text.splitlines() if ": " in line and not line.startswith(" "))
        position += size + size % 2
    raise ValueError("No control file")


def main():
    package, output, log = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    # Our own recipe, or (no directory here) the unmodified one in the pinned termux-packages tree.
    own = (HERE / package / "build.sh").exists()
    recipe = HERE / package / "build.sh" if own else output.parent / "packages" / package / "build.sh"
    version = re.search(r'^TERMUX_PKG_VERSION="?([^"\n]+)"?', recipe.read_text(), re.M).group(1)
    candidates = sorted(output.glob(f"{package}_{version}*_aarch64.deb"))
    if len(candidates) != 1:
        raise SystemExit(f"Expected one {package} {version} .deb in {output}, found {[c.name for c in candidates]}")
    deb = candidates[0]
    data = deb.read_bytes()
    control = control_fields(data)
    elfs = []
    for member, content in stage.deb_members(data):
        if content and (info := build.elf_info(content)):
            elfs.append({"path": member.name.lstrip("./").removeprefix(stage.PREFIX), "align_16k": info["align_16k"],
                         "needed": info["needed"]})
    unaligned = [e["path"] for e in elfs if not e["align_16k"]]
    if unaligned:
        raise SystemExit(f"{package} has ELF files with LOAD segments below 16 KB alignment: {unaligned}")
    log_text = gzip.decompress(log.read_bytes()).decode(errors="replace")
    built_against = dict(re.findall(r"^Downloading dependency (\S+)@(\S+) if necessary", log_text, re.M))
    # The build must use the Python and numpy this lab ships (same ABI).
    pins = {}
    inputs = stage.CACHE / "inputs.json"
    if inputs.exists():
        pins = {p["package"]: p["version"] for p in json.loads(inputs.read_text())["termux_debs"]}
    for name in ("python", "python-numpy", "python-pillow"):
        if name in built_against and name in pins and built_against[name] != pins[name]:
            raise SystemExit(f"{package} was built against {name} {built_against[name]}, the lab pins {pins[name]}")
    script = (HERE / "build.sh").read_text()
    commit = re.search(r"^TERMUX_PACKAGES_COMMIT=(\S+)", script, re.M).group(1)
    image = re.search(r"^IMAGE=(\S+)", script, re.M).group(1)
    stage.LOCAL_DEBS.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(deb, stage.LOCAL_DEBS / deb.name)
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {"schema": 1, "packages": {}}
    manifest["packages"][package] = {
        "version": control["Version"], "filename": deb.name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
        "depends": control.get("Depends", ""), "architecture": control["Architecture"],
        "recipe": f"recipes/{package}/build.sh" if own else f"termux-packages/packages/{package}/build.sh",
        "recipe_sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
        "termux_packages_commit": commit, "builder_image": image,
        "build_log": f"recipes/logs/{log.name}", "build_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        "built_against": dict(sorted(built_against.items())), "elfs": elfs,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"package": package, "deb": deb.name, "sha256": manifest["packages"][package]["sha256"],
                      "elfs": len(elfs),
                      "built_against": {k: built_against.get(k) for k in ("python", "python-numpy")}}))


if __name__ == "__main__":
    main()
