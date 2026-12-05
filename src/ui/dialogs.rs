//! Modal-ish dialogs: connection forms, profiles, rename, alerts, about, samples, plugin manager.

use super::theme;
use crate::config::ProfileStore;
use crate::conn::{self, ConnSpec};
use crate::plugins::PluginInfo;
use eframe::egui::{self, Align2, RichText};
use serde_json::json;
use std::collections::VecDeque;

pub const BAUD_RATES: &[u32] = &[300, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000, 1500000, 2000000];

pub enum Action {
    Connect(ConnSpec),
    SaveSshProfile { name: String, host: String, user: String, port: u16, identity: String, gss: bool, term: String },
    SaveRawProfile { name: String, host: String, port: u16 },
    SaveTelnetProfile { name: String, host: String, port: u16 },
    Rename(String),
    Error(String, String),
    OpenSample(&'static str, &'static str),
}

pub fn dialog_window(title: &str) -> egui::Window<'static> {
    egui::Window::new(title.to_string()).collapsible(false).resizable(false).anchor(Align2::CENTER_CENTER, [0.0, 0.0])
}

#[derive(Default)]
pub struct SshForm {
    profile: String,
    name: String,
    host: String,
    user: String,
    password: String,
    port: String,
    /// Login method: false = password, true = private key.
    use_key: bool,
    identity: String,
    /// Unlocks the key file; never saved.
    passphrase: String,
    term: String,
    gss: bool,
    /// Kerberos cannot be turned on here; an old profile that has it may only clear it.
    gss_editable: bool,
    save: bool,
    first: bool,
}

#[derive(Default)]
pub struct RawForm {
    profiles: serde_json::Map<String, serde_json::Value>,
    profile: String,
    name: String,
    host: String,
    port: String,
    save: bool,
}

#[derive(Default)]
pub struct TelnetForm {
    profile: String,
    name: String,
    host: String,
    port: String,
    save: bool,
}

pub struct SerialForm {
    ports: Vec<(String, String)>,
    port_idx: usize,
    custom: bool,
    baud: u32,
    custom_baud: String,
    bytesize: u8,
    parity: char,
    stopbits: f32,
}

pub enum Dlg {
    None,
    Ssh(SshForm),
    Telnet(TelnetForm),
    Raw(RawForm),
    Serial(SerialForm),
    Rename(String, bool),
    About,
    Samples,
    PluginManager,
    NewPlugin(String),
    Message(String, String),
}

pub struct PendingAlert {
    pub message: String,
    pub reply: crossbeam_channel::Sender<bool>,
}
pub struct PendingInput {
    pub secret: bool,
    pub prompt: String,
    pub text: String,
    pub reply: crossbeam_channel::Sender<String>,
    pub first: bool,
}

pub struct PendingGate {
    pub script: String,
    pub reason: String,
    pub tail: String,
    pub reply: crossbeam_channel::Sender<String>,
}
pub struct PendingConfirm {
    pub title: String,
    pub message: String,
    pub yes: String,
    pub no: String,
    pub reply: crossbeam_channel::Sender<bool>,
}

pub struct Dialogs {
    pub icon: Option<egui::TextureHandle>,
    pub gates: VecDeque<PendingGate>,
    pub confirms: VecDeque<PendingConfirm>,
    pub current: Dlg,
    pub alerts: VecDeque<PendingAlert>,
    pub inputs: VecDeque<PendingInput>,
}

impl Dialogs {
    pub fn new() -> Self {
        Self { icon: None, gates: VecDeque::new(), confirms: VecDeque::new(), current: Dlg::None, alerts: VecDeque::new(), inputs: VecDeque::new() }
    }

    pub fn open_ssh(&mut self, store: &ProfileStore, profile: Option<&str>) {
        let mut f = SshForm { port: "22".into(), term: "xterm".into(), save: true, first: true, ..Default::default() };
        if let Some(p) = profile {
            Self::load_ssh(&mut f, store, p);
        }
        self.current = Dlg::Ssh(f);
    }

    /// Screenshot helper: the SSH dialog in private-key mode.
    pub fn demo_key_login(&mut self) {
        if let Dlg::Ssh(f) = &mut self.current {
            f.use_key = true;
            f.host = "10.20.0.5".into();
            f.user = "admin".into();
            f.identity = "~/.ssh/id_ed25519".into();
        }
    }

