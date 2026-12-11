"""Install ScholarRadar's systemd units for the current user."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


DEPLOY = Path(__file__).resolve().parent
ROOT = DEPLOY.parent
MANAGED = "# Managed by ScholarRadar deploy/install.py\n"
WEB = "scholarradar-web.service"
DAILY = "scholarradar-daily.service"
TIMER = "scholarradar-daily.timer"
HEALTH = "http://127.0.0.1:8765/api/health"


def unit_text(value):
    text = str(value)
    if any(character in text for character in ("\r", "\n", "\0")):
        raise ValueError("Systemd unit values cannot contain line breaks or NUL bytes")
    return text.replace("%", "%%")


def unit_value(value):
    return json.dumps(unit_text(value), ensure_ascii=False)


def render_units(root, codex_dir):
    path = f"{codex_dir}:/usr/local/bin:/usr/bin:/bin"
    values = {
        "@ROOT@": unit_text(root),
        "@PATH_ENV@": unit_value(f"PATH={path}"),
        "@HF_CACHE_ENV@": unit_value(f"HF_HUB_CACHE={root / 'models' / 'huggingface'}"),
        "@PYTHON@": unit_value(str(root / ".venv" / "bin" / "python").replace("$", "$$")),
    }
    units = {}
    for name in (WEB, DAILY, TIMER):
        unit = (DEPLOY / f"{name}.in").read_text(encoding="utf-8")
        for token, value in values.items():
            unit = unit.replace(token, value)
        units[name] = unit
    return units


def systemctl(*args):
    subprocess.run(["systemctl", "--user", *args], check=True)


def wait_for_web():
    opener = build_opener(ProxyHandler({}))
    for _ in range(30):
        try:
            with opener.open(HEALTH, timeout=1) as response:
                status = json.load(response)
                if isinstance(status, dict) and status.get("status") == "ok":
                    systemctl("is-active", "--quiet", WEB)
                    return
        except (URLError, TimeoutError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Health check failed. See: journalctl --user -u {WEB} -n 50")


def install(*, systemd_timer=False):
    codex = shutil.which("codex")
    if not codex:
        raise RuntimeError("Install Codex CLI and make codex available on PATH before installing")
    if not shutil.which("pdftotext"):
        raise RuntimeError("Install Poppler pdftotext before installing")
    python = ROOT / ".venv" / "bin" / "python"
    if not python.is_file() or not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise RuntimeError("Create .venv and build frontend/dist first. See deploy/README.md")
    subprocess.run(
        [str(python), "-c", "import fastapi, uvicorn, sklearn, torch, transformers; import scholarradar.web"],
        cwd=ROOT,
        check=True,
    )

    units = render_units(ROOT, Path(codex).absolute().parent)
    if not systemd_timer:
        units = {WEB: units[WEB]}
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    destination = config / "systemd" / "user"
    for name in units:
        existing = destination / name
        if existing.is_symlink() or (existing.exists() and not existing.read_text(encoding="utf-8").startswith(MANAGED)):
            raise RuntimeError(f"Existing unmanaged unit: {existing}")

    systemctl("list-units", "--no-pager", "--no-legend", WEB)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as staging:
        for name, unit in units.items():
            (Path(staging) / name).write_text(unit, encoding="utf-8")
        subprocess.run(["systemd-analyze", "--user", "verify", *(str(Path(staging) / name) for name in units)], check=True)
        for name in units:
            (Path(staging) / name).replace(destination / name)

    systemctl("daemon-reload")
    systemctl("enable", WEB)
    systemctl("restart", WEB)
    wait_for_web()
    if systemd_timer:
        systemctl("enable", "--now", TIMER)
        systemctl("list-timers", "--all", "--no-pager", TIMER)
    print("ScholarRadar is available at http://127.0.0.1:8765/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--systemd-timer", action="store_true", help="Also install the legacy systemd timer")
    args = parser.parse_args()
    try:
        install(systemd_timer=args.systemd_timer)
    except (OSError, ValueError, subprocess.CalledProcessError, RuntimeError) as error:
        raise SystemExit(f"Deployment failed: {error}") from error
