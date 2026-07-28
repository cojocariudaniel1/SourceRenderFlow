# ─────────────────────────────────────────────
#  COLORS
# ─────────────────────────────────────────────
BG      = "#090d12"
BG2     = "#0f151d"
BG3     = "#18212c"
ACCENT  = "#c8f135"
ACCENT2 = "#45d8c5"
FG      = "#edf2f7"
FG2     = "#8b98a8"
RED     = "#ff5c68"
GREEN   = "#4ade80"
BORDER  = "#293544"

# ─────────────────────────────────────────────
#  MOTION BLUR PROFILES
# ─────────────────────────────────────────────
PROFILES = {
    "SVR Quality (3600fps)":  {"source_fps": 3600, "output_fps": 60, "exposure": 0.5},
    "Very Quality (1800fps)": {"source_fps": 1800, "output_fps": 60, "exposure": 0.5},
    "High Quality (960fps)":          {"source_fps": 960,  "output_fps": 60, "exposure": 0.5},
    "Good Quality (480fps)":          {"source_fps": 480,  "output_fps": 60, "exposure": 0.5},
    "Medium Quality (360fps)":         {"source_fps": 360,  "output_fps": 60, "exposure": 0.5},
    "Low Quality (240fps)": {"source_fps": 240, "output_fps": 60, "exposure": 0.5},
    "No Blur (60fps)": {"source_fps": 60, "output_fps": 60, "exposure": 1.0},
    "Custom":                 {"source_fps": 3600, "output_fps": 60, "exposure": 0.5},
    
}

# ─────────────────────────────────────────────
#  FFMPEG QUICK PRESETS
# ─────────────────────────────────────────────
FFMPEG_PRESETS = [
    ("360fps → 60fps blur",
     'ffmpeg -i input.webm -vf "tmix=frames=3:weights=\'1 1 1\',framestep=6" -r 60 -an '
     '-c:v dnxhd -profile:v dnxhr_hq -pix_fmt yuv422p '
     '-color_primaries bt709 -color_trc bt709 -colorspace bt709 -color_range mpeg output.mov'),
    ("Extract audio",    'ffmpeg -i input.mp4 -vn -c:a copy audio.aac'),
    ("Remove audio",     'ffmpeg -i input.mp4 -an -c:v copy output.mp4'),
    ("Convert to mp4",   'ffmpeg -i input.mov -c:v libx264 -crf 18 -preset slow -c:a aac output.mp4'),
    ("Probe file",       'ffmpeg -i input.mp4'),
]

# ─────────────────────────────────────────────
#  FONT SIZES  (scaled by theme)
# ─────────────────────────────────────────────
# These are base values; actual sizes come from config["font_size_offset"]
FONT_MONO   = "Consolas"
FONT_SIZE_SM  = 9
FONT_SIZE_MD  = 10
FONT_SIZE_LG  = 12
FONT_SIZE_XL  = 20

# Progress color — bright orange, clearly distinct from dim ffmpeg output
PROGRESS = "#ff9f2f"
