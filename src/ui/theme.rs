//! Light and dark palettes for the whole app, plus the terminal's appearance (colours, font,
//! cursor). Colours are functions because the user can switch themes while the app runs.

use eframe::egui::{self, Color32, FontFamily, FontId, Stroke, TextStyle};
use parking_lot::Mutex;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

static LIGHT: AtomicBool = AtomicBool::new(false);
static CURSOR_LINE: AtomicBool = AtomicBool::new(false);
static TERM_POINTS: AtomicU32 = AtomicU32::new(14);
static CUSTOM_FAMILY: AtomicBool = AtomicBool::new(false);
/// Explicit terminal foreground / background chosen by the user (they win over the theme).
static TERM_OVERRIDE: Mutex<(Option<Color32>, Option<Color32>)> = Mutex::new((None, None));

/// Name of the egui font family that holds the user's terminal typeface.
pub const TERMINAL_FAMILY: &str = "terminal";

const fn rgb(r: u8, g: u8, b: u8) -> Color32 {
    Color32::from_rgb(r, g, b)
}

macro_rules! token {
    ($name:ident, $dark:expr, $light:expr) => {
        pub fn $name() -> Color32 {
            if LIGHT.load(Ordering::Relaxed) { $light } else { $dark }
        }
    };
}

// UI tokens (dark values from the original stylesheet, light values from LIGHT_TOKENS)
token!(bg0, rgb(0x0b, 0x0e, 0x14), rgb(0xf6, 0xf7, 0xfa));
token!(bg1, rgb(0x11, 0x15, 0x1d), rgb(0xff, 0xff, 0xff));
token!(bg2, rgb(0x17, 0x1c, 0x26), rgb(0xf3, 0xf5, 0xf8));
token!(bg3, rgb(0x21, 0x28, 0x38), rgb(0xe6, 0xeb, 0xf2));
token!(line, rgb(0x22, 0x2a, 0x38), rgb(0xcc, 0xd4, 0xdf));
token!(line2, rgb(0x32, 0x3c, 0x52), rgb(0xa7, 0xb3, 0xc2));
token!(text, rgb(0xe6, 0xed, 0xf3), rgb(0x18, 0x22, 0x30));
token!(dim, rgb(0x9a, 0xa8, 0xb6), rgb(0x39, 0x49, 0x5b));
token!(mute, rgb(0x6b, 0x7a, 0x89), rgb(0x55, 0x67, 0x78));
token!(accent, rgb(0x7c, 0x8c, 0xff), rgb(0x39, 0x4d, 0xa8));
token!(accent_hi, rgb(0xa0, 0xac, 0xff), rgb(0x50, 0x64, 0xbd));
token!(info, rgb(0x5a, 0xa9, 0xff), rgb(0x5a, 0xa9, 0xff));
token!(ok, rgb(0x4c, 0xc3, 0x8a), rgb(0x4c, 0xc3, 0x8a));
token!(warn, rgb(0xe0, 0xa9, 0x3b), rgb(0xe0, 0xa9, 0x3b));
token!(err, rgb(0xef, 0x6a, 0x73), rgb(0xa2, 0x1e, 0x34));
token!(err_bg, rgb(0x33, 0x19, 0x1d), rgb(0xfb, 0xe4, 0xe7));
token!(select, rgb(0x2a, 0x35, 0x66), rgb(0xc9, 0xd8, 0xff));
token!(term_accent, rgb(0x42, 0xc7, 0xb8), rgb(0x1e, 0x8a, 0x80));

/// Default terminal ink and paper follow the theme; explicit user colours take priority.
pub fn term_fg() -> Color32 {
    TERM_OVERRIDE.lock().0.unwrap_or(if is_light() { rgb(0x18, 0x22, 0x30) } else { rgb(0xd8, 0xf3, 0xdc) })
}

pub fn term_bg() -> Color32 {
    TERM_OVERRIDE.lock().1.unwrap_or(if is_light() { rgb(0xff, 0xff, 0xff) } else { rgb(0x02, 0x08, 0x0d) })
}

pub fn is_light() -> bool {
    LIGHT.load(Ordering::Relaxed)
}

/// A pale terminal background: bright palette colours are darkened so they stay readable.
pub fn pale_paper() -> bool {
    lightness(term_bg()) > 160
}

/// HSL lightness (0-255), the measure Qt's `QColor.lightness()` uses.
pub fn lightness(c: Color32) -> u8 {
    let (r, g, b) = (c.r(), c.g(), c.b());
    ((r.max(g).max(b) as u16 + r.min(g).min(b) as u16) / 2) as u8
}

/// Like Qt's `QColor.darker(190)`: the brightness divided by 1.9.
pub fn darker(c: Color32) -> Color32 {
    let f = |v: u8| ((v as f32) / 1.9).round() as u8;
    Color32::from_rgb(f(c.r()), f(c.g()), f(c.b()))
}

pub fn parse_hex(s: &str) -> Option<Color32> {
    let h = s.trim().trim_start_matches('#');
    if h.len() != 6 {
        return None;
    }
    let v = u32::from_str_radix(h, 16).ok()?;
    Some(rgb((v >> 16) as u8, (v >> 8) as u8, v as u8))
}

pub fn to_hex(c: Color32) -> String {
    format!("#{:02x}{:02x}{:02x}", c.r(), c.g(), c.b())
}

pub fn cursor_is_line() -> bool {
    CURSOR_LINE.load(Ordering::Relaxed)
}

/// The terminal font: the user's typeface when one is loaded, else the built-in monospace font.
pub fn terminal_font() -> FontId {
    let size = TERM_POINTS.load(Ordering::Relaxed) as f32;
    if CUSTOM_FAMILY.load(Ordering::Relaxed) {
        FontId::new(size, FontFamily::Name(TERMINAL_FAMILY.into()))
    } else {
        FontId::monospace(size)
    }
}

