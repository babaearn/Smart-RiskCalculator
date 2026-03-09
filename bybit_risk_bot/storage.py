import json
import os
from config import STORAGE_FILE, DEFAULT_SETTINGS

def _load():
    if not os.path.exists(STORAGE_FILE):
        return {"settings": DEFAULT_SETTINGS.copy(), "positions": {}, "counter": 0}
    with open(STORAGE_FILE, "r") as f:
        data = json.load(f)
    data.setdefault("settings", {})
    merged_settings = DEFAULT_SETTINGS.copy()
    merged_settings.update(data["settings"])
    data["settings"] = merged_settings
    data.setdefault("positions", {})
    data.setdefault("counter", 0)
    return data

def _save(data):
    with open(STORAGE_FILE, "w") as f:
        json.dump(data, f, indent=2)

def get_settings():
    return _load()["settings"]

def update_settings(key, value):
    data = _load()
    data["settings"][key] = value
    _save(data)

def get_positions():
    return _load()["positions"]

def get_position(pid):
    return _load()["positions"].get(str(pid))

def save_position(pid, pos):
    data = _load()
    data["positions"][str(pid)] = pos
    _save(data)

def delete_position(pid):
    data = _load()
    data["positions"].pop(str(pid), None)
    _save(data)

def next_id():
    data = _load()
    data["counter"] += 1
    _save(data)
    return data["counter"]
