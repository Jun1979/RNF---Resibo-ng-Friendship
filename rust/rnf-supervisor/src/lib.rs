//! Keeps a program running: starts it, restarts it when it exits or stops answering.
//!
//! This is the Rust port of `app/supervisor.py`. It behaves the same, so the booth (`watchdog.py`)
//! and `run_windows.bat` need no change except which program they start:
//!
//! ```text
//! rnf-supervisor --data DATA_DIR --health-port 8765 -- python run_windows.py
//! ```
//!
//! * child exits with code 0          -> the owner closed it on purpose: the supervisor stops too
//! * child exits with code 75         -> the owner asked for a restart in Admin: start again at once
//! * child exits any other way        -> start again after 1, 2, 4 ... 30 s (a crash loop waits 60 s)
//! * child stops answering /api/health -> kill it and start again
//! * Ctrl+C / terminate               -> stop the child, then stop
//!
//! The child gets `RNF_SUPERVISED=1` and, after the first restart, `RNF_RESTARTED=1`.
//! The log is `DATA_DIR/watchdog.log`, same line format as the Python version
//! (`2026-12-10 14:20:11<TAB>kind<TAB>text`), so the Admin Watchdog card reads it unchanged.
//!
//! Nothing here reads or stores customer data. UNVERIFIED on real Windows and on the real mini PC.

use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

/// The booth stopped answering; a supervisor starts it again.
pub const EXIT_HUNG: i32 = 70;
/// The owner pressed "Restart the booth software" in Admin.
pub const EXIT_ASKED: i32 = 75;
pub const LOG_NAME: &str = "watchdog.log";
/// Bytes. The older half is kept in `watchdog.log.old`.
pub const LOG_MAX: u64 = 100_000;

/// 1, 2, 4, 8 ... seconds times `base`, never more than `cap`.
pub fn backoff_delay(restarts_in_a_row: u32, base: f64, cap: f64) -> f64 {
    let exp = restarts_in_a_row.saturating_sub(1).min(30) as i32;
    (base * 2f64.powi(exp)).min(cap)
}

// ------------------------------------------------------------------------------------------- journal

/// Plain text log of watchdog events. Several programs may append (the booth and this supervisor).
pub struct Journal {
    path: PathBuf,
    clock: Box<dyn Fn() -> String + Send + Sync>,
}

/// One line read back from the log.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entry {
    pub at: String,
    pub kind: String,
    pub text: String,
}

impl Journal {
    pub fn new(data_dir: &Path) -> Self {
        Self::with_clock(data_dir, || chrono::Local::now().format("%Y-%m-%d %H:%M:%S").to_string())
    }

    pub fn with_clock(data_dir: &Path, clock: impl Fn() -> String + Send + Sync + 'static) -> Self {
        Journal { path: data_dir.join(LOG_NAME), clock: Box::new(clock) }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Never fails: a full or read-only disk must not stop the booth.
    pub fn add(&self, kind: &str, text: &str) {
        let flat: String = text.split_whitespace().collect::<Vec<_>>().join(" ");
        let short: String = flat.chars().take(200).collect();
        let line = format!("{}\t{}\t{}\n", (self.clock)(), kind, short);
        if let Some(dir) = self.path.parent() {
            let _ = fs::create_dir_all(dir);
        }
        if let Ok(meta) = fs::metadata(&self.path) {
            if meta.len() > LOG_MAX {
                let mut old = self.path.clone().into_os_string();
                old.push(".old");
                let _ = fs::rename(&self.path, PathBuf::from(old));
            }
        }
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&self.path) {
            let _ = f.write_all(line.as_bytes());
        }
    }

    /// The last `n` lines, newest first.
    pub fn recent(&self, n: usize) -> Vec<Entry> {
        let Ok(text) = fs::read_to_string(&self.path) else { return Vec::new() };
        let mut out: Vec<Entry> = text
            .lines()
            .filter_map(|ln| {
                let mut p = ln.splitn(3, '\t');
                Some(Entry { at: p.next()?.to_string(), kind: p.next()?.to_string(), text: p.next()?.to_string() })
            })
            .collect();
        let keep = out.len().saturating_sub(n);
        out.drain(..keep);
        out.reverse();
        out
    }
}

// ------------------------------------------------------------------------------------------- health probe

