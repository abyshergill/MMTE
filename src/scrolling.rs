//! Scroll input and history-bar calculations, independent of the UI toolkit.

/// Turns wheel / touchpad movement into whole terminal lines, keeping the fractional rest so
/// slow touchpad scrolling and small wheel steps add up instead of being lost.
#[derive(Default, Debug, Clone)]
pub struct WheelLines {
    /// Pending movement as an exact fraction `num / den` lines.
    num: i64,
    den: i64,
}

impl WheelLines {
    /// `pixels`: pixel delta (touchpads; takes precedence when non-zero). `angle`: wheel angle in
    /// eighths of a degree (one notch = 120 = 3 lines). Returns whole lines to move now.
    pub fn take(&mut self, pixels: i64, angle: i64, line_height: i64) -> i64 {
        let (n, d) = if pixels != 0 { (pixels, line_height.max(1)) } else { (angle, 40) };
        if self.den == 0 {
            self.den = 1;
        }
        // remainder + n/d, kept exact
        let den = self.den * d;
        let num = self.num * d + n * self.den;
        let g = gcd(num.abs(), den).max(1);
        let (num, den) = (num / g, den / g);
        // truncate toward zero like Python's int(): the rest keeps its sign
        let whole = num / den;
        self.num = num - whole * den;
        self.den = den;
        whole
    }
}

fn gcd(mut a: i64, mut b: i64) -> i64 {
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

/// Map between the bar's top-based position and the terminal's lines-back-from-live. The same
/// function goes both ways; out-of-range values are clamped.
pub fn history_position(length: usize, value: i64) -> usize {
    length - (value.max(0) as usize).min(length)
}

/// History scroll bar geometry: `(handle top, handle height)` inside a track of `track` pixels,
/// for `length` lines of history, a page of `rows` and the current `offset` (0 = live output).
pub fn bar_handle(track: f32, length: usize, rows: usize, offset: usize) -> (f32, f32) {
    let rows = rows.max(1) as f32;
    let total = length as f32 + rows;
    let height = (track * rows / total).clamp(track.min(24.0), track);
    let value = history_position(length, offset as i64) as f32;
    let top = if length == 0 { 0.0 } else { (track - height) * value / length as f32 };
    (top, height)
}

/// Inverse of [`bar_handle`]: the offset for a handle whose top is at `top`.
pub fn offset_for_handle(track: f32, length: usize, rows: usize, top: f32) -> usize {
    let (_, height) = bar_handle(track, length, rows, 0);
    let free = (track - height).max(1.0);
    let value = ((top / free).clamp(0.0, 1.0) * length as f32).round() as i64;
    history_position(length, value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notches_and_horizontal_only() {
        let mut w = WheelLines::default();
        assert_eq!([120, 0, -120].map(|a| w.take(0, a, 16)), [3, 0, -3]);
    }

    #[test]
    fn partial_angles_add_up() {
        let mut w = WheelLines::default();
        assert_eq!([0; 4].map(|_| w.take(0, -10, 16)), [0, 0, 0, -1]);
    }

    #[test]
    fn pixels_take_precedence_and_direction_changes() {
        let mut w = WheelLines::default();
        assert_eq!([8, -8, 24, 8].map(|p| w.take(p, 120, 16)), [0, 0, 1, 1]);
    }

    #[test]
    fn history_endpoints_roundtrip_and_clamp() {
        for n in [0usize, 1, 25, 5000] {
            assert_eq!(history_position(n, 0), n);
            assert_eq!(history_position(n, n as i64), 0);
        }
        for pos in 0..=5000usize {
            assert_eq!(history_position(5000, history_position(5000, pos as i64) as i64), pos);
        }
        assert_eq!(history_position(10, -1), 10);
        assert_eq!(history_position(10, 15), 0);
    }

    #[test]
    fn bar_bottom_is_live_and_top_is_oldest() {
        let (top, h) = bar_handle(400.0, 1000, 40, 0);
        assert!((top + h - 400.0).abs() < 0.01, "live output sits at the bottom");
        let (top, _) = bar_handle(400.0, 1000, 40, 1000);
        assert_eq!(top, 0.0);
        // dragging the handle back maps to the same offsets
        for off in [0usize, 1, 500, 999, 1000] {
            let (top, _) = bar_handle(400.0, 1000, 40, off);
            assert_eq!(offset_for_handle(400.0, 1000, 40, top), off);
        }
        // no history: the handle fills the track
        assert_eq!(bar_handle(400.0, 0, 40, 0), (0.0, 400.0));
    }
}
