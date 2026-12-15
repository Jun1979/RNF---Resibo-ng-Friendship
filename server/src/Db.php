<?php
declare(strict_types=1);

/** SQLite store of the supplier server: booths, their AI load, loads added, paid AI calls, settings and sessions. */
final class Db
{
    public PDO $pdo;

    public function __construct(string $file)
    {
        $this->pdo = new PDO('sqlite:' . $file, null, null, [
            PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        ]);
        $this->pdo->exec('PRAGMA busy_timeout = 8000');
        if ($file !== ':memory:') {
            $this->pdo->exec('PRAGMA journal_mode = WAL');
        }
        $this->pdo->exec('PRAGMA foreign_keys = ON');
        $this->migrate();
    }

    private function migrate(): void
    {
        $this->pdo->exec(<<<'SQL'
CREATE TABLE IF NOT EXISTS booths (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    code_hash TEXT NOT NULL UNIQUE,
    code_end TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    balance REAL NOT NULL DEFAULT 0,
    loaded REAL NOT NULL DEFAULT 0,
    used REAL NOT NULL DEFAULT 0,
    pic_used REAL NOT NULL DEFAULT 0,
    charges INTEGER NOT NULL DEFAULT 0,
    pictures INTEGER NOT NULL DEFAULT 0,
    markup REAL NOT NULL DEFAULT 1,
    stop_empty INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL,
    last_seen TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS loads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booth_id INTEGER NOT NULL REFERENCES booths(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    php REAL NOT NULL,
    after REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booth_id INTEGER NOT NULL REFERENCES booths(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    day TEXT NOT NULL,
    part TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    picture INTEGER NOT NULL DEFAULT 0,
    in_text INTEGER NOT NULL DEFAULT 0,
    in_image INTEGER NOT NULL DEFAULT 0,
    out_text INTEGER NOT NULL DEFAULT 0,
    out_image INTEGER NOT NULL DEFAULT 0,
    usd REAL NOT NULL DEFAULT 0,
    php REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS calls_booth_day ON calls(booth_id, day);
CREATE INDEX IF NOT EXISTS calls_day ON calls(day);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hits (booth_id INTEGER NOT NULL, minute INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (booth_id, minute));
CREATE TABLE IF NOT EXISTS sessions (id_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, flash TEXT NOT NULL DEFAULT '',
    seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS logins (who TEXT PRIMARY KEY, fails INTEGER NOT NULL, until INTEGER NOT NULL);
SQL);
    }

    public function one(string $sql, array $args = []): ?array
    {
        $st = $this->pdo->prepare($sql);
        $st->execute($args);
        $row = $st->fetch();
        return $row === false ? null : $row;
    }

    public function all(string $sql, array $args = []): array
    {
        $st = $this->pdo->prepare($sql);
        $st->execute($args);
        return $st->fetchAll();
    }

    public function run(string $sql, array $args = []): int
    {
        $st = $this->pdo->prepare($sql);
        $st->execute($args);
        return $st->rowCount();
    }

    public function setting(string $k, $default = null)
    {
        $row = $this->one('SELECT v FROM settings WHERE k = ?', [$k]);
        if ($row === null) {
            return $default;
        }
        $v = json_decode($row['v'], true);
        return $v ?? $default;
    }

    public function setSetting(string $k, $v): void
    {
        $this->run('INSERT INTO settings (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v',
            [$k, json_encode($v, JSON_UNESCAPED_SLASHES)]);
    }
}
