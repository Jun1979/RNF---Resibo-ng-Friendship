# rnf-supervisor

Rust port of `app/supervisor.py`: starts the booth, starts it again when it exits or stops answering.
One small exe (about 0.5 MB), no Python needed to watch the Python booth.

```
rnf-supervisor --data data --health-port 8765 -- python app/run_windows.py
```

Same rules and same log (`data/watchdog.log`) as the Python supervisor:

| The booth ... | The supervisor ... |
|---|---|
| exits with code 0 | stops too (closed on purpose) |
| exits with code 75 | starts it again at once (Admin: Restart) |
| exits any other way | starts it again after 1, 2, 4 ... 30 s; 6 restarts in 5 min = wait 60 s |
| stops answering `/api/health` (5 silent checks, after a 90 s start-up grace) | stops it (polite stop, hard kill after 8 s) and starts it again |
| Ctrl+C / terminate | stops the booth, then stops |

The booth gets `RNF_SUPERVISED=1`, and `RNF_RESTARTED=1` after the first restart. The health check sends
`Host: 127.0.0.1:PORT` because the booth refuses any other Host header.

Extra option: `--no-console` (Windows) starts the booth without a console window.

## Build and test

```
cargo test        # 24 tests with real child processes, a real local health server and real signals (Linux/Mac)
cargo build --release
```

Windows: `build_supervisor_windows.bat` in the repo root, or download the exe from the GitHub Actions run
(artifact `rnf-supervisor-windows`) and put it in `bin\`. `run_windows.bat` uses `bin\rnf-supervisor.exe`
when it exists and falls back to the Python supervisor when it does not.

UNVERIFIED on real Windows (the tests run on Linux); see `docs/BENCH_TEST.md` section F for the checks.
