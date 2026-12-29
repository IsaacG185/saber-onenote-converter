"""Find the folder where the Saber app keeps its notes on this computer."""

import json
import os
import plistlib
import sys
from pathlib import Path

APP_ID = "com.adilhanney.saber"


def find_saber_folder(documents=None, home=None, environment=None, platform=sys.platform):
    """Return Saber's notes folder, or None.

    documents is the system's own idea of the Documents folder, which on Windows
    may have been moved into OneDrive.
    """
    home = Path(home or Path.home())
    environment = os.environ if environment is None else environment

    # A folder chosen in Saber's settings beats every default.
    for settings in _settings_files(home, environment, platform):
        chosen = _custom_folder(settings)
        if chosen and chosen.is_dir():
            return chosen

    folders = [Path(documents)] if documents else []
    if platform == "win32":
        folders += [Path(environment[name]) / "Documents"
                    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
                    if environment.get(name)]
    elif platform == "darwin":
        folders.append(home / f"Library/Containers/{APP_ID}/Data/Documents")
    else:
        folders.append(home / f".var/app/{APP_ID}/Documents")
        folders.append(home / f".var/app/{APP_ID}/data/Documents")
    folders.append(home / "Documents")

    found = [f / "Saber" for f in folders if (f / "Saber").is_dir()]
    # An empty folder may be left over from before Documents was moved.
    return next((f for f in found if _has_notes(f)), found[0] if found else None)


def _has_notes(folder):
    try:
        return any(p.suffix.lower() in (".sbn2", ".sbn") for p in folder.rglob("*"))
    except OSError:
        return False


def _settings_files(home, environment, platform):
    if platform == "win32":
        roaming = environment.get("APPDATA") or home / "AppData/Roaming"
        return [Path(roaming) / "com.adilhanney/Saber/shared_preferences.json"]
    if platform == "darwin":
        name = f"Library/Preferences/{APP_ID}.plist"
        return [home / f"Library/Containers/{APP_ID}/Data" / name, home / name]
    data = environment.get("XDG_DATA_HOME") or home / ".local/share"
    name = f"{APP_ID}/shared_preferences.json"
    return [Path(data) / name, home / f".var/app/{APP_ID}/data" / name]


def _custom_folder(settings):
    try:
        raw = settings.read_bytes()
        values = plistlib.loads(raw) if settings.suffix == ".plist" else json.loads(raw)
        chosen = values.get("flutter.customDataDir") or values.get("customDataDir")
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
        return None
    return Path(chosen) if isinstance(chosen, str) and chosen else None
