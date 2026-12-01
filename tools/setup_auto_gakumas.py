"""Install the pinned policy experiment outside EX; default mode is offline."""

from __future__ import annotations

import os
import sys
import json
import venv
import hashlib
import argparse
import tempfile
import subprocess
import urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

REPOSITORY = "tactfullotto/auto-gakumas"
COMMIT = "370758b72b42d962d90edbbbd83320bf68aba4d0"
MANIFEST_PATH = Path(__file__).with_name("auto_gakumas_source_manifest.json")
DEPENDENCIES = (
    "numpy==2.2.6", "pydantic==2.14.3", "openai==2.54.0",
    "Pillow==11.3.0", "opencv-python==4.11.0.86", "MaaFw==5.13.0", "loguru==0.7.3", "pytest==9.2.0",
)


def manifest() -> dict:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if data["commit"] != COMMIT or data["repository"] != REPOSITORY:
        raise ValueError("Installer manifest does not match the pinned source")
    for name, entry in data["files"].items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or ":" in name or "\\" in name:
            raise ValueError(f"Invalid manifest path: {name}")
        if len(entry["sha256"]) != 64 or int(entry["bytes"]) < 0:
            raise ValueError(f"Invalid manifest digest: {name}")
    return data


def validate_target(path: Path) -> Path:
    target = path.resolve()
    checkout = Path(__file__).resolve().parents[1]
    if target.is_relative_to(checkout) or target == target.parent:
        raise ValueError("Use a dedicated installation directory outside the EX checkout")
    for parent in (target, *target.parents):
        if parent.name.casefold() in ("maagakumasuex-pre", "maagakumasuex-latest") or (parent / "MaaGakumasu.exe").is_file():
            raise ValueError("The experiment cannot be installed into an EX runtime channel")
    return target


def check_bytes(data: bytes, entry: dict, name: str) -> None:
    if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"Pinned source checksum mismatch: {name}")


def verify_source(source: Path, pinned: dict) -> dict:
    # Trust the versioned manifest shipped with this installer, never hashes
    # recomputed from the downloaded source-provenance.json.
    for name, entry in pinned["files"].items():
        path = (source / name).resolve()
        if not path.is_relative_to(source):
            raise ValueError(f"Source path escapes installation directory: {name}")
        check_bytes(path.read_bytes(), entry, name)
    return {"verified_files": len(pinned["files"]), "commit": COMMIT, "source_dir": str(source)}


def install_source(source: Path, pinned: dict) -> None:
    source.mkdir(parents=True, exist_ok=True)

    def fetch(entry_pair):
        name, entry = entry_pair
        dest = (source / name).resolve()
        if not dest.is_relative_to(source):
            raise ValueError(f"Source path escapes installation directory: {name}")
        if dest.exists():
            check_bytes(dest.read_bytes(), entry, name)
            return
        url = f"https://raw.githubusercontent.com/{REPOSITORY}/{COMMIT}/{name}"
        with urllib.request.urlopen(url, timeout=60) as response:
            content = response.read(entry["bytes"] + 1)
        check_bytes(content, entry, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(content)
        try:
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fetch, pinned["files"].items()))
    verify_source(source, pinned)
    (source / "source-provenance.json").write_text(json.dumps(pinned, indent=2) + "\n", encoding="utf-8")


def install_environment(target: Path) -> Path:
    marker = target / "auto-gakumas-environment.json"
    if target.exists() and any(target.iterdir()) and not marker.is_file():
        raise ValueError("Venv target is not an environment created by this installer; choose an empty directory")
    if marker.exists():
        state = json.loads(marker.read_text(encoding="utf-8"))
        if state.get("commit") != COMMIT:
            raise ValueError("Venv belongs to a different experiment revision")
    target.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"commit": COMMIT, "dependencies": DEPENDENCIES}, indent=2), encoding="utf-8")
    if not (target / "pyvenv.cfg").is_file():
        venv.EnvBuilder(with_pip=True).create(target)
    python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", *DEPENDENCIES], check=True)
    subprocess.run([str(python), "-m", "pip", "check"], check=True)
    return python


def configure_ex(root: Path, source: Path, python: Path) -> Path:
    """Connect this EX checkout/package to the verified external installation."""
    root = root.resolve()
    worker = root / 'tools/auto_gakumas_worker.py'
    if not worker.is_file() or not python.is_file():
        raise ValueError('EX worker and installed Python must exist')
    config_dir = root / 'config'
    config_dir.mkdir(exist_ok=True)
    path = config_dir / 'policy_experiment.json'
    config = json.loads(path.read_text('utf-8')) if path.exists() else {}
    if not isinstance(config, dict):
        raise ValueError('Existing strategy config must be an object')
    loadout = config_dir / 'policy_live_loadout.json'
    if not loadout.exists():
        loadout.write_text('{}\n', encoding='utf-8')
    # Selecting EX still disables the worker. A new installation is activated
    # only by the user's explicit task strategy selection.
    config.setdefault('mode', 'off')
    config.update(python=str(python.resolve()), source_dir=str(source.resolve()), worker=str(worker),
                  loadout_path=str(loadout), automatic_state=True)
    for key, value in (('ppo_episodes', 2000), ('ismcts_simulations', 64), ('timeout_seconds', 180)):
        config.setdefault(key, value)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=config_dir, delete=False) as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)
        temporary = Path(stream.name)
    os.replace(temporary, path)
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="Download verified source and create an isolated Python environment")
    mode.add_argument("--verify", action="store_true", help="Verify existing source against fixed hashes; never use the network")
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--venv-dir", type=Path)
    parser.add_argument("--configure-ex", type=Path, help="After installation, write automatic-state config for this EX directory")
    args = parser.parse_args(argv)
    if args.configure_ex is not None and not args.install:
        parser.error('--configure-ex requires --install')
    pinned = manifest()
    if not args.install and not args.verify:
        print(json.dumps({"mode": "offline_plan", "repository": REPOSITORY, "commit": COMMIT,
                          "files": len(pinned["files"]), "dependencies": DEPENDENCIES,
                          "install_requires": ["--install", "--source-dir", "--venv-dir"]}, indent=2))
        return 0
    if args.source_dir is None:
        parser.error("--source-dir is required")
    source = validate_target(args.source_dir)
    if args.verify:
        print(json.dumps(verify_source(source, pinned), indent=2))
        return 0
    if args.venv_dir is None:
        parser.error("--install requires --venv-dir")
    target = validate_target(args.venv_dir)
    if target.is_relative_to(source) or source.is_relative_to(target):
        parser.error("Source and virtual environment must be separate directories")
    if sys.version_info < (3, 12):
        parser.error("Use Python 3.12 or newer to create the experiment environment")
    install_source(source, pinned)
    python = install_environment(target)
    if args.configure_ex is not None:
        configure_ex(args.configure_ex, source, python)
    print(json.dumps({**verify_source(source, pinned), "python": str(python)}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Setup failed: {error}", file=sys.stderr)
        raise SystemExit(1)
