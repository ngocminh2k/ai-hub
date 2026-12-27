//! "Chạy cùng máy tính": the entry that starts the app when the user logs in.

use std::path::{Path, PathBuf};

use tauri::AppHandle;
use tauri_plugin_autostart::ManagerExt;

use crate::config::{Options, Shipped};

#[derive(Clone)]
pub struct Autostart {
    app: AppHandle,
    double: Option<PathBuf>, // for tests: on while this file is there
    own_state: bool,         // another profile than the user's: the entry is not for it, and is left alone
    taken: PathBuf,          // there while the entry was made for an old hub that may still be given back
}

impl Autostart {
    pub fn new(app: &AppHandle, options: &Options, shipped: &Shipped, data: &Path) -> Self {
        let double = shipped.autostart.clone();
        Self { app: app.clone(), double, own_state: options.state.is_some(), taken: data.join("autostart-taken") }
    }

    pub fn is_on(&self) -> bool {
        match &self.double {
            Some(file) => file.exists(),
            None => !self.own_state && self.app.autolaunch().is_enabled().unwrap_or(false),
        }
    }

    /// Returns whether it is so now.
    pub fn set(&self, on: bool) -> bool {
        if self.is_on() != on {
            let _ = match &self.double {
                Some(file) if on => std::fs::write(file, "").is_ok(),
                Some(file) => std::fs::remove_file(file).is_ok(),
                None if self.own_state => false,
                None if on => self.app.autolaunch().enable().is_ok(),
                None => self.app.autolaunch().disable().is_ok(),
            };
        }
        self.is_on() == on
    }

    /// On, before the tasks of an old hub are switched off: they started with the PC, and after a power cut half-way
    /// the app has to come back to undo it.
    pub fn take(&self) -> bool {
        self.is_on() || (std::fs::write(&self.taken, "").is_ok() && self.set(true)) || {
            self.undo();
            false
        }
    }

    pub fn keep(&self) {
        let _ = std::fs::remove_file(&self.taken);
    }

    /// As it was before `take`.
    pub fn undo(&self) {
        if self.taken.exists() && self.set(false) {
            self.keep();
        }
    }
}
