//! Tests with REAL child processes (sh), a real local health server and real signals.
//! Mirrors the supervisor tests in app/test_watchdog.py. Linux/Mac only (they use `sh`).
#![cfg(unix)]

use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use rnf_supervisor::{backoff_delay, http_probe, Config, Journal, Supervisor, EXIT_ASKED, LOG_MAX};

fn tmp(name: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("rnf-sup-{}-{}", std::process::id(), name));
    let _ = fs::remove_dir_all(&d);
    fs::create_dir_all(&d).unwrap();
    d
}

fn sh(script: &str) -> Vec<String> {
    vec!["sh".into(), "-c".into(), script.into()]
}

/// Fast timings so tests take a second, not minutes.
fn fast(cmd: Vec<String>, dir: &Path) -> Config {
    let mut c = Config::new(cmd, dir.to_path_buf());
    c.interval = 0.05;
    c.backoff_base = 0.02;
    c.kill_grace = 1.0;
    c
}

fn kinds(dir: &Path) -> Vec<String> {
    let mut k: Vec<String> = Journal::new(dir).recent(500).into_iter().map(|e| e.kind).collect();
    k.reverse(); // oldest first
    k
}

fn alive(pid: i32) -> bool {
    unsafe { libc::kill(pid, 0) == 0 }
}

/// A fake booth health endpoint. `status` can be changed while it runs.
struct Health {
    port: u16,
    status: Arc<AtomicUsize>,
    hits: Arc<AtomicUsize>,
    stop: Arc<AtomicBool>,
}

impl Health {
    fn start(status: usize) -> Health {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        l.set_nonblocking(true).unwrap();
        let port = l.local_addr().unwrap().port();
        let (st, hits, stop) = (Arc::new(AtomicUsize::new(status)), Arc::new(AtomicUsize::new(0)), Arc::new(AtomicBool::new(false)));
        let (st2, hits2, stop2) = (st.clone(), hits.clone(), stop.clone());
        thread::spawn(move || {
            while !stop2.load(Ordering::SeqCst) {
                match l.accept() {
                    Ok((mut s, _)) => {
                        let _ = s.set_nonblocking(false);
                        let _ = s.set_read_timeout(Some(Duration::from_millis(500)));
                        let mut buf = [0u8; 512];
                        let n = s.read(&mut buf).unwrap_or(0);
                        let req = std::str::from_utf8(&buf[..n]).unwrap_or("");
                        if req.starts_with("GET /api/health ") {
                            hits2.fetch_add(1, Ordering::SeqCst);
                            // like the real booth: only `Host: 127.0.0.1:PORT` is allowed, anything else is 403
                            let host_ok = req.lines().any(|l| l == format!("Host: 127.0.0.1:{port}"));
                            let code = if host_ok { st2.load(Ordering::SeqCst) } else { 403 };
                            let _ = write!(s, "HTTP/1.1 {code} X\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok");
                        }
                    }
                    Err(_) => thread::sleep(Duration::from_millis(10)),
                }
            }
        });
        Health { port, status: st, hits, stop }
    }
}

impl Drop for Health {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
    }
}

