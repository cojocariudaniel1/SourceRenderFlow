import json
import os

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

DEFAULTS = {
    "ffmpeg":           "ffmpeg",
    "momentum_folder":  r"D:\SteamLibrary\steamapps\common\Momentum Mod Playtest\momentum",
    "output_folder":    r"D:\Output",
    "last_browse_folder": "",
    "idle_timeout":     120,
    "video_width":      2560,
    "video_height":     1440,
    "font_size_offset": 2,   # added to all base font sizes (0=default, 2=1440p recommended)
    "gpu_source_fps":   3600,
    "gpu_output_fps":   60,
    "gpu_exposure":     0.5,
    "gpu_encoder":      "dnxhr",
    "gpu_profile_version": 2,
}

def load() -> dict:
    cfg = DEFAULTS.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                saved = json.load(f)
                cfg.update(saved)
                if int(saved.get("gpu_profile_version", 1)) < 2:
                    cfg["gpu_encoder"] = "dnxhr"
                    cfg["gpu_profile_version"] = 2
        except Exception:
            pass
    return cfg

def save(cfg: dict) -> None:
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
