//! Draws a terminal session (vt100 screen) with egui and handles mouse selection / scrolling.

use super::theme;
use crate::highlight::{self, Tag};
use crate::session::Session;
use eframe::egui::{self, Align2, Color32, FontId, Pos2, Rect, Sense, Stroke, Vec2};
use std::sync::Arc;

#[derive(Default)]
pub struct TermUi {
    /// Selection as (row, col) start/end in screen coordinates (inclusive), un-normalised.
    pub sel: Option<((u16, u16), (u16, u16))>,
    pub cell: Vec2,
    pub origin: Pos2,
    pub dragging: bool,
    /// Fractional wheel movement not yet turned into whole lines.
    pub wheel: crate::scrolling::WheelLines,
    /// Dragging the history bar: pointer distance from the handle's top.
    pub bar_grab: Option<f32>,
}

/// Width of the history scroll bar beside the terminal.
pub const HISTORY_BAR: f32 = 14.0;

pub struct TermResponse {
    pub response: egui::Response,
    #[allow(dead_code)]
    pub rect: Rect,
}

const ANSI: [[u8; 3]; 16] = [
    [0x1c, 0x1c, 0x1c],
    [0xe0, 0x55, 0x61],
    [0x8c, 0xc2, 0x65],
    [0xd2, 0xb9, 0x67],
    [0x4a, 0xa5, 0xf0],
    [0xc1, 0x62, 0xde],
    [0x42, 0xc7, 0xb8],
    [0xd8, 0xf3, 0xdc],
    [0x5c, 0x63, 0x70],
    [0xff, 0x6e, 0x7a],
    [0xa8, 0xe0, 0x7f],
    [0xf0, 0xd4, 0x7d],
    [0x6c, 0xb8, 0xff],
    [0xdd, 0x84, 0xf2],
    [0x6a, 0xe0, 0xd2],
    [0xff, 0xff, 0xff],
];

pub fn idx_color(i: u8) -> Color32 {
    let rgb = match i {
        0..=15 => ANSI[i as usize],
        16..=231 => {
            let n = i - 16;
            let lv = |v: u8| if v == 0 { 0 } else { 55 + v * 40 };
            [lv(n / 36), lv((n / 6) % 6), lv(n % 6)]
        }
        _ => {
            let g = 8 + (i - 232) * 10;
            [g, g, g]
        }
    };
    Color32::from_rgb(rgb[0], rgb[1], rgb[2])
}

fn resolve(c: vt100::Color, default: Color32, bold: bool) -> Color32 {
    match c {
        vt100::Color::Default => default,
        vt100::Color::Idx(i) => {
            let c = idx_color(if bold && i < 8 { i + 8 } else { i });
            // the 16 basic colours are tuned for dark paper: darken them on a pale background
            if i < 16 && theme::pale_paper() { theme::darker(c) } else { c }
        }
        vt100::Color::Rgb(r, g, b) => Color32::from_rgb(r, g, b),
    }
}

pub fn font() -> FontId {
    theme::terminal_font()
}

pub fn cell_size(ui: &egui::Ui) -> Vec2 {
    let galley = ui.painter().layout_no_wrap("M".to_string(), font(), Color32::WHITE);
    Vec2::new(galley.size().x.max(1.0), galley.size().y.max(1.0).ceil())
}

/// Normalised selection (start <= end in reading order).
pub fn norm(sel: ((u16, u16), (u16, u16))) -> ((u16, u16), (u16, u16)) {
    let (a, b) = sel;
    if (a.0, a.1) <= (b.0, b.1) {
        (a, b)
    } else {
        (b, a)
    }
}

