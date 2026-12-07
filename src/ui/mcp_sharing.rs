//! AI > MCP Sharing: share one terminal with a local AI client. Screen excerpts and commands need
//! the operator's approval in a non-modal prompt, unless the operator chose to approve that kind
//! of request automatically (a choice they can change at any time).

use super::theme;
use crate::mcp::{self, Bridge, Op, Request, Shared};
use crate::session::{Hub, Session};
use crossbeam_channel::{unbounded, Receiver, Sender};
use eframe::egui::{self, RichText};
use parking_lot::Mutex;
use std::sync::atomic::Ordering;
use std::sync::Arc;

struct Prompt {
    op: Op,
    /// Screen excerpt (read) or the command line.
    payload: String,
    session_id: u64,
    name: String,
    reply: crossbeam_channel::Sender<Result<String, String>>,
    alive: Arc<std::sync::atomic::AtomicBool>,
}

pub struct McpSharing {
    state: Arc<Mutex<Option<Shared>>>,
    bridge: Option<Bridge>,
    tx: Sender<Request>,
    rx: Receiver<Request>,
    /// Connection generation of the shared session when sharing started.
    generation: u64,
    prompt: Option<Prompt>,
    pub setup_open: bool,
    setup_tab: usize,
    /// Message for the app to show (title, text).
    pub notice: Option<(String, String)>,
    /// Which requests are approved without asking (saved in the settings by the app).
    pub auto: mcp::Auto,
    /// `auto` changed and should be saved.
    pub auto_changed: bool,
}

impl McpSharing {
    pub fn new() -> Self {
        let (tx, rx) = unbounded();
        Self { state: Arc::new(Mutex::new(None)), bridge: None, tx, rx, generation: 0, prompt: None, setup_open: false, setup_tab: 0, notice: None, auto: mcp::Auto::default(), auto_changed: false }
    }

    pub fn sharing(&self) -> bool {
        self.state.lock().is_some()
    }

    /// Items of the AI > MCP Sharing submenu.
    pub fn menu(&mut self, ui: &mut egui::Ui, hub: &Hub) {
        ui.menu_button("MCP Sharing", |ui| {
            if ui.button("Share current terminal: read requests").clicked() {
                self.start(hub, false);
                ui.close();
            }
            if ui.button("Share current terminal: read + command requests").clicked() {
                self.start(hub, true);
                ui.close();
            }
            if ui.add_enabled(self.sharing(), egui::Button::new("Stop sharing")).clicked() {
                self.stop();
                ui.close();
            }
            ui.separator();
            // approval policy: ask every time (default) or approve automatically; change any time
            let mut auto = self.auto;
            ui.checkbox(&mut auto.reads, "Auto-approve screen reads");
            ui.checkbox(&mut auto.commands, "Auto-approve commands");
            self.set_auto(auto);
            ui.separator();
            if ui.button("Set up an AI client…").clicked() {
                self.setup_open = true;
                ui.close();
            }
        });
    }

    pub fn start(&mut self, hub: &Hub, actions: bool) {
        let Some(s) = hub.active_session().filter(|s| s.is_connected()) else {
            self.notice = Some(("MCP sharing".into(), "Connect the terminal you want to share first.".into()));
            return;
        };
        self.stop();
        let started = mcp::endpoint().and_then(|ep| Bridge::start(&ep, self.state.clone(), self.tx.clone()));
        match started {
            Ok(b) => {
                *self.state.lock() = Some(Shared { session_id: s.id, name: s.name(), actions, auto: self.auto });
                self.generation = s.conn_gen.load(Ordering::SeqCst);
                self.bridge = Some(b);
            }
            Err(e) => self.notice = Some(("Cannot start MCP sharing".into(), e)),
        }
    }

    pub fn stop(&mut self) {
        *self.state.lock() = None;
        if let Some(mut b) = self.bridge.take() {
            b.stop();
        }
        // dropping the reply answers the waiting client with "denied or stopped"
        self.prompt = None;
        while let Ok(r) = self.rx.try_recv() {
            drop(r);
        }
    }