/// Ask the booth's own web server if it is alive: `GET /api/health` on 127.0.0.1 must answer 200.
/// Plain std sockets, no HTTP library. A refused or timed out connection or any other status is "not alive".
pub fn http_probe(port: u16, timeout: Duration) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut s) = TcpStream::connect_timeout(&addr, timeout) else { return false };
    let _ = s.set_read_timeout(Some(timeout));
    let _ = s.set_write_timeout(Some(timeout));
    // The booth only answers a Host header of exactly `127.0.0.1:PORT` (its guard against DNS rebinding;
    // a bare `127.0.0.1` gets 403). Found by running this against the real booth.
    let req = format!("GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: rnf-supervisor\r\nConnection: close\r\n\r\n");
    if s.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 16];
    let mut got = 0;
    while got < 12 {
        match s.read(&mut buf[got..]) {
            Ok(0) => break,
            Ok(n) => got += n,
            Err(_) => return false,
        }
    }
    let head = &buf[..got];
    head.starts_with(b"HTTP/1.1 200") || head.starts_with(b"HTTP/1.0 200")
}

// ------------------------------------------------------------------------------------------- supervisor

#[derive(Debug, Clone)]
pub struct Config {
    pub cmd: Vec<String>,
    pub data_dir: PathBuf,
    pub health_port: Option<u16>,
    /// Seconds after a start before the health check is judged.
    pub grace: f64,
    /// Seconds between checks.
    pub interval: f64,
    /// Silent checks in a row before the child is killed.
    pub max_fail: u32,
    /// A run longer than this counts as "it worked".
    pub healthy_after: f64,
    pub loop_window: f64,
    pub loop_max: usize,
    pub loop_delay: f64,
    pub backoff_base: f64,
    pub backoff_cap: f64,
    /// Seconds a child gets to leave after the polite stop before it is killed.
    pub kill_grace: f64,
    /// Windows: start the child without a console window.
    pub no_console: bool,
}

impl Config {
    pub fn new(cmd: Vec<String>, data_dir: PathBuf) -> Self {
        Config {
            cmd,
            data_dir,
            health_port: None,
            grace: 90.0,
            interval: 5.0,
            max_fail: 5,
            healthy_after: 60.0,
            loop_window: 300.0,
            loop_max: 6,
            loop_delay: 60.0,
            backoff_base: 1.0,
            backoff_cap: 30.0,
            kill_grace: 8.0,
            no_console: false,
        }
    }
}

enum Outcome {
    Stop,
    Exit(i32),
    Hung,
}

pub struct Supervisor {
    cfg: Config,
    journal: Journal,
    /// A plain flag: a signal handler must only set a flag, never take a lock.
    stopping: Arc<AtomicBool>,
    restarts: u32,
}

fn code_of(st: ExitStatus) -> i32 {
    if let Some(c) = st.code() {
        return c;
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(sig) = st.signal() {
            return -sig; // same as Python: killed by signal 9 shows as -9
        }
    }
    -1
}

impl Supervisor {
    pub fn new(cfg: Config) -> Self {
        let journal = Journal::new(&cfg.data_dir);
        Supervisor { cfg, journal, stopping: Arc::new(AtomicBool::new(false)), restarts: 0 }
    }