pub fn selected_text(session: &Session, sel: ((u16, u16), (u16, u16))) -> String {
    let ((r1, c1), (r2, c2)) = norm(sel);
    let mut t = session.term.lock();
    let scroll = t.scroll;
    let cols = t.cols;
    t.parser.screen_mut().set_scrollback(scroll);
    let mut out = String::new();
    for r in r1..=r2 {
        let (start, end) = (if r == r1 { c1 } else { 0 }, if r == r2 { c2 } else { cols.saturating_sub(1) });
        let mut line = String::new();
        for c in start..=end.min(cols.saturating_sub(1)) {
            match t.parser.screen().cell(r, c) {
                Some(cell) if cell.is_wide_continuation() => {}
                Some(cell) if cell.has_contents() => line.push_str(cell.contents()),
                _ => line.push(' '),
            }
        }
        out.push_str(line.trim_end());
        if r != r2 {
            out.push('\n');
        }
    }
    t.parser.screen_mut().set_scrollback(0);
    out
}

pub fn show(ui: &mut egui::Ui, session: &Arc<Session>, tui: &mut TermUi, id: egui::Id) -> TermResponse {
    let avail = ui.available_size();
    let (full, _) = ui.allocate_exact_size(avail, Sense::hover());
    // the history bar is a separate strip on the right; the terminal never draws under it
    let rect = Rect::from_min_max(full.min, Pos2::new(full.right() - HISTORY_BAR, full.bottom()));
    let bar_rect = Rect::from_min_max(Pos2::new(rect.right(), full.top()), full.max);
    let response = ui.interact(rect, id, Sense::click_and_drag());
    let painter = ui.painter_at(rect);
    painter.rect_filled(rect, 0.0, theme::term_bg());

    let cell = cell_size(ui);
    tui.cell = cell;
    let pad = 8.0;
    let inner = rect.shrink(pad);
    let cols = (inner.width() / cell.x).floor().max(1.0) as u16;
    let rows = (inner.height() / cell.y).floor().max(1.0) as u16;
    session.resize(cols, rows);
    tui.origin = inner.min;

    // mouse wheel / touchpad scrolls history; partial movement is kept, not rounded away
    if response.hovered() || ui.rect_contains_pointer(bar_rect) {
        let lines: i64 = ui.input(|i| {
            i.raw
                .events
                .iter()
                .map(|e| match e {
                    egui::Event::MouseWheel { unit, delta, modifiers, .. } if !modifiers.ctrl && !modifiers.command => match unit {
                        egui::MouseWheelUnit::Point => tui.wheel.take(delta.y.round() as i64, 0, cell.y.round() as i64),
                        egui::MouseWheelUnit::Line => tui.wheel.take(0, (delta.y * 40.0).round() as i64, 1),
                        egui::MouseWheelUnit::Page => tui.wheel.take(0, (delta.y * rows as f32 * 40.0).round() as i64, 1),
                    },
                    _ => 0,
                })
                .sum()
        });
        if lines != 0 {
            scroll_by(session, lines);
        }
    }
    history_bar(ui, session, tui, bar_rect, id.with("history"), rows as usize);

    // mouse selection
    let to_cell = |p: Pos2| -> (u16, u16) {
        let c = (((p.x - tui.origin.x) / cell.x).floor().max(0.0) as u16).min(cols - 1);
        let r = (((p.y - tui.origin.y) / cell.y).floor().max(0.0) as u16).min(rows - 1);
        (r, c)
    };
    if response.drag_started_by(egui::PointerButton::Primary) {
        if let Some(p) = response.interact_pointer_pos() {
            let c = to_cell(p);
            tui.sel = Some((c, c));
            tui.dragging = true;
        }
    } else if response.dragged_by(egui::PointerButton::Primary) {
        if let (Some(p), Some((a, _))) = (response.interact_pointer_pos(), tui.sel) {
            tui.sel = Some((a, to_cell(p)));
        }
    }
    if response.drag_stopped() {
        tui.dragging = false;
        if let Some((a, b)) = tui.sel {
            if a == b {
                tui.sel = None;
            }
        }
    }
    if response.clicked() && !tui.dragging {
        tui.sel = None;
    }
    if response.double_clicked() {
        if let Some(p) = response.interact_pointer_pos() {
            let (r, c) = to_cell(p);
            tui.sel = word_at(session, r, c);
        }
    }

    // paint
    let (alt, highlight_on, scroll) = {
        let t = session.term.lock();
        (t.alt_screen(), t.highlight, t.scroll)
    };
    let mut t = session.term.lock();
    t.parser.screen_mut().set_scrollback(scroll);
    let t_cols = t.cols.min(cols);
    let t_rows = t.rows.min(rows);
    for r in 0..t_rows {
        let y = tui.origin.y + r as f32 * cell.y;
        // row text for highlighting
        let mut row_chars: Vec<char> = Vec::with_capacity(t_cols as usize);
        let mut spans: Vec<(usize, usize, Tag)> = Vec::new();
        if highlight_on && !alt {
            for c in 0..t_cols {
                let ch = t.parser.screen().cell(r, c).and_then(|x| x.contents().chars().next()).unwrap_or(' ');
                row_chars.push(ch);
            }
            let line: String = row_chars.iter().collect();
            spans = highlight::highlight_spans(&line);
        }
        let mut run = String::new();
        let mut run_start = 0u16;
        let mut run_style: Option<(Color32, bool)> = None; // (fg, underline)
        let flush = |run: &mut String, start: u16, style: Option<(Color32, bool)>, painter: &egui::Painter| {
            if let Some((fg, ul)) = style {
                if !run.trim().is_empty() || ul {
                    let x = tui.origin.x + start as f32 * cell.x;
                    if run.is_ascii() {
                        painter.text(Pos2::new(x, y), Align2::LEFT_TOP, run.as_str(), font(), fg);
                    } else {
                        for (k, ch) in run.chars().enumerate() {
                            if ch != ' ' {
                                painter.text(Pos2::new(x + k as f32 * cell.x, y), Align2::LEFT_TOP, ch.to_string(), font(), fg);
                            }
                        }
                    }
                    if ul {
                        let w = run.chars().count() as f32 * cell.x;
                        painter.line_segment([Pos2::new(x, y + cell.y - 2.0), Pos2::new(x + w, y + cell.y - 2.0)], Stroke::new(1.0, fg));
                    }
                }
            }
            run.clear();
        };
        let mut c = 0u16;
        while c < t_cols {
            let Some(cellp) = t.parser.screen().cell(r, c) else {
                c += 1;
                continue;
            };
            if cellp.is_wide_continuation() {
                c += 1;
                continue;
            }
            let bold = cellp.bold();
            let mut fg = resolve(cellp.fgcolor(), theme::term_fg(), bold);
            let mut bg = resolve(cellp.bgcolor(), theme::term_bg(), false);
            if cellp.inverse() {
                std::mem::swap(&mut fg, &mut bg);
                if cellp.bgcolor() == vt100::Color::Default && cellp.fgcolor() == vt100::Color::Default {
                    bg = theme::term_fg();
                    fg = theme::term_bg();
                }
            }
            if cellp.dim() {
                fg = fg.gamma_multiply(0.65);
            }
            let mut underline = cellp.underline();
            if cellp.fgcolor() == vt100::Color::Default && !cellp.inverse() && !spans.is_empty() {
                if let Some(sp) = spans.iter().find(|s| (c as usize) >= s.0 && (c as usize) < s.1) {
                    let (rgb, _b, ul) = highlight::format(sp.2);
                    fg = Color32::from_rgb(rgb[0], rgb[1], rgb[2]);
                    if theme::pale_paper() {
                        fg = theme::darker(fg);
                    }
                    underline |= ul;
                }
            }
            let w = if cellp.is_wide() { 2.0 } else { 1.0 };
            if bg != theme::term_bg() {
                let x = tui.origin.x + c as f32 * cell.x;
                painter.rect_filled(Rect::from_min_size(Pos2::new(x, y), Vec2::new(cell.x * w, cell.y)), 0.0, bg);
            }
            let text = if cellp.has_contents() { cellp.contents() } else { " " };
            let style = Some((fg, underline));
            if style != run_style {
                flush(&mut run, run_start, run_style, &painter);
                run_style = style;
                run_start = c;
            }
            run.push_str(text);
            if w > 1.0 {
                // wide glyphs break the monospace grid: draw them on their own
                let st = run_style;
                let start = run_start;
                flush(&mut run, start, st, &painter);
                run_start = c + 2;
            }
            c += w as u16;
        }
        flush(&mut run, run_start, run_style, &painter);
    }

    // selection overlay
    if let Some(sel) = tui.sel {
        let ((r1, c1), (r2, c2)) = norm(sel);
        for r in r1..=r2.min(t_rows.saturating_sub(1)) {
            let (a, b) = (if r == r1 { c1 } else { 0 }, if r == r2 { c2 } else { t_cols.saturating_sub(1) });
            let x = tui.origin.x + a as f32 * cell.x;
            let w = (b.saturating_sub(a) + 1) as f32 * cell.x;
            painter.rect_filled(Rect::from_min_size(Pos2::new(x, tui.origin.y + r as f32 * cell.y), Vec2::new(w, cell.y)), 0.0, Color32::from_rgba_unmultiplied(0x7c, 0x8c, 0xff, 80));
        }
    }

    // cursor
    if scroll == 0 && !t.parser.screen().hide_cursor() {
        let (cr, cc) = t.parser.screen().cursor_position();
        if cr < t_rows && cc < t_cols {
            let pos = Pos2::new(tui.origin.x + cc as f32 * cell.x, tui.origin.y + cr as f32 * cell.y);
            let wide = t.parser.screen().cell(cr, cc).map(|c| c.is_wide()).unwrap_or(false);
            let r = Rect::from_min_size(pos, Vec2::new(cell.x * if wide { 2.0 } else { 1.0 }, cell.y));
            let pale = theme::pale_paper();
            if response.has_focus() {
                // white cursor that blinks every 500 ms; Block or Line (View > Appearance)
                let time = ui.input(|i| i.time);
                ui.ctx().request_repaint_after(std::time::Duration::from_millis(500 - ((time * 1000.0) as u64 % 500)));
                if cursor_visible(time) {
                    if theme::cursor_is_line() {
                        let bar = Rect::from_min_size(pos, Vec2::new(3.0, cell.y));
                        painter.rect_filled(bar, 0.0, Color32::WHITE);
                        if pale {
                            painter.rect_stroke(bar, 0.0, Stroke::new(1.0, Color32::from_rgb(0x40, 0x48, 0x54)), egui::StrokeKind::Inside);
                        }
                    } else {
                        painter.rect_filled(r, 0.0, Color32::WHITE);
                        if pale {
                            painter.rect_stroke(r, 0.0, Stroke::new(1.0, Color32::from_rgb(0x40, 0x48, 0x54)), egui::StrokeKind::Inside);
                        }
                        if let Some(ch) = t.parser.screen().cell(cr, cc) {
                            if ch.has_contents() && ch.contents() != " " {
                                painter.text(pos, Align2::LEFT_TOP, ch.contents(), font(), Color32::from_rgb(0x11, 0x11, 0x11));
                            }
                        }
                    }
                }
            } else {
                painter.rect_stroke(r, 1.0, Stroke::new(1.0, theme::term_fg().gamma_multiply(0.7)), egui::StrokeKind::Inside);
            }
        }
    }
    t.parser.screen_mut().set_scrollback(0);
    drop(t);

    if scroll > 0 {
        let tag = format!("\u{2191} scrolled back {scroll} lines - press any key to return");
        let g = painter.layout_no_wrap(tag, FontId::proportional(12.0), theme::warn());
        let r = Rect::from_min_size(Pos2::new(rect.right() - g.size().x - 20.0, rect.top() + 6.0), g.size() + Vec2::new(12.0, 6.0));
        painter.rect_filled(r, 6.0, theme::bg2());
        painter.galley(r.min + Vec2::new(6.0, 3.0), g, theme::warn());
    }
    TermResponse { response, rect }
}

