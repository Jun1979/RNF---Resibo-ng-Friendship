//! rnf-supervisor: command line for the supervisor. See lib.rs for what it does.
//!
//!   rnf-supervisor [--data DIR] [--health-port N] [--grace S] [--interval S] [--max-fail N]
//!                  [--no-console] -- command ...
//!
//! Same options as `app/supervisor.py`, plus `--no-console` (Windows: no console window for the child).

use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::atomic::Ordering;

use rnf_supervisor::{Config, Supervisor};

const USAGE: &str = "usage: rnf-supervisor [--data DIR] [--health-port N] [--grace S] [--interval S] [--max-fail N] [--no-console] -- command ...";

fn value<'a>(it: &mut std::slice::Iter<'a, String>, name: &str) -> Result<&'a String, String> {
    it.next().ok_or_else(|| format!("{name} needs a value"))
}

fn parse<T: std::str::FromStr>(text: &str, name: &str) -> Result<T, String> {
    text.parse::<T>().map_err(|_| format!("{name}: bad value '{text}'"))
}

fn build(args: &[String]) -> Result<Config, String> {
    let Some(i) = args.iter().position(|a| a == "--") else {
        return Err(USAGE.to_string());
    };
    let (opts, rest) = (&args[..i], &args[i + 1..]);
    if rest.is_empty() {
        return Err("no command given after --".to_string());
    }
    let mut cfg = Config::new(rest.to_vec(), PathBuf::from("data"));
    let mut it = opts.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--data" => cfg.data_dir = PathBuf::from(value(&mut it, a)?),
            "--health-port" => cfg.health_port = Some(parse(value(&mut it, a)?, a)?),
            "--grace" => cfg.grace = parse(value(&mut it, a)?, a)?,
            "--interval" => cfg.interval = parse(value(&mut it, a)?, a)?,
            "--max-fail" => cfg.max_fail = parse(value(&mut it, a)?, a)?,
            "--no-console" => cfg.no_console = true,
            other => return Err(format!("unknown option {other}\n{USAGE}")),
        }
    }
    if cfg.max_fail == 0 {
        return Err("--max-fail must be at least 1".to_string());
    }
    Ok(cfg)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().take_while(|a| *a != "--").any(|a| a == "-h" || a == "--help") {
        println!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    let cfg = match build(&args) {
        Ok(c) => c,
        Err(msg) => {
            eprintln!("{msg}");
            return ExitCode::from(2);
        }
    };
    let mut sup = Supervisor::new(cfg);
    let flag = sup.stop_flag();
    // Ctrl+C, terminate (and Ctrl+Break on Windows): only set the flag, the loop does the rest.
    if let Err(e) = ctrlc::set_handler(move || flag.store(true, Ordering::SeqCst)) {
        eprintln!("warning: cannot listen for stop signals: {e}");
    }
    let code = sup.run();
    ExitCode::from(code.clamp(0, 255) as u8)
}