    /// Change which requests are approved automatically.
    pub fn set_auto(&mut self, auto: mcp::Auto) {
        if auto != self.auto {
            self.auto = auto;
            self.auto_changed = true;
            if let Some(st) = self.state.lock().as_mut() {
                st.auto = auto;
            }
        }
    }

    /// The shared session, if it is still the same open connection.
    fn shared_session(&self, hub: &Hub) -> Option<Arc<Session>> {
        let shared = self.state.lock().clone()?;
        hub.list().into_iter().find(|s| s.id == shared.session_id && !s.closed.load(Ordering::SeqCst) && s.is_connected() && s.conn_gen.load(Ordering::SeqCst) == self.generation)
    }

    /// Header text for the terminal `current`.
    pub fn header(&self, current: Option<u64>) -> String {
        let state = self.state.lock().clone();
        mcp::sharing_label(current, state.as_ref().map(|s| (s.session_id, s.name.as_str())), state.as_ref().is_some_and(|s| s.actions), self.auto)
    }

    /// Per frame: stop when the terminal went away, take new requests, draw the prompt.
    pub fn tick(&mut self, ctx: &egui::Context, hub: &Hub) {
        if self.sharing() {
            match self.shared_session(hub) {
                // closing the tab, disconnecting or replacing the connection revokes access
                None => self.stop(),
                Some(s) => {
                    // keep the reported name current after a rename
                    if let Some(st) = self.state.lock().as_mut() {
                        st.name = s.name();
                    }
                }
            }
        }
        while let Ok(req) = self.rx.try_recv() {
            let Some(s) = self.shared_session(hub) else {
                drop(req);
                continue;
            };
            let payload = match &req.op {
                Op::Read => mcp::excerpt(&s.screen_lines()).trim_end().to_string(),
                Op::Diagnostic(_) | Op::Command(_) => req.op.command().unwrap_or_default().to_string(),
                Op::Status => continue,
            };
            // approved for all future requests of this kind (the menu turns it off again)
            let read = req.op == Op::Read;
            if if read { self.auto.reads } else { self.auto.commands } {
                let actions = self.state.lock().as_ref().is_some_and(|st| st.actions);
                let result = if read {
                    hub.set_status(&format!("MCP: shared a screen excerpt of {} (auto-approved)", s.name()));
                    Ok(if payload.is_empty() { "(empty screen)".to_string() } else { payload })
                } else if actions {
                    s.send(&format!("{payload}\r"));
                    hub.set_status(&format!("MCP: sent \"{payload}\" to {} (auto-approved)", s.name()));
                    Ok("Command sent. Request output separately to review the result.".to_string())
                } else {
                    Err("Sharing is read-only".to_string())
                };
                let _ = req.reply.send(result);
                continue;
            }
            if self.prompt.is_some() {
                let _ = req.reply.send(Err("Another request is awaiting approval".into()));
                continue;
            }
            self.prompt = Some(Prompt { op: req.op, payload, session_id: s.id, name: s.name(), reply: req.reply, alive: req.alive });
        }
        // the client gave up (cancelled or timed out): the question is moot
        if self.prompt.as_ref().is_some_and(|p| !p.alive.load(Ordering::SeqCst)) {
            self.prompt = None;
        }
        self.prompt_window(ctx, hub);
        self.setup_window(ctx);
    }