/// Move the view `lines` into history (positive = older). Returns whether anything changed.
pub fn scroll_by(session: &Session, lines: i64) -> bool {
    let mut t = session.term.lock();
    let max = t.parser.screen().scrollback_len();
    let new = (t.scroll as i64 + lines).clamp(0, max as i64) as usize;
    let changed = new != t.scroll;
    t.scroll = new;
    changed
}

/// The 14 px history bar: bottom = live output, drag or click to move through history.
fn history_bar(ui: &mut egui::Ui, session: &Session, tui: &mut TermUi, bar: Rect, id: egui::Id, rows: usize) {
    use crate::scrolling::{bar_handle, offset_for_handle};
    let (length, offset) = {
        let t = session.term.lock();
        (t.parser.screen().scrollback_len(), t.scroll)
    };
    let painter = ui.painter_at(bar);
    painter.rect_filled(bar, 0.0, theme::bg2());
    let enabled = length > 0;
    let sense = if enabled { Sense::click_and_drag() } else { Sense::hover() };
    let resp = ui.interact(bar, id, sense).on_hover_text("Scroll terminal history · bottom returns to live output");
    if !enabled {
        tui.bar_grab = None;
        return;
    }
    let track = bar.height();
    let (top, height) = bar_handle(track, length, rows, offset);
    let handle = Rect::from_min_size(Pos2::new(bar.left() + 3.0, bar.top() + top), Vec2::new(bar.width() - 6.0, height));
    if resp.drag_started() {
        if let Some(p) = resp.interact_pointer_pos() {
            tui.bar_grab = Some(if handle.contains(p) { p.y - handle.top() } else { height / 2.0 });
        }
    }
    if resp.dragged() {
        if let (Some(p), Some(grab)) = (resp.interact_pointer_pos(), tui.bar_grab) {
            let target = offset_for_handle(track, length, rows, p.y - bar.top() - grab);
            scroll_by(session, target as i64 - offset as i64);
        }
    }
    if resp.drag_stopped() {
        tui.bar_grab = None;
    }
    // a click on the track pages one screen toward the pointer
    if resp.clicked() {
        if let Some(p) = resp.interact_pointer_pos() {
            if p.y < handle.top() {
                scroll_by(session, rows.max(1) as i64);
            } else if p.y > handle.bottom() {
                scroll_by(session, -(rows.max(1) as i64));
            }
        }
    }
    let hot = resp.hovered() || tui.bar_grab.is_some();
    painter.rect_filled(handle, 4.0, if hot { theme::accent() } else { theme::mute() });
}

