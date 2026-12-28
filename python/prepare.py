"""Resolve the version/channel and build the package to upload.

Standard library only. Reads INPUT_* environment variables set by action.yml
and writes the results to $GITHUB_OUTPUT.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path

ZIP_NAME = "mirrorchyan.zip"


def log(msg: object) -> None:
    print(f"{datetime.now()} | {msg}")


def env(name: str) -> str:
    return os.environ.get(f"INPUT_{name}", "")


def flag(name: str) -> bool:
    return env(name).lower() == "true"


def json_list(name: str) -> list:
    raw = env(name)
    if not raw.strip():
        return []
    try:
        value = json.loads(raw)
    except ValueError as e:
        sys.exit(f"::error::{name.lower()} is not valid JSON: {e}")
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
        sys.exit(f"::error::{name.lower()} must be a JSON array of strings")
    return value


def to_fnmatch(pattern: str) -> str:
    """Translate an Info-ZIP pattern, keeping the semantics of `zip -x`.

    A leading `/` or `./` is ignored, [^...] and backslash escapes are allowed,
    and a trailing `**` needs at least one character, so `dir/**` keeps `dir/`.
    """
    pattern = re.sub(r"^(/|\./)+", "", pattern)
    pattern = re.sub(r"(?<!\\)\*{2,}$", "?*", pattern)
    return re.sub(r"\\(.)", r"[\1]", pattern).replace("[^", "[!")


def make_zip(base: Path, names: list, excludes: list, output: Path) -> None:
    """Equivalent of `cd base && zip -r output names... -x excludes...`.

    As with Info-ZIP, `*` also matches `/`, directory entries end with `/`,
    symlinks are followed and missing names only produce a warning.
    """
    log(f"start zip: {names} in {base.as_posix()}, excludes: {excludes}")
    start = time.monotonic()
    patterns = [to_fnmatch(p) for p in excludes]
    entries = {}

    def add(path: Path, arcname: str) -> None:
        if not path.exists():
            print(f"::warning::name not matched: {path.as_posix()}")
            return
        is_dir = path.is_dir()
        if arcname != ".":
            entry = arcname + "/" if is_dir else arcname
            if path.resolve() != output.resolve() and not any(
                fnmatchcase(entry, p) for p in patterns
            ):
                entries[entry] = path
        if is_dir:
            for child in sorted(path.iterdir()):
                add(child, child.name if arcname == "." else f"{arcname}/{child.name}")

    for name in names:
        add(base / name, os.path.normpath(name).replace(os.sep, "/"))

    if not entries:
        sys.exit("::error::nothing to zip, please check the file names and patterns")

    print(f"::group::{len(entries)} entries")
    with zipfile.ZipFile(
        output, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False
    ) as zf:
        for entry, path in entries.items():
            print(f"  adding: {entry}")
            zf.write(path, entry)
    print("::endgroup::")
    size = output.stat().st_size / 1024 / 1024
    log(
        f"zip done: {output.as_posix()}, {len(entries)} entries, "
        f"{size:.2f} MiB, {time.monotonic() - start:.1f}s"
    )


def extra_zip(base: Path, filename: str) -> Path:
    name = os.path.basename(filename)
    if not name:
        sys.exit("::error::filename is required when extra_zip is true")
    if not (base / name).exists():
        matches = sorted(p.name for p in base.glob(name))
        if len(matches) != 1:
            sys.exit(f"::error::{name} matched {len(matches)} files in {base}")
        name = matches[0]
    output = base / f"{name}.zip"
    make_zip(base, [name], [], output)
    return output


def unzip(archive: str, dest: Path) -> None:
    log(f"start unzip: {archive} -> {dest.as_posix()}")
    start = time.monotonic()
    shutil.rmtree(dest, ignore_errors=True)
    if os.name == "nt":
        archives = [archive] if os.path.exists(archive) else sorted(glob.glob(archive))
        if not archives:
            sys.exit(f"::error::file not found: {archive}")
        for item in archives:
            with zipfile.ZipFile(item) as zf:
                zf.extractall(dest)
    else:
        # zipfile drops permissions and symlinks, unzip keeps them
        print("::group::unzip output")
        try:
            subprocess.run(["unzip", "-d", str(dest), archive], check=True)
        finally:
            print("::endgroup::")
    log(f"unzip done: {time.monotonic() - start:.1f}s")


def un7z(archive: str, dest: Path) -> None:
    log(f"start 7z extract: {archive} -> {dest.as_posix()}")
    start = time.monotonic()
    shutil.rmtree(dest, ignore_errors=True)
    subprocess.run(["7z", "x", "-y", f"-o{dest}", archive], check=True)
    log(f"7z extract done: {time.monotonic() - start:.1f}s")


def prepare_release(picks: list, excludes: list) -> Path:
    downloaded = json.loads(env("DOWNLOADED_FILES") or "[]")
    if not downloaded:
        sys.exit("::error::no release asset was downloaded")
    filename = downloaded[0]
    log(f"downloaded files: {downloaded}, using: {filename}")
    downloads = Path("downloads")
    base = downloads / env("WORKING_DIRECTORY")

    if env("PICK_FILES"):
        log("mode: pick files")
        make_zip(base, picks, excludes, base / ZIP_NAME)
        return base / ZIP_NAME
    if flag("P7ZIP"):
        log("mode: repack 7z as zip")
        root = base / "un7z"
        un7z(filename, root)
        names = sorted(p.name for p in root.iterdir() if not p.name.startswith("."))
        make_zip(root, names, excludes, root / ZIP_NAME)
        return root / ZIP_NAME
    if flag("EXTRA_ZIP"):
        log("mode: extra zip")
        return extra_zip(downloads, filename)
    log("mode: upload as is")
    return Path(filename)


def prepare_local(picks: list, excludes: list) -> Path:
    filename = env("FILENAME")
    base = Path(env("WORKING_DIRECTORY"))

    if env("PICK_FILES"):
        log("mode: pick files")
        if filename:
            root = Path("MirrorChyanUnzip")
            unzip(filename, root)
            base = root / base
        make_zip(base, picks, excludes, base / ZIP_NAME)
        return base / ZIP_NAME
    if flag("EXTRA_ZIP"):
        log("mode: extra zip")
        return extra_zip(base, filename)
    if not filename:
        sys.exit("::error::filename or pick_files is required")
    log("mode: upload as is")
    return Path(filename)


def detect_channel(version: str) -> str:
    if "alpha" in version:
        return "alpha"
    if "beta" in version or "rc" in version:
        return "beta"
    return "stable"


def main() -> None:
    picks = json_list("PICK_FILES")
    excludes = json_list("EXCLUDE_FILES")
    filetype = env("FILETYPE")
    log(f"platform: {sys.platform}, python: {sys.version.split()[0]}")
    log(
        f"filetype: {filetype}, filename: {env('FILENAME')}, "
        f"working-directory: {env('WORKING_DIRECTORY')}, "
        f"p7zip: {env('P7ZIP')}, extra_zip: {env('EXTRA_ZIP')}"
    )
    log(f"pick_files: {picks}, exclude_files: {excludes}")

    if filetype == "latest-release":
        version = env("RELEASE_TAG")
        package = prepare_release(picks, excludes)
    elif filetype == "local":
        version = env("VERSION_NAME")
        package = prepare_local(picks, excludes)
    else:
        sys.exit(f"::error::Unknown filetype: {filetype}")

    channel = env("CHANNEL") or detect_channel(version)
    artifact_name = "-".join(
        ["MirrorChyan", env("RID"), version, env("OS"), env("ARCH"), channel]
    )
    outputs = {
        "version_name": version,
        # upload-artifact rejects paths containing `..`
        "filename": Path(os.path.abspath(package)).as_posix(),
        "channel": channel,
        "artifact_name": artifact_name.replace(":", "_").replace(" ", "+"),
    }
    log("outputs:")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8", newline="\n") as f:
        for key, value in outputs.items():
            print(f"{key}={value}")
            f.write(f"{key}={value}\n")


if __name__ == "__main__":
    main()