    fn load_ssh(f: &mut SshForm, store: &ProfileStore, name: &str) {
        if let Some(p) = store.profiles.get(name) {
            f.profile = name.to_string();
            f.name = name.to_string();
            f.host = p["host"].as_str().unwrap_or("").to_string();
            f.user = p["username"].as_str().unwrap_or("").to_string();
            f.port = p["port"].as_u64().unwrap_or(22).to_string();
            // a password is never stored in a profile, and must not leak from one profile to another
            f.password.clear();
            f.passphrase.clear();
            f.identity = p["identity"].as_str().unwrap_or("").to_string();
            f.use_key = !f.identity.trim().is_empty();
            f.gss = p["gss"].as_bool().unwrap_or(false);
            f.gss_editable = f.gss;
            f.term = p["term"].as_str().filter(|t| !t.is_empty()).unwrap_or("xterm").to_string();
        }
    }

    pub fn open_raw(&mut self, profiles: serde_json::Map<String, serde_json::Value>) {
        self.current = Dlg::Raw(RawForm { profiles, port: "23".into(), save: true, ..Default::default() });
    }

    pub fn open_telnet(&mut self, store: &ProfileStore, profile: Option<&str>) {
        let mut f = TelnetForm { port: "23".into(), save: true, ..Default::default() };
        if let Some(name) = profile {
            if let Some(p) = store.profiles.get(name) {
                f.profile = name.to_string();
                f.name = name.to_string();
                f.host = p["host"].as_str().unwrap_or("").to_string();
                f.port = p["port"].as_u64().unwrap_or(23).to_string();
            }
        }
        self.current = Dlg::Telnet(f);
    }

    pub fn open_serial(&mut self) {
        let mut ports = conn::list_serial_ports();
        if ports.is_empty() {
            let fallback = if cfg!(windows) { "COM1" } else { "/dev/ttyUSB0" };
            ports.push((fallback.to_string(), fallback.to_string()));
        }
        self.current = Dlg::Serial(SerialForm { ports, port_idx: 0, custom: false, baud: 115200, custom_baud: String::new(), bytesize: 8, parity: 'N', stopbits: 1.0 });
    }

    pub fn message(&mut self, title: &str, text: &str) {
        self.current = Dlg::Message(title.to_string(), text.to_string());
    }