/// Blink phase: shown for 500 ms, hidden for 500 ms.
pub fn cursor_visible(time: f64) -> bool {
    ((time * 2.0).floor() as i64) % 2 == 0
}

fn word_at(session: &Session, row: u16, col: u16) -> Option<((u16, u16), (u16, u16))> {
    let mut t = session.term.lock();
    let scroll = t.scroll;
    let cols = t.cols;
    t.parser.screen_mut().set_scrollback(scroll);
    let ch = |t: &crate::session::TermState, c: u16| -> char {
        t.parser.screen().cell(row, c).and_then(|x| x.contents().chars().next()).unwrap_or(' ')
    };
    let is_word = |c: char| !c.is_whitespace();
    let result = if col < cols && is_word(ch(&t, col)) {
        let (mut a, mut b) = (col, col);
        while a > 0 && is_word(ch(&t, a - 1)) {
            a -= 1;
        }
        while b + 1 < cols && is_word(ch(&t, b + 1)) {
            b += 1;
        }
        Some(((row, a), (row, b)))
    } else {
        None
    };
    t.parser.screen_mut().set_scrollback(0);
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cursor_blinks_every_half_second() {
        assert!(cursor_visible(0.0) && cursor_visible(0.49));
        assert!(!cursor_visible(0.5) && !cursor_visible(0.99));
        assert!(cursor_visible(1.0));
    }

    #[test]
    fn basic_colors_are_darkened_on_pale_paper() {
        theme::set_terminal_style(14, false, false, None, theme::parse_hex("#ffffff"));
        let c = resolve(vt100::Color::Idx(2), Color32::BLACK, false);
        assert_eq!(c, theme::darker(idx_color(2)));
        // 256-colour and true-colour values are used as given
        assert_eq!(resolve(vt100::Color::Idx(100), Color32::BLACK, false), idx_color(100));
        theme::set_terminal_style(14, false, false, None, None);
        assert_eq!(resolve(vt100::Color::Idx(2), Color32::BLACK, false), idx_color(2));
    }
}
