//! The user's terminal typeface: system fixed-width fonts found with fontdb and loaded into egui.

use eframe::egui::{self, FontData, FontDefinitions, FontFamily};
use once_cell::sync::Lazy;
use std::sync::Arc;

static DB: Lazy<fontdb::Database> = Lazy::new(|| {
    let mut db = fontdb::Database::new();
    db.load_system_fonts();
    db
});

/// Installed fixed-width font families, sorted.
pub fn monospace_families() -> Vec<String> {
    let mut names: Vec<String> = DB.faces().filter(|f| f.monospaced).filter_map(|f| f.families.first().map(|(n, _)| n.clone())).collect();
    names.sort_by_key(|n| n.to_lowercase());
    names.dedup();
    names
}

/// The regular face of `family` as `(font file bytes, face index)`.
pub fn load(family: &str) -> Option<(Vec<u8>, u32)> {
    let query = fontdb::Query { families: &[fontdb::Family::Name(family)], weight: fontdb::Weight::NORMAL, stretch: fontdb::Stretch::Normal, style: fontdb::Style::Normal };
    let id = DB.query(&query)?;
    // fontdb matches family names case-insensitively but may fall back; insist on the name asked for
    let face = DB.face(id)?;
    if !face.families.iter().any(|(n, _)| n.eq_ignore_ascii_case(family)) {
        return None;
    }
    DB.with_face_data(id, |data, index| (data.to_vec(), index))
}

/// Make `family` the terminal font (egui's own monospace font stays as the fallback for missing
/// glyphs). Returns false when the family is not installed: the built-in monospace font is used.
pub fn install(ctx: &egui::Context, family: Option<&str>) -> bool {
    let mut defs = FontDefinitions::default();
    let mut fallback = defs.families.get(&FontFamily::Monospace).cloned().unwrap_or_default();
    let loaded = family.filter(|f| !f.trim().is_empty()).and_then(|f| load(f).map(|d| (f.to_string(), d)));
    let ok = loaded.is_some();
    if let Some((name, (bytes, index))) = loaded {
        let key = format!("terminal:{name}");
        let mut data = FontData::from_owned(bytes);
        data.index = index;
        defs.font_data.insert(key.clone(), Arc::new(data));
        fallback.insert(0, key);
    }
    defs.families.insert(FontFamily::Name(super::theme::TERMINAL_FAMILY.into()), fallback);
    ctx.set_fonts(defs);
    ok
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_and_loads_system_monospace_fonts() {
        let families = monospace_families();
        // CI machines may have no fonts at all; on a desktop there is always at least one
        if let Some(first) = families.first() {
            let (bytes, _) = load(first).expect("a listed family can be loaded");
            assert!(bytes.len() > 1000);
        }
        assert!(load("Definitely Not A Real Font 123").is_none());
    }
}