/// Apply the terminal settings (called at start-up and whenever one changes).
pub fn set_terminal_style(points: u32, custom_family: bool, cursor_line: bool, fg: Option<Color32>, bg: Option<Color32>) {
    TERM_POINTS.store(points.clamp(6, 48), Ordering::Relaxed);
    CUSTOM_FAMILY.store(custom_family, Ordering::Relaxed);
    CURSOR_LINE.store(cursor_line, Ordering::Relaxed);
    *TERM_OVERRIDE.lock() = (fg, bg);
}

pub fn apply(ctx: &egui::Context, light: bool) {
    LIGHT.store(light, Ordering::Relaxed);
    let mut v = if light { egui::Visuals::light() } else { egui::Visuals::dark() };
    v.panel_fill = bg1();
    v.window_fill = bg1();
    v.extreme_bg_color = bg0();
    v.faint_bg_color = bg2();
    v.code_bg_color = bg2();
    v.override_text_color = Some(text());
    v.hyperlink_color = if light { rgb(0x2b, 0x5c, 0xc4) } else { info() };
    v.selection.bg_fill = select();
    v.selection.stroke = Stroke::new(1.0, accent());
    v.window_stroke = Stroke::new(1.0, line2());
    v.window_corner_radius = egui::CornerRadius::same(10);
    v.menu_corner_radius = egui::CornerRadius::same(8);
    let r = egui::CornerRadius::same(7);
    for (w, fill) in [
        (&mut v.widgets.noninteractive, bg1()),
        (&mut v.widgets.inactive, bg2()),
        (&mut v.widgets.hovered, bg3()),
        (&mut v.widgets.active, select()),
        (&mut v.widgets.open, bg3()),
    ] {
        w.bg_fill = fill;
        w.weak_bg_fill = fill;
        w.corner_radius = r;
    }
    v.widgets.noninteractive.bg_stroke = Stroke::new(1.0, line());
    v.widgets.inactive.bg_stroke = Stroke::new(1.0, line2());
    v.widgets.hovered.bg_stroke = Stroke::new(1.0, accent());
    v.widgets.active.bg_stroke = Stroke::new(1.0, accent_hi());
    ctx.set_visuals(v);

    let mut style = (*ctx.global_style()).clone();
    style.spacing.item_spacing = egui::vec2(8.0, 6.0);
    style.spacing.button_padding = egui::vec2(12.0, 5.0);
    style.spacing.interact_size.y = 26.0;
    style.text_styles.insert(TextStyle::Body, FontId::new(14.0, FontFamily::Proportional));
    style.text_styles.insert(TextStyle::Button, FontId::new(14.0, FontFamily::Proportional));
    style.text_styles.insert(TextStyle::Heading, FontId::new(19.0, FontFamily::Proportional));
    style.text_styles.insert(TextStyle::Monospace, FontId::new(13.0, FontFamily::Monospace));
    ctx.set_global_style(style);
}

/// Accent (primary) button.
pub fn accent_button(label: &str) -> egui::Button<'static> {
    let (fill, ink) = if is_light() { (rgb(0xcc, 0xd7, 0xff), rgb(0x15, 0x24, 0x46)) } else { (accent(), rgb(0x0a, 0x0d, 0x1f)) };
    egui::Button::new(egui::RichText::new(label.to_string()).color(ink).strong()).fill(fill)
}

pub fn danger_button(label: &str) -> egui::Button<'static> {
    let (ink, edge) = if is_light() { (rgb(0x8a, 0x1a, 0x2c), rgb(0xe3, 0xa1, 0xab)) } else { (rgb(0xff, 0xb4, 0xba), rgb(0x6b, 0x2f, 0x39)) };
    egui::Button::new(egui::RichText::new(label.to_string()).color(ink)).fill(err_bg()).stroke(Stroke::new(1.0, edge))
}

pub fn hint(ui: &mut egui::Ui, label: &str) {
    ui.label(egui::RichText::new(label).color(mute()).size(12.5));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terminal_colors_follow_theme_and_overrides_win() {
        set_terminal_style(14, false, false, None, None);
        LIGHT.store(false, Ordering::Relaxed);
        assert_eq!((to_hex(term_fg()), to_hex(term_bg())), ("#d8f3dc".to_string(), "#02080d".to_string()));
        assert!(!pale_paper());
        LIGHT.store(true, Ordering::Relaxed);
        assert_eq!((to_hex(term_fg()), to_hex(term_bg())), ("#182230".to_string(), "#ffffff".to_string()));
        assert!(pale_paper());
        // explicit colours survive a theme switch
        set_terminal_style(14, false, false, parse_hex("#112233"), parse_hex("#eeeeee"));
        for light in [true, false] {
            LIGHT.store(light, Ordering::Relaxed);
            assert_eq!((to_hex(term_fg()), to_hex(term_bg())), ("#112233".to_string(), "#eeeeee".to_string()));
        }
        set_terminal_style(14, false, false, None, None);
        LIGHT.store(false, Ordering::Relaxed);
    }

    #[test]
    fn color_helpers() {
        assert_eq!(parse_hex("#0a0B0c"), Some(rgb(10, 11, 12)));
        assert_eq!(parse_hex("nope"), None);
        assert_eq!(to_hex(rgb(255, 0, 16)), "#ff0010");
        assert_eq!(darker(rgb(190, 95, 19)), rgb(100, 50, 10));
        assert_eq!(lightness(rgb(255, 255, 255)), 255);
    }
}