    /// The flag that tells the supervisor to stop (give it to the signal handler).
    pub fn stop_flag(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.stopping)
    }

    pub fn journal(&self) -> &Journal {
        &self.journal
    }

    pub fn restarts(&self) -> u32 {
        self.restarts
    }

    fn is_stopping(&self) -> bool {
        self.stopping.load(Ordering::SeqCst)
    }

    /// Sleep, but wake up within 0.2 s when told to stop.
    fn wait(&self, seconds: f64) {
        let end = Instant::now() + Duration::from_secs_f64(seconds.max(0.0));
        while !self.is_stopping() {
            let now = Instant::now();
            if now >= end {
                return;
            }
            thread::sleep((end - now).min(Duration::from_millis(200)));
        }
    }

    fn start(&self) -> std::io::Result<Child> {
        let mut c = Command::new(&self.cfg.cmd[0]);
        c.args(&self.cfg.cmd[1..]);
        c.env("RNF_SUPERVISED", "1");
        c.env("RNF_RESTARTED", if self.restarts > 0 { "1" } else { "0" });
        #[cfg(windows)]
        if self.cfg.no_console {
            use std::os::windows::process::CommandExt;
            c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        c.spawn()
    }

    /// Polite stop first (SIGTERM on Linux), then a hard kill when it does not leave in time.
    fn kill(&self, child: &mut Child) {
        #[cfg(unix)]
        {
            // SAFETY: plain signal to a child process we own.
            unsafe {
                libc::kill(child.id() as libc::pid_t, libc::SIGTERM);
            }
            let end = Instant::now() + Duration::from_secs_f64(self.cfg.kill_grace);
            while Instant::now() < end {
                if matches!(child.try_wait(), Ok(Some(_))) {
                    return;
                }
                thread::sleep(Duration::from_millis(50));
            }
        }
        let _ = child.kill();
        let _ = child.wait();
    }

    /// Wait until the child exits, stops answering, or we are told to stop.
    fn watch(&self, child: &mut Child, t0: Instant) -> Outcome {
        let mut fails = 0u32;
        loop {
            if self.is_stopping() {
                self.kill(child);
                return Outcome::Stop;
            }
            match child.try_wait() {
                Ok(Some(st)) => return Outcome::Exit(code_of(st)),
                Ok(None) => {}
                Err(_) => return Outcome::Exit(-1),
            }
            self.wait(self.cfg.interval);
            if self.is_stopping() {
                continue;
            }
            if let Some(port) = self.cfg.health_port {
                if t0.elapsed().as_secs_f64() > self.cfg.grace && matches!(child.try_wait(), Ok(None)) {
                    if http_probe(port, Duration::from_secs(3)) {
                        fails = 0;
                    } else {
                        fails += 1;
                        if fails >= self.cfg.max_fail {
                            self.kill(child);
                            return Outcome::Hung;
                        }
                    }
                }
            }
        }
    }

    /// Runs until the booth is closed on purpose or the supervisor is told to stop. Returns the exit code.
    pub fn run(&mut self) -> i32 {
        let first = Path::new(&self.cfg.cmd[0]).file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let mut shown = vec![first];
        shown.extend(self.cfg.cmd[1..].iter().cloned());
        self.journal.add("supervisor_start", &shown.join(" ").chars().take(120).collect::<String>());

        let mut in_row: u32 = 0;
        let mut starts: Vec<Instant> = Vec::new();
        while !self.is_stopping() {
            let t0 = Instant::now();
            let mut child = match self.start() {
                Ok(c) => c,
                Err(e) => {
                    self.journal.add("cannot_start", &e.to_string());
                    in_row += 1;
                    self.wait(backoff_delay(in_row, self.cfg.backoff_base, self.cfg.backoff_cap));
                    continue;
                }
            };
            let outcome = self.watch(&mut child, t0);
            let ran = t0.elapsed().as_secs_f64();
            let code = match outcome {
                Outcome::Stop => {
                    self.journal.add("supervisor_stop", "stopped by the owner");
                    return 0;
                }
                Outcome::Exit(0) => {
                    self.journal.add("closed", "the booth was closed on purpose; supervisor stops");
                    return 0;
                }
                Outcome::Exit(c) => Some(c),
                Outcome::Hung => None,
            };
            self.restarts += 1;
            if code == Some(EXIT_ASKED) {
                self.journal.add("restart_asked", "restarting because the owner asked for it");
                in_row = 0;
                continue;
            }
            if ran >= self.cfg.healthy_after {
                in_row = 0;
            }
            in_row += 1;
            starts.retain(|t| t0.duration_since(*t).as_secs_f64() < self.cfg.loop_window);
            starts.push(t0);
            let mut delay = backoff_delay(in_row, self.cfg.backoff_base, self.cfg.backoff_cap);
            match code {
                None => self.journal.add("hung", "the booth stopped answering; killed it and restarting"),
                Some(c) => {
                    let kind = if c == EXIT_HUNG { "hung" } else { "crash" };
                    self.journal.add(
                        kind,
                        &format!("the booth exited with code {} after {} s; restarting in {} s", c, ran as u64, delay as u64),
                    );
                }
            }
            if starts.len() >= self.cfg.loop_max {
                delay = self.cfg.loop_delay;
                self.journal.add(
                    "crash_loop",
                    &format!("{} restarts within {} s; waiting {} s", starts.len(), self.cfg.loop_window as u64, delay as u64),
                );
            }
            self.wait(delay);
        }
        0
    }
}
