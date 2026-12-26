//! `logs/<id>.log`: a new file at 10 MiB, three old ones kept. A log that cannot be written never stops the hub.

use std::fs::{rename, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const LIMIT: u64 = 10 << 20;
const OLD: u32 = 3;

pub struct Log {
    path: PathBuf,
    file: Option<File>,
    size: u64,
    limit: u64,
}

impl Log {
    pub fn new(folder: &Path, id: &str) -> Self {
        Self { path: folder.join(format!("{id}.log")), file: None, size: 0, limit: LIMIT }
    }

    /// A line of the process, as it is.
    pub fn line(&mut self, line: &[u8]) {
        if self.size + line.len() as u64 >= self.limit {
            self.file = None; // Windows does not rename an open file
            for n in (0..OLD).rev() {
                let _ = rename(self.old(n), self.old(n + 1));
            }
        }
        if self.file.is_none() {
            let _ = self.path.parent().map(std::fs::create_dir_all);
            self.file = OpenOptions::new().create(true).append(true).open(&self.path).ok();
            self.size = self.file.as_ref().and_then(|f| f.metadata().ok()).map_or(0, |m| m.len());
        }
        if let Some(file) = &mut self.file {
            if file.write_all(&[line, b"\n"].concat()).is_ok() {
                self.size += line.len() as u64 + 1;
            }
        }
    }

    /// A line of the app itself, with the time.
    pub fn note(&mut self, text: &str) {
        let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
        self.line(format!("[{}] {text}", utc(seconds)).as_bytes());
    }

    fn old(&self, n: u32) -> PathBuf {
        if n == 0 {
            return self.path.clone();
        }
        self.path.with_extension(format!("log.{n}"))
    }
}

/// Unix time as text; the date is Howard Hinnant's `civil_from_days`.
fn utc(seconds: u64) -> String {
    let (days, s) = (seconds / 86400 + 719_468, seconds % 86400);
    let (era, doe) = (days / 146_097, days % 146_097);
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = era * 400 + yoe + u64::from(month <= 2);
    let day = doy - (153 * mp + 2) / 5 + 1;
    format!("{year}-{month:02}-{day:02} {:02}:{:02}:{:02}Z", s / 3600, s / 60 % 60, s % 60)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotates_and_keeps_three() {
        let folder = std::env::temp_dir().join(format!("aihub log {}", std::process::id()));
        let mut log = Log { limit: 100, ..Log::new(&folder, "x") };
        for n in 0..60 {
            log.line(format!("line {n:04}").as_bytes()); // 10 bytes each
        }
        let mut files: Vec<_> = std::fs::read_dir(&folder).unwrap().map(|f| f.unwrap()).collect();
        files.sort_by_key(|f| f.file_name());
        let names: Vec<_> = files.iter().map(|f| f.file_name().into_string().unwrap()).collect();
        assert_eq!(names, ["x.log", "x.log.1", "x.log.2", "x.log.3"]);
        assert!(files.iter().all(|f| f.metadata().unwrap().len() <= 100));
        assert!(std::fs::read_to_string(folder.join("x.log")).unwrap().ends_with("line 0059\n"));
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn dates() {
        assert_eq!(utc(0), "1970-01-01 00:00:00Z");
        assert_eq!(utc(951_827_696), "2000-02-29 12:34:56Z");
        assert_eq!(utc(1_798_329_600), "2026-12-27 00:00:00Z");
    }
}
