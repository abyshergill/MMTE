TERMINAL_BG = "#02080d"
TERMINAL_FG = "#d8f3dc"
TERMINAL_ACCENT = "#42c7b8"
PALETTE = {
    "black": "#1c1c1c", "red": "#e05561", "green": "#8cc265",
    "brown": "#d2b967", "blue": "#4aa5f0", "magenta": "#c162de",
    "cyan": "#42c7b8", "white": "#d8f3dc",
}


def terminal_colors(settings):
    """Default ink and paper follow the UI; explicit user colors take priority."""
    light = settings.get("light_mode", False)
    return (settings.get("foreground", "#182230" if light else TERMINAL_FG),
            settings.get("background", "#ffffff" if light else TERMINAL_BG))