    fn prompt_window(&mut self, ctx: &egui::Context, hub: &Hub) {
        let Some(p) = &self.prompt else { return };
        let read = p.op == Op::Read;
        // (allow, always)
        let mut answer: Option<(bool, bool)> = None;
        egui::Window::new("MMTE \u{00B7} Local MCP request").collapsible(false).resizable(true).default_width(460.0).anchor(egui::Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
            if read {
                ui.label(format!("Share this excerpt from {} with the requesting MCP client?\nReview Details before allowing.", p.name));
                egui::CollapsingHeader::new("Details").default_open(false).show(ui, |ui| {
                    egui::ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                        let shown = if p.payload.is_empty() { "(empty screen)" } else { p.payload.as_str() };
                        ui.label(RichText::new(shown).monospace().size(12.0));
                    });
                });
            } else {
                ui.label(format!("Send this command and Enter to {}?\n\n{}\n\nApprove only at an idle POSIX shell prompt.", p.name, p.payload));
            }
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                if ui.add(theme::accent_button(if read { "Share excerpt" } else { "Send command" })).clicked() {
                    answer = Some((true, false));
                }
                if ui
                    .button(if read { "Always share excerpts" } else { "Always allow commands" })
                    .on_hover_text("Approve this and all future requests of this kind. Turn it off in AI > MCP Sharing.")
                    .clicked()
                {
                    answer = Some((true, true));
                }
                if ui.button("Cancel").clicked() {
                    answer = Some((false, false));
                }
            });
        });
        match answer {
            Some((true, true)) => self.approve_always(hub),
            Some((allow, _)) => self.decide(hub, allow),
            None => {}
        }
    }

    /// A request is waiting for the operator.
    #[allow(dead_code)]
    pub fn pending(&self) -> bool {
        self.prompt.is_some()
    }

    /// "Always …": approve the pending request and all later ones of its kind.
    pub fn approve_always(&mut self, hub: &Hub) {
        let Some(read) = self.prompt.as_ref().map(|p| p.op == Op::Read) else { return };
        let mut auto = self.auto;
        if read {
            auto.reads = true;
        } else {
            auto.commands = true;
        }
        self.set_auto(auto);
        self.decide(hub, true);
    }

    /// Answer the pending request (the prompt's buttons).
    pub fn decide(&mut self, hub: &Hub, allow: bool) {
        let Some(p) = self.prompt.take() else { return };
        let target = self.shared_session(hub).filter(|s| s.id == p.session_id);
        let result = match (allow, target) {
            (true, Some(s)) => match p.op {
                Op::Read => Ok(if p.payload.is_empty() { "(empty screen)".to_string() } else { p.payload }),
                Op::Diagnostic(_) | Op::Command(_) if self.state.lock().as_ref().is_some_and(|st| st.actions) => {
                    s.send(&format!("{}\r", p.payload));
                    Ok("Command sent. Request output separately to review the result.".to_string())
                }
                _ => Err("Request denied or sharing stopped".to_string()),
            },
            _ => Err("Request denied or sharing stopped".to_string()),
        };
        let _ = p.reply.send(result);
    }

    fn setup_window(&mut self, ctx: &egui::Context) {
        if !self.setup_open {
            return;
        }
        let sections = mcp::setup_sections(&mcp::current_exe(), cfg!(windows));
        let mut open = true;
        egui::Window::new("MCP \u{00B7} One-time AI client setup").open(&mut open).default_size([640.0, 320.0]).show(ctx, |ui| {
            ui.label("Register MMTE with your AI client once. For JSON, merge the mmte entry into the existing settings. Reload the client and ask it to use mmte_status. MCP: ON means sharing is enabled, not that a client is connected.");
            ui.add_space(6.0);
            ui.horizontal_wrapped(|ui| {
                for (i, (name, _)) in sections.iter().enumerate() {
                    if ui.selectable_label(self.setup_tab == i, *name).clicked() {
                        self.setup_tab = i;
                    }
                }
            });
            ui.separator();
            let tab = self.setup_tab.min(sections.len() - 1);
            let mut text = sections[tab].1.clone();
            egui::ScrollArea::vertical().max_height(200.0).show(ui, |ui| {
                ui.add(egui::TextEdit::multiline(&mut text).code_editor().desired_width(f32::INFINITY).interactive(true));
            });
            if ui.add(theme::accent_button("Copy selected tab")).clicked() {
                ctx.copy_text(sections[tab].1.clone());
            }
        });
        self.setup_open = open;
    }
}

impl Default for McpSharing {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for McpSharing {
    fn drop(&mut self) {
        self.stop();
    }
}