fn wait_for(what: &str, secs: f64, mut f: impl FnMut() -> bool) {
    let end = Instant::now() + Duration::from_secs_f64(secs);
    while Instant::now() < end {
        if f() {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    panic!("timed out waiting for: {what}");
}

// ------------------------------------------------------------------------------------- small pieces

#[test]
fn backoff_is_1_2_4_8_and_never_more_than_30() {
    let v: Vec<f64> = (1..=8).map(|n| backoff_delay(n, 1.0, 30.0)).collect();
    assert_eq!(v, vec![1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]);
    assert_eq!(backoff_delay(0, 1.0, 30.0), 1.0);
    assert_eq!(backoff_delay(u32::MAX, 1.0, 30.0), 30.0); // no overflow
}

#[test]
fn journal_line_format_flattens_text_and_cuts_at_200() {
    let d = tmp("journal");
    let j = Journal::with_clock(&d, || "2026-12-10 14:20:11".into());
    j.add("crash", "line one\n  line\ttwo   end");
    j.add("long", &"x".repeat(500));
    let raw = fs::read_to_string(j.path()).unwrap();
    let first = raw.lines().next().unwrap();
    assert_eq!(first, "2026-12-10 14:20:11\tcrash\tline one line two end");
    assert_eq!(raw.lines().nth(1).unwrap().split('\t').nth(2).unwrap().len(), 200);
    let recent = j.recent(5);
    assert_eq!(recent[0].kind, "long"); // newest first
    assert_eq!(recent[1].at, "2026-12-10 14:20:11");
}

#[test]
fn journal_rotates_when_it_gets_big_and_keeps_the_old_half() {
    let d = tmp("rotate");
    let j = Journal::with_clock(&d, || "2026-12-10 14:20:11".into());
    let line = "y".repeat(190);
    for _ in 0..(LOG_MAX / 190 + 20) {
        j.add("k", &line);
    }
    assert!(d.join("watchdog.log.old").exists());
    assert!(fs::metadata(j.path()).unwrap().len() < LOG_MAX + 400);
}

#[test]
fn journal_never_raises_on_an_unwritable_place() {
    let j = Journal::with_clock(Path::new("/proc/definitely/not/here"), || "t".into());
    j.add("k", "must not panic");
    assert!(j.recent(3).is_empty());
}

#[test]
fn http_probe_says_yes_only_for_200() {
    let h = Health::start(200);
    assert!(http_probe(h.port, Duration::from_secs(2)));
    h.status.store(503, Ordering::SeqCst);
    assert!(!http_probe(h.port, Duration::from_secs(2)));
    h.status.store(404, Ordering::SeqCst);
    assert!(!http_probe(h.port, Duration::from_secs(2)));
    // nothing listens: refused
    let free = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    assert!(!http_probe(free, Duration::from_secs(1)));
}

#[test]
fn http_probe_gives_up_on_a_server_that_accepts_but_never_answers() {
    let l = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = l.local_addr().unwrap().port();
    let t0 = Instant::now();
    assert!(!http_probe(port, Duration::from_millis(300)));
    assert!(t0.elapsed() < Duration::from_secs(2));
    drop(l);
}

// ------------------------------------------------------------------------------------- the supervisor

#[test]
fn restarts_a_crashed_child_and_stops_when_it_is_closed_on_purpose() {
    let d = tmp("crash");
    let counter = d.join("count");
    // crash twice (code 3), then exit 0 = closed on purpose
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; if [ $n -lt 3 ]; then exit 3; fi; exit 0",
        c = counter.display()
    );
    let mut sup = Supervisor::new(fast(sh(&script), &d));
    assert_eq!(sup.run(), 0);
    assert_eq!(fs::read_to_string(&counter).unwrap().trim(), "3");
    assert_eq!(sup.restarts(), 2);
    let k = kinds(&d);
    assert_eq!(k, vec!["supervisor_start", "crash", "crash", "closed"]);
    let crash = Journal::new(&d).recent(10).into_iter().find(|e| e.kind == "crash").unwrap();
    assert!(crash.text.contains("exited with code 3"), "{}", crash.text);
}

#[test]
fn exit_code_75_restarts_at_once_without_waiting() {
    let d = tmp("asked");
    let counter = d.join("count");
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; if [ $n -lt 2 ]; then exit {a}; fi; exit 0",
        c = counter.display(),
        a = EXIT_ASKED
    );
    let mut cfg = fast(sh(&script), &d);
    cfg.backoff_base = 10.0; // a normal crash would wait 10 s; 75 must not wait at all
    let t0 = Instant::now();
    let mut sup = Supervisor::new(cfg);
    assert_eq!(sup.run(), 0);
    assert!(t0.elapsed() < Duration::from_secs(3), "waited {:?}", t0.elapsed());
    assert_eq!(kinds(&d), vec!["supervisor_start", "restart_asked", "closed"]);
}

#[test]
fn exit_code_70_is_logged_as_hung() {
    let d = tmp("hung70");
    let counter = d.join("count");
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; if [ $n -lt 2 ]; then exit 70; fi; exit 0",
        c = counter.display()
    );
    let mut sup = Supervisor::new(fast(sh(&script), &d));
    assert_eq!(sup.run(), 0);
    assert_eq!(kinds(&d), vec!["supervisor_start", "hung", "closed"]);
}

