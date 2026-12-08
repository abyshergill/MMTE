mod ai;
mod config;
mod conn;
#[cfg(unix)]
mod dsa;
#[cfg(not(unix))]
#[path = "dsa_stub.rs"]
mod dsa;
#[cfg(test)]
mod e2e_tests;
mod editlogic;
mod highlight;
mod hostkeys;
mod logclean;
mod macrorec;
mod mcp;
mod plugins;
mod samples;
mod scrolling;
mod script;
mod session;
mod sftp;
mod sftp_paging;
mod suite;
mod ui;

fn main() -> eframe::Result {
    // `mmte --mcp`: stdio MCP server for AI clients (no window)
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("--mcp") => {
            mcp::run_stdio_server();
            return Ok(());
        }
        Some("--mcp-check") => std::process::exit(mcp::check_from_terminal()),
        Some("--mcp-setup") => {
            for (name, text) in mcp::setup_sections(&mcp::current_exe(), cfg!(windows)) {
                println!("{name}:\n{text}\n");
            }
            return Ok(());
        }
        _ => {}
    }
    let mut viewport = eframe::egui::ViewportBuilder::default()
        .with_title(config::APP_NAME)
        .with_inner_size([1340.0, 780.0])
        .with_min_inner_size([1020.0, 620.0]);
    if let Some(icon) = ui::icon::window_icon() {
        viewport = viewport.with_icon(std::sync::Arc::new(icon));
    }
    let options = eframe::NativeOptions { viewport, ..Default::default() };
    eframe::run_native(config::APP_NAME, options, Box::new(|cc| Ok(Box::new(ui::app::App::new(cc)))))
}