    pub fn show(&mut self, ctx: &egui::Context, ssh: &ProfileStore, telnet: &ProfileStore, plugins: &[PluginInfo], plugin_dirs: &[std::path::PathBuf]) -> Vec<Action> {
        let mut actions = Vec::new();
        let mut close = false;
        let icon = self.icon.clone();
        match &mut self.current {
            Dlg::None => {}
            Dlg::Ssh(f) => {
                dialog_window("Connect SSH").show(ctx, |ui| {
                    ui.heading("SSH Connection");
                    ui.add_space(6.0);
                    egui::Grid::new("ssh_grid").num_columns(2).spacing([10.0, 8.0]).show(ui, |ui| {
                        ui.label("Saved profile");
                        let mut chosen: Option<String> = None;
                        egui::ComboBox::from_id_salt("ssh_profile").width(260.0).selected_text(if f.profile.is_empty() { "(none)".to_string() } else { f.profile.clone() }).show_ui(ui, |ui| {
                            if ui.selectable_label(f.profile.is_empty(), "(none)").clicked() {
                                chosen = Some(String::new());
                            }
                            let mut names = ssh.names();
                            names.sort();
                            for n in names {
                                if ui.selectable_label(f.profile == n, &n).clicked() {
                                    chosen = Some(n);
                                }
                            }
                        });
                        if let Some(n) = chosen {
                            if n.is_empty() {
                                f.profile.clear();
                            } else {
                                Self::load_ssh(f, ssh, &n);
                            }
                        }
                        ui.end_row();
                        ui.label("Profile name");
                        ui.add(egui::TextEdit::singleline(&mut f.name).desired_width(260.0));
                        ui.end_row();
                        ui.label("Host/IP");
                        let r = ui.add(egui::TextEdit::singleline(&mut f.host).desired_width(260.0));
                        if f.first {
                            r.request_focus();
                            f.first = false;
                        }
                        ui.end_row();
                        ui.label("Username");
                        ui.add(egui::TextEdit::singleline(&mut f.user).desired_width(260.0));
                        ui.end_row();
                        ui.label("Port");
                        ui.add(egui::TextEdit::singleline(&mut f.port).desired_width(80.0));
                        ui.end_row();
                        ui.label("Login method");
                        egui::ComboBox::from_id_salt("ssh_method").selected_text(if f.use_key { "Private key" } else { "Password" }).show_ui(ui, |ui| {
                            ui.selectable_value(&mut f.use_key, false, "Password");
                            ui.selectable_value(&mut f.use_key, true, "Private key");
                        });
                        ui.end_row();
                        if f.use_key {
                            ui.label("Private key file");
                            ui.horizontal(|ui| {
                                ui.add(egui::TextEdit::singleline(&mut f.identity).hint_text("RSA, ECDSA, Ed25519 or legacy DSA (PEM)").desired_width(184.0));
                                if ui.button("Browse…").clicked() {
                                    let mut dlg = rfd::FileDialog::new().set_title("Select SSH private key");
                                    if let Some(dir) = dirs::home_dir().map(|h| h.join(".ssh")).filter(|d| d.is_dir()) {
                                        dlg = dlg.set_directory(dir);
                                    }
                                    if let Some(p) = dlg.pick_file() {
                                        f.identity = p.to_string_lossy().to_string();
                                    }
                                }
                            });
                            ui.end_row();
                            ui.label("Key passphrase");
                            ui.add(egui::TextEdit::singleline(&mut f.passphrase).password(true).hint_text("Optional; never saved").desired_width(260.0));
                            ui.end_row();
                        } else {
                            ui.label("Password");
                            ui.add(egui::TextEdit::singleline(&mut f.password).password(true).desired_width(260.0));
                            ui.end_row();
                        }
                        ui.label("GSSAPI");
                        ui.add_enabled(f.gss_editable, egui::Checkbox::new(&mut f.gss, "Kerberos unavailable in this SSH client"));
                        ui.end_row();
                        ui.label("Terminal type");
                        egui::ComboBox::from_id_salt("ssh_term").selected_text(f.term.clone()).show_ui(ui, |ui| {
                            for t in ["xterm", "vt100"] {
                                ui.selectable_value(&mut f.term, t.to_string(), t);
                            }
                        });
                        ui.end_row();
                    });
                    ui.checkbox(&mut f.save, "Save/update profile");
                    theme::hint(ui, "Leave the password empty to use your SSH agent or ~/.ssh keys. Passwords and passphrases are never saved.");
                    ui.add_space(8.0);
                    let mut go = ui.input(|i| i.key_pressed(egui::Key::Enter)) && !f.host.is_empty();
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Connect")).clicked() {
                            go = true;
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                    if go {
                        if f.host.trim().is_empty() {
                            actions.push(Action::Error("Missing host".into(), "Enter the SSH host/IP.".into()));
                        } else if let (Ok(port), Some(Err(msg))) = (f.port.trim().parse::<u16>(), f.use_key.then(|| crate::conn::check_private_key_file(&f.identity))) {
                            let _ = port;
                            actions.push(Action::Error("Private key required".into(), msg));
                        } else if let Ok(port) = f.port.trim().parse::<u16>() {
                            let identity: String = if f.use_key { f.identity.trim().into() } else { String::new() };
                            if f.save {
                                let name = if f.name.trim().is_empty() { f.host.trim().to_string() } else { f.name.trim().to_string() };
                                actions.push(Action::SaveSshProfile { name, host: f.host.trim().into(), user: f.user.trim().into(), port, identity: identity.clone(), gss: f.gss, term: f.term.clone() });
                            }
                            // only the secret of the chosen method is used
                            let password = if f.use_key { String::new() } else { f.password.clone() };
                            let passphrase = if f.use_key { f.passphrase.clone() } else { String::new() };
                            actions.push(Action::Connect(ConnSpec::Ssh { host: f.host.trim().into(), username: f.user.trim().into(), password, port, look_for_keys: true, identity, passphrase, term: f.term.clone(), gss: f.gss }));
                            crate::conn::wipe(&mut f.password);
                            crate::conn::wipe(&mut f.passphrase);
                            close = true;
                        } else {
                            actions.push(Action::Error("Invalid port".into(), "Port must be numeric.".into()));
                        }
                    }
                });
            }
            Dlg::Telnet(f) => {
                dialog_window("Connect Telnet").show(ctx, |ui| {
                    ui.heading("Telnet Connection");
                    ui.add_space(6.0);
                    egui::Grid::new("tel_grid").num_columns(2).spacing([10.0, 8.0]).show(ui, |ui| {
                        ui.label("Saved profile");
                        let mut chosen: Option<String> = None;
                        egui::ComboBox::from_id_salt("tel_profile").width(260.0).selected_text(if f.profile.is_empty() { "(none)".to_string() } else { f.profile.clone() }).show_ui(ui, |ui| {
                            if ui.selectable_label(f.profile.is_empty(), "(none)").clicked() {
                                chosen = Some(String::new());
                            }
                            let mut names = telnet.names();
                            names.sort();
                            for n in names {
                                if ui.selectable_label(f.profile == n, &n).clicked() {
                                    chosen = Some(n);
                                }
                            }
                        });
                        if let Some(n) = chosen {
                            f.profile = n.clone();
                            if let Some(p) = telnet.profiles.get(&n) {
                                f.name = n;
                                f.host = p["host"].as_str().unwrap_or("").into();
                                f.port = p["port"].as_u64().unwrap_or(23).to_string();
                            }
                        }
                        ui.end_row();
                        ui.label("Profile name");
                        ui.add(egui::TextEdit::singleline(&mut f.name).desired_width(260.0));
                        ui.end_row();
                        ui.label("Host/IP");
                        ui.add(egui::TextEdit::singleline(&mut f.host).desired_width(260.0));
                        ui.end_row();
                        ui.label("Port");
                        ui.add(egui::TextEdit::singleline(&mut f.port).desired_width(80.0));
                        ui.end_row();
                    });
                    ui.checkbox(&mut f.save, "Save/update profile");
                    theme::hint(ui, "Press Ctrl+] in a Telnet terminal to disconnect.");
                    ui.add_space(8.0);
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Connect")).clicked() {
                            if f.host.trim().is_empty() {
                                actions.push(Action::Error("Missing host".into(), "Enter the Telnet host/IP.".into()));
                            } else if let Ok(port) = f.port.trim().parse::<u16>() {
                                if f.save {
                                    let name = if f.name.trim().is_empty() { format!("{}:{}", f.host.trim(), port) } else { f.name.trim().to_string() };
                                    actions.push(Action::SaveTelnetProfile { name, host: f.host.trim().into(), port });
                                }
                                actions.push(Action::Connect(ConnSpec::Telnet { host: f.host.trim().into(), port }));
                                close = true;
                            } else {
                                actions.push(Action::Error("Invalid port".into(), "Port must be numeric.".into()));
                            }
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                });
            }
            Dlg::Raw(f) => {
                dialog_window("Raw TCP (unencrypted)").show(ctx, |ui| {
                    ui.heading("Raw TCP Connection");
                    ui.add_space(6.0);
                    egui::Grid::new("raw_grid").num_columns(2).spacing([10.0, 8.0]).show(ui, |ui| {
                        ui.label("Saved profile");
                        let mut chosen: Option<String> = None;
                        egui::ComboBox::from_id_salt("raw_profile").width(260.0).selected_text(if f.profile.is_empty() { "(none)".to_string() } else { f.profile.clone() }).show_ui(ui, |ui| {
                            if ui.selectable_label(f.profile.is_empty(), "(none)").clicked() {
                                chosen = Some(String::new());
                            }
                            let mut names: Vec<String> = f.profiles.keys().cloned().collect();
                            names.sort();
                            for n in names {
                                if ui.selectable_label(f.profile == n, &n).clicked() {
                                    chosen = Some(n);
                                }
                            }
                        });
                        if let Some(n) = chosen {
                            f.profile = n.clone();
                            if let Some(p) = f.profiles.get(&n) {
                                f.name = n;
                                f.host = p["host"].as_str().unwrap_or("").into();
                                f.port = p["port"].as_u64().unwrap_or(23).to_string();
                            }
                        }
                        ui.end_row();
                        ui.label("Profile name");
                        ui.add(egui::TextEdit::singleline(&mut f.name).desired_width(260.0));
                        ui.end_row();
                        ui.label("Host/IP");
                        ui.add(egui::TextEdit::singleline(&mut f.host).desired_width(260.0));
                        ui.end_row();
                        ui.label("Port");
                        ui.add(egui::TextEdit::singleline(&mut f.port).desired_width(80.0));
                        ui.end_row();
                    });
                    ui.checkbox(&mut f.save, "Save/update profile");
                    theme::hint(ui, "UTF-8 console over plain TCP: no Telnet negotiation and no encryption. Prefer SSH for sensitive sessions.");
                    ui.add_space(8.0);
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Connect")).clicked() {
                            if f.host.trim().is_empty() {
                                actions.push(Action::Error("Missing host".into(), "Enter the host/IP.".into()));
                            } else if let Ok(port) = f.port.trim().parse::<u16>().map_err(|_| ()).and_then(|p| if p == 0 { Err(()) } else { Ok(p) }) {
                                if f.save {
                                    let name = if f.name.trim().is_empty() { format!("{}:{}", f.host.trim(), port) } else { f.name.trim().to_string() };
                                    actions.push(Action::SaveRawProfile { name, host: f.host.trim().into(), port });
                                }
                                actions.push(Action::Connect(ConnSpec::Raw { host: f.host.trim().into(), port }));
                                close = true;
                            } else {
                                actions.push(Action::Error("Invalid port".into(), "Port must be a number from 1 to 65535.".into()));
                            }
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                });
            }
            Dlg::Serial(f) => {
                dialog_window("Connect Serial").show(ctx, |ui| {
                    ui.heading("Serial Connection");
                    ui.add_space(6.0);
                    egui::Grid::new("ser_grid").num_columns(2).spacing([10.0, 8.0]).show(ui, |ui| {
                        ui.label("Port");
                        egui::ComboBox::from_id_salt("ser_port").width(320.0).selected_text(f.ports[f.port_idx].1.clone()).show_ui(ui, |ui| {
                            for (i, (_, desc)) in f.ports.iter().enumerate() {
                                ui.selectable_value(&mut f.port_idx, i, desc);
                            }
                        });
                        ui.end_row();
                        ui.label("Baud rate mode");
                        ui.horizontal(|ui| {
                            ui.radio_value(&mut f.custom, false, "Preset");
                            ui.radio_value(&mut f.custom, true, "Custom");
                        });
                        ui.end_row();
                        if f.custom {
                            ui.label("Custom baud");
                            ui.add(egui::TextEdit::singleline(&mut f.custom_baud).hint_text("Example: 250000").desired_width(140.0));
                        } else {
                            ui.label("Preset baud");
                            egui::ComboBox::from_id_salt("ser_baud").selected_text(f.baud.to_string()).show_ui(ui, |ui| {
                                for b in BAUD_RATES {
                                    ui.selectable_value(&mut f.baud, *b, b.to_string());
                                }
                            });
                        }
                        ui.end_row();
                        ui.label("Data bits");
                        egui::ComboBox::from_id_salt("ser_bits").selected_text(f.bytesize.to_string()).show_ui(ui, |ui| {
                            for b in [5u8, 6, 7, 8] {
                                ui.selectable_value(&mut f.bytesize, b, b.to_string());
                            }
                        });
                        ui.end_row();
                        ui.label("Parity");
                        egui::ComboBox::from_id_salt("ser_par").selected_text(match f.parity { 'E' => "Even", 'O' => "Odd", _ => "None" }).show_ui(ui, |ui| {
                            ui.selectable_value(&mut f.parity, 'N', "None");
                            ui.selectable_value(&mut f.parity, 'E', "Even");
                            ui.selectable_value(&mut f.parity, 'O', "Odd");
                        });
                        ui.end_row();
                        ui.label("Stop bits");
                        egui::ComboBox::from_id_salt("ser_stop").selected_text(f.stopbits.to_string()).show_ui(ui, |ui| {
                            ui.selectable_value(&mut f.stopbits, 1.0, "1");
                            ui.selectable_value(&mut f.stopbits, 2.0, "2");
                        });
                        ui.end_row();
                    });
                    ui.add_space(8.0);
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Connect")).clicked() {
                            let baud = if f.custom { f.custom_baud.trim().parse::<u32>().ok().filter(|b| *b > 0) } else { Some(f.baud) };
                            match baud {
                                Some(baud) => {
                                    actions.push(Action::Connect(ConnSpec::Serial { port: f.ports[f.port_idx].0.clone(), baud, bytesize: f.bytesize, parity: f.parity, stopbits: f.stopbits }));
                                    close = true;
                                }
                                None => actions.push(Action::Error("Invalid baud".into(), "Enter a numeric baud rate.".into())),
                            }
                        }
                        if ui.button("Refresh ports").clicked() {
                            let ports = conn::list_serial_ports();
                            if !ports.is_empty() {
                                f.ports = ports;
                                f.port_idx = 0;
                            }
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                });
            }
            Dlg::Rename(name, first) => {
                dialog_window("Rename Terminal").show(ctx, |ui| {
                    ui.label(RichText::new("Enter New Terminal Name:").strong());
                    let r = ui.add(egui::TextEdit::singleline(name).desired_width(280.0));
                    if *first {
                        r.request_focus();
                        *first = false;
                    }
                    let enter = r.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter));
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Save")).clicked() || enter {
                            actions.push(Action::Rename(name.trim().to_string()));
                            close = true;
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                });
            }
            Dlg::About => {
                dialog_window("About Modern Multi Terminal").show(ctx, |ui| {
                    ui.horizontal(|ui| {
                        if let Some(tex) = &icon {
                            ui.add(egui::Image::new((tex.id(), egui::vec2(64.0, 64.0))));
                        }
                        ui.heading("Modern Multi Terminal");
                    });
                    ui.label("SSH / Serial / Telnet terminal with scripting (Python + Tera Term macros), SFTP and an AI assistant that can use Ollama or hosted LLM APIs.");
                    ui.add_space(4.0);
                    ui.label("Engineered by Aby Shergill · BSD License");
                    ui.hyperlink("https://github.com/abyshergill/modern_multi_terminal");
                    ui.add_space(4.0);
                    theme::hint(ui, &format!("Rust edition · v{}", env!("CARGO_PKG_VERSION")));
                    if ui.button("Close").clicked() {
                        close = true;
                    }
                });
            }
            Dlg::Samples => {
                egui::Window::new("Preset Script Templates").collapsible(false).default_size([640.0, 480.0]).anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
                    egui::ScrollArea::vertical().show(ui, |ui| {
                        for (title, desc, code, ext) in crate::samples::SAMPLES {
                            egui::Frame::group(ui.style()).show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                ui.horizontal(|ui| {
                                    ui.vertical(|ui| {
                                        ui.label(RichText::new(*title).strong().color(theme::term_accent()));
                                        ui.label(RichText::new(*desc).color(theme::dim()));
                                    });
                                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                        if ui.button("Open in editor").clicked() {
                                            actions.push(Action::OpenSample(code, ext));
                                        }
                                    });
                                });
                            });
                        }
                    });
                    if ui.button("Close").clicked() {
                        close = true;
                    }
                });
            }
            Dlg::PluginManager => {
                egui::Window::new("Plugin Manager").collapsible(false).default_size([620.0, 420.0]).anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
                    egui::ScrollArea::vertical().max_height(320.0).show(ui, |ui| {
                        if plugins.is_empty() {
                            ui.label("No plugins found.");
                        }
                        for p in plugins {
                            ui.horizontal(|ui| {
                                ui.label(RichText::new(if p.loaded { "OK" } else { "FAILED" }).color(if p.loaded { theme::ok() } else { theme::err() }).strong());
                                ui.label(RichText::new(format!("{} {}", p.name, p.version)).strong());
                            });
                            ui.label(RichText::new(p.path.display().to_string()).color(theme::mute()).size(12.0));
                            if !p.description.is_empty() {
                                ui.label(&p.description);
                            }
                            if !p.error.is_empty() {
                                ui.label(RichText::new(format!("Error: {}", p.error)).color(theme::err()));
                            }
                            ui.separator();
                        }
                    });
                    theme::hint(ui, "Plugin folders:");
                    for d in plugin_dirs {
                        theme::hint(ui, &format!("  {}", d.display()));
                    }
                    if ui.button("Close").clicked() {
                        close = true;
                    }
                });
            }
            Dlg::NewPlugin(name) => {
                dialog_window("New Plugin").show(ctx, |ui| {
                    ui.label("Plugin file name:");
                    ui.add(egui::TextEdit::singleline(name).desired_width(280.0));
                    ui.horizontal(|ui| {
                        if ui.add(theme::accent_button("Create")).clicked() {
                            match crate::plugins::create_from_template(name) {
                                Ok(path) => {
                                    actions.push(Action::OpenSample("", ""));
                                    actions.push(Action::Error("Plugin created".into(), format!("Created {}\nEdit it, then Plugins > Reload Plugins.", path.display())));
                                }
                                Err(e) => actions.push(Action::Error("New Plugin".into(), e)),
                            }
                            close = true;
                        }
                        if ui.button("Cancel").clicked() {
                            close = true;
                        }
                    });
                });
            }
            Dlg::Message(title, text) => {
                dialog_window(title).show(ctx, |ui| {
                    ui.label(text.as_str());
                    ui.add_space(6.0);
                    if ui.add(theme::accent_button("OK")).clicked() || ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                        close = true;
                    }
                });
            }
        }
        if close {
            // an Error action opens a message dialog afterwards, so only clear when nothing replaces it
            self.current = Dlg::None;
        }

        // Script alerts and input prompts (from running scripts)
        if let Some(a) = self.alerts.front() {
            let mut answer: Option<bool> = None;
            dialog_window("Script Alert").show(ctx, |ui| {
                ui.label(&a.message);
                ui.label("Do you want to continue script execution?");
                ui.add_space(6.0);
                ui.horizontal(|ui| {
                    if ui.add(theme::accent_button("Yes")).clicked() {
                        answer = Some(true);
                    }
                    if ui.button("No").clicked() {
                        answer = Some(false);
                    }
                });
            });
            if let Some(ans) = answer {
                let a = self.alerts.pop_front().unwrap();
                let _ = a.reply.send(ans);
            }
        }
        if let Some(inp) = self.inputs.front_mut() {
            let mut done: Option<Option<String>> = None;
            dialog_window("Script Input").show(ctx, |ui| {
                ui.label(&inp.prompt);
                let r = ui.add(egui::TextEdit::singleline(&mut inp.text).password(inp.secret).desired_width(300.0));
                if inp.first {
                    r.request_focus();
                    inp.first = false;
                }
                let enter = r.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter));
                ui.horizontal(|ui| {
                    if ui.add(theme::accent_button("OK")).clicked() || enter {
                        done = Some(Some(inp.text.clone()));
                    }
                    if ui.button("Cancel").clicked() {
                        done = Some(None);
                    }
                });
            });
            if let Some(d) = done {
                let inp = self.inputs.pop_front().unwrap();
                let _ = inp.reply.send(d.unwrap_or_default());
            }
        }
        if let Some(g) = self.gates.front() {
            let mut choice: Option<&'static str> = None;
            egui::Window::new("\u{26A0} Playlist Gate Triggered").collapsible(false).resizable(false).anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
                ui.set_width(520.0);
                ui.label(RichText::new("Execution Handoff Failed").color(theme::err()).heading());
                ui.label(RichText::new(format!("Script: '{}'\nReason: {}", g.script, g.reason)).color(theme::dim()));
                ui.label(RichText::new("Terminal Output Context (last 250 chars):").strong());
                egui::Frame::new().fill(theme::term_bg()).inner_margin(6.0).show(ui, |ui| {
                    ui.set_min_height(80.0);
                    ui.label(RichText::new(if g.tail.trim().is_empty() { "[No recent terminal output]" } else { g.tail.as_str() }).monospace().color(theme::term_fg()));
                });
                ui.horizontal(|ui| {
                    if ui.button("+15s More Time").clicked() {
                        choice = Some("EXTEND");
                    }
                    if ui.button("Force Next Script").clicked() {
                        choice = Some("FORCE");
                    }
                    if ui.add(theme::danger_button("Abort Playlist")).clicked() {
                        choice = Some("ABORT");
                    }
                });
            });
            if let Some(c) = choice {
                let g = self.gates.pop_front().unwrap();
                let _ = g.reply.send(c.to_string());
            }
        }
        if let Some(c) = self.confirms.front() {
            let mut ans: Option<bool> = None;
            dialog_window(&c.title).show(ctx, |ui| {
                ui.label(&c.message);
                ui.add_space(6.0);
                ui.horizontal(|ui| {
                    if ui.add(theme::accent_button(&c.yes)).clicked() {
                        ans = Some(true);
                    }
                    if ui.button(&c.no).clicked() {
                        ans = Some(false);
                    }
                });
            });
            // Escape is the safe answer
            if ans.is_none() && ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
                ans = Some(false);
            }
            if let Some(a) = ans {
                let c = self.confirms.pop_front().unwrap();
                let _ = c.reply.send(a);
            }
        }
        let _ = json!(null);
        actions
    }
}