#[test]
fn a_child_killed_by_a_signal_is_restarted_and_logged_with_a_negative_code() {
    let d = tmp("sigkill");
    let counter = d.join("count");
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; if [ $n -lt 2 ]; then kill -9 $$; fi; exit 0",
        c = counter.display()
    );
    let mut sup = Supervisor::new(fast(sh(&script), &d));
    assert_eq!(sup.run(), 0);
    let crash = Journal::new(&d).recent(10).into_iter().find(|e| e.kind == "crash").unwrap();
    assert!(crash.text.contains("exited with code -9"), "{}", crash.text);
}

#[test]
fn the_child_gets_rnf_supervised_and_rnf_restarted_only_after_a_restart() {
    let d = tmp("env");
    let out = d.join("env.txt");
    let counter = d.join("count");
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; echo \"$RNF_SUPERVISED $RNF_RESTARTED\" >> {o}; if [ $n -lt 2 ]; then exit 1; fi; exit 0",
        c = counter.display(),
        o = out.display()
    );
    let mut sup = Supervisor::new(fast(sh(&script), &d));
    assert_eq!(sup.run(), 0);
    assert_eq!(fs::read_to_string(&out).unwrap(), "1 0\n1 1\n");
}

#[test]
fn kills_a_child_that_stops_answering_and_starts_it_again() {
    let d = tmp("nohealth");
    let pidfile = d.join("pid");
    let free = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port(); // nothing answers there
    let script = format!("echo $$ > {p}; exec sleep 30", p = pidfile.display());
    let mut cfg = fast(sh(&script), &d);
    cfg.health_port = Some(free);
    cfg.grace = 0.1;
    cfg.max_fail = 3;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let dd = d.clone();
    let watcher = thread::spawn(move || {
        wait_for("hung entry", 20.0, || kinds(&dd).iter().filter(|k| *k == "hung").count() >= 1);
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    watcher.join().unwrap();
    let k = kinds(&d);
    assert!(k.contains(&"hung".to_string()), "{k:?}");
    assert!(sup.restarts() >= 1);
    // after the stop flag, the second sleep is gone as well
    thread::sleep(Duration::from_millis(100));
    let pid: i32 = fs::read_to_string(&pidfile).unwrap().trim().parse().unwrap();
    assert!(!alive(pid), "no child may be left running");
}

#[test]
fn a_healthy_child_is_left_alone_and_a_503_counts_as_silent() {
    let d = tmp("health");
    let h = Health::start(200);
    let mut cfg = fast(sh("exec sleep 30"), &d);
    cfg.health_port = Some(h.port);
    cfg.grace = 0.1;
    cfg.max_fail = 3;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let hits = h.hits.clone();
    let status = h.status.clone();
    let dd = d.clone();
    let t = thread::spawn(move || {
        wait_for("5 health checks", 20.0, || hits.load(Ordering::SeqCst) >= 5);
        assert!(!kinds(&dd).contains(&"hung".to_string()), "a healthy booth must not be killed");
        status.store(503, Ordering::SeqCst); // now it "freezes"
        wait_for("hung entry", 20.0, || kinds(&dd).contains(&"hung".to_string()));
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
}

#[test]
fn one_good_answer_resets_the_count_of_silent_checks() {
    let d = tmp("flaky");
    let h = Health::start(503);
    let mut cfg = fast(sh("exec sleep 30"), &d);
    cfg.health_port = Some(h.port);
    cfg.grace = 0.05;
    cfg.max_fail = 4;
    cfg.interval = 0.1;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let status = h.status.clone();
    let dd = d.clone();
    let t = thread::spawn(move || {
        // flip 503 -> 200 -> 503 faster than 4 silent checks in a row can happen
        for _ in 0..8 {
            status.store(503, Ordering::SeqCst);
            thread::sleep(Duration::from_millis(220));
            status.store(200, Ordering::SeqCst);
            thread::sleep(Duration::from_millis(150));
        }
        assert!(!kinds(&dd).contains(&"hung".to_string()), "{:?}", kinds(&dd));
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
}

#[test]
fn waits_for_the_grace_period_before_judging() {
    let d = tmp("grace");
    let free = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let mut cfg = fast(sh("exec sleep 30"), &d);
    cfg.health_port = Some(free);
    cfg.grace = 30.0; // booth is still starting up
    cfg.max_fail = 1;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let t = thread::spawn(move || {
        thread::sleep(Duration::from_millis(800));
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
    assert_eq!(kinds(&d), vec!["supervisor_start", "supervisor_stop"]);
}

#[test]
fn stopping_the_supervisor_stops_the_child_too() {
    let d = tmp("stop");
    let pidfile = d.join("pid");
    let script = format!("echo $$ > {p}; exec sleep 30", p = pidfile.display());
    let mut sup = Supervisor::new(fast(sh(&script), &d));
    let stop = sup.stop_flag();
    let pf = pidfile.clone();
    let t = thread::spawn(move || {
        wait_for("child started", 5.0, || pf.exists() && !fs::read_to_string(&pf).unwrap().trim().is_empty());
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
    let pid: i32 = fs::read_to_string(&pidfile).unwrap().trim().parse().unwrap();
    assert!(!alive(pid), "the child must be gone");
    assert_eq!(kinds(&d).last().unwrap(), "supervisor_stop");
}

#[test]
fn a_child_that_ignores_the_polite_stop_is_killed_hard() {
    let d = tmp("stubborn");
    let pidfile = d.join("pid");
    let script = format!("trap '' TERM; echo $$ > {p}; while true; do sleep 0.1; done", p = pidfile.display());
    let mut cfg = fast(sh(&script), &d);
    cfg.kill_grace = 0.4;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let pf = pidfile.clone();
    let t = thread::spawn(move || {
        wait_for("child started", 5.0, || pf.exists() && !fs::read_to_string(&pf).unwrap().trim().is_empty());
        thread::sleep(Duration::from_millis(200));
        stop.store(true, Ordering::SeqCst);
    });
    let t0 = Instant::now();
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
    assert!(t0.elapsed() < Duration::from_secs(5));
    let pid: i32 = fs::read_to_string(&pidfile).unwrap().trim().parse().unwrap();
    thread::sleep(Duration::from_millis(100));
    assert!(!alive(pid), "the supervisor must have killed and reaped the stubborn child");
}

#[test]
fn waits_longer_when_the_booth_crashes_again_and_again_and_flags_a_crash_loop() {
    let d = tmp("loop");
    let mut cfg = fast(sh("exit 1"), &d);
    cfg.loop_max = 3;
    cfg.loop_delay = 0.3;
    cfg.backoff_base = 0.01;
    let mut sup = Supervisor::new(cfg);
    let stop = sup.stop_flag();
    let dd = d.clone();
    let t = thread::spawn(move || {
        wait_for("crash_loop", 10.0, || kinds(&dd).contains(&"crash_loop".to_string()));
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
    let e = Journal::new(&d).recent(50).into_iter().find(|e| e.kind == "crash_loop").unwrap();
    assert!(e.text.contains("waiting 0 s") || e.text.contains("restarts within"), "{}", e.text);
}

#[test]
fn survives_a_program_that_cannot_start() {
    let d = tmp("nostart");
    let mut sup = Supervisor::new(fast(vec!["/no/such/program-xyz".into()], &d));
    let stop = sup.stop_flag();
    let dd = d.clone();
    let t = thread::spawn(move || {
        wait_for("3 cannot_start", 10.0, || kinds(&dd).iter().filter(|k| *k == "cannot_start").count() >= 3);
        stop.store(true, Ordering::SeqCst);
    });
    assert_eq!(sup.run(), 0);
    t.join().unwrap();
}

#[test]
fn a_long_good_run_resets_the_backoff() {
    let d = tmp("reset");
    let counter = d.join("count");
    // runs 1 and 2 crash at once (waits 0.5 s, then 1 s); run 3 works for 0.3 s (longer than healthy_after)
    // and then crashes; run 4 closes. With the reset, the wait after run 3 is 0.5 s again, not 2 s.
    let script = format!(
        "n=$(cat {c} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {c}; if [ $n -le 2 ]; then exit 1; fi; if [ $n -eq 3 ]; then sleep 0.3; exit 1; fi; exit 0",
        c = counter.display()
    );
    let mut cfg = fast(sh(&script), &d);
    cfg.healthy_after = 0.2;
    cfg.backoff_base = 0.5;
    let t0 = Instant::now();
    let mut sup = Supervisor::new(cfg);
    assert_eq!(sup.run(), 0);
    let took = t0.elapsed().as_secs_f64();
    assert!(took > 1.8 && took < 3.0, "took {took} s (with the reset about 2.3 s, without it about 3.8 s)");
    let texts: Vec<String> = Journal::new(&d).recent(20).into_iter().filter(|e| e.kind == "crash").map(|e| e.text).rev().collect();
    assert!(texts[2].contains("restarting in 0 s"), "{texts:?}"); // 0.5 s shows as 0 (whole seconds)
}

// ------------------------------------------------------------------------------------- the real program

fn bin() -> Command {
    Command::new(env!("CARGO_BIN_EXE_rnf-supervisor"))
}

#[test]
fn command_line_needs_a_command_and_valid_options() {
    let o = bin().output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&o.stderr).contains("usage"));
    let o = bin().args(["--data", "x", "--"]).output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&o.stderr).contains("no command"));
    let o = bin().args(["--health-port", "abc", "--", "true"]).output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    let o = bin().args(["--bogus", "--", "true"]).output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    let o = bin().args(["--max-fail", "0", "--", "true"]).output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    let o = bin().arg("--help").output().unwrap();
    assert_eq!(o.status.code(), Some(0));
}

#[test]
fn the_program_passes_the_exit_of_a_closed_booth_and_logs_it() {
    let d = tmp("bin-close");
    let o = bin().args(["--data"]).arg(&d).args(["--", "sh", "-c", "exit 0"]).output().unwrap();
    assert_eq!(o.status.code(), Some(0));
    assert_eq!(kinds(&d), vec!["supervisor_start", "closed"]);
    let start = Journal::new(&d).recent(5).into_iter().find(|e| e.kind == "supervisor_start").unwrap();
    assert_eq!(start.text, "sh -c exit 0");
}

fn real_signal_stops_supervisor_and_child(sig: i32, name: &str) {
    let d = tmp(name);
    let pidfile = d.join("pid");
    let script = format!("echo $$ > {p}; exec sleep 60", p = pidfile.display());
    let mut sup = bin().args(["--data"]).arg(&d).args(["--interval", "0.1", "--", "sh", "-c", &script]).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    let pf = pidfile.clone();
    wait_for("child started", 5.0, || pf.exists() && !fs::read_to_string(&pf).unwrap().trim().is_empty());
    thread::sleep(Duration::from_millis(300)); // supervisor is now inside its wait
    unsafe { libc::kill(sup.id() as i32, sig) };
    let t0 = Instant::now();
    let st = loop {
        if let Some(st) = sup.try_wait().unwrap() {
            break st;
        }
        if t0.elapsed() > Duration::from_secs(10) {
            let _ = sup.kill();
            panic!("the supervisor did not stop on signal {sig} (deadlock?)");
        }
        thread::sleep(Duration::from_millis(20));
    };
    assert_eq!(st.code(), Some(0), "exit status after signal {sig}");
    let pid: i32 = fs::read_to_string(&pidfile).unwrap().trim().parse().unwrap();
    thread::sleep(Duration::from_millis(100));
    assert!(!alive(pid), "child must be gone after signal {sig}");
    assert!(kinds(&d).contains(&"supervisor_stop".to_string()));
}

#[test]
fn real_sigterm_stops_the_supervisor_and_its_child() {
    real_signal_stops_supervisor_and_child(libc::SIGTERM, "bin-term");
}

#[test]
fn real_sigint_stops_the_supervisor_and_its_child() {
    real_signal_stops_supervisor_and_child(libc::SIGINT, "bin-int");
}
