<?php
declare(strict_types=1);

/** Booths and their AI load: add a booth, a new code, add load, set the balance, charge one paid AI answer. */
final class Booths
{
    public const MAX_LOAD = 1000000.0;
    public const KEEP_CALLS_DAYS = 400;

    public function __construct(private Db $db, private $clock = null)
    {
    }

    public function now(): DateTimeImmutable
    {
        if (is_callable($this->clock)) {
            return ($this->clock)();
        }
        return new DateTimeImmutable('now', new DateTimeZone('Asia/Manila'));
    }

    private function stamp(): string
    {
        return $this->now()->format('Y-m-d H:i:s');
    }

    public static function cleanName(string $name): string
    {
        $name = trim(preg_replace('/\s+/u', ' ', $name) ?? '');
        if ($name === '' || mb_strlen($name) > 60 || preg_match('/[<>"\'\\\\]/', $name)) {
            throw new InvalidArgumentException('Booth name: 1 to 60 characters, no < > " \' or \\');
        }
        return $name;
    }

    public static function amount($v, bool $allowZero): float
    {
        if (is_string($v)) {
            $v = str_replace([',', ' ', '₱'], '', trim($v));
        }
        if (is_bool($v) || !is_numeric($v)) {
            throw new InvalidArgumentException('Enter an amount in pesos');
        }
        $f = round((float)$v, 2);
        if (is_nan($f) || $f < 0 || (!$allowZero && $f == 0.0) || $f > self::MAX_LOAD) {
            throw new InvalidArgumentException($allowZero ? 'Amount must be 0 to 1,000,000 pesos'
                : 'Amount must be more than 0 and at most 1,000,000 pesos');
        }
        return $f;
    }

    /** Returns [booth id, booth code]. The code is shown once; only its hash is kept. */
    public function add(string $name): array
    {
        $name = self::cleanName($name);
        if ($this->db->one('SELECT id FROM booths WHERE name = ?', [$name])) {
            throw new InvalidArgumentException('A booth with that name already exists');
        }
        $code = Crypto::newCode();
        $this->db->run('INSERT INTO booths (name, code_hash, code_end, created) VALUES (?, ?, ?, ?)',
            [$name, Crypto::codeHash($code), substr($code, -4), $this->stamp()]);
        return [(int)$this->db->pdo->lastInsertId(), $code];
    }

    public function newCode(int $id): string
    {
        $this->get($id);
        $code = Crypto::newCode();
        $this->db->run('UPDATE booths SET code_hash = ?, code_end = ? WHERE id = ?',
            [Crypto::codeHash($code), substr($code, -4), $id]);
        return $code;
    }

    public function get(int $id): array
    {
        $b = $this->db->one('SELECT * FROM booths WHERE id = ?', [$id]);
        if (!$b) {
            throw new InvalidArgumentException('No such booth');
        }
        return $b;
    }

    public function byCode(string $code): ?array
    {
        $code = strtoupper(trim($code));
        if ($code === '' || strlen($code) > 64) {
            return null;
        }
        return $this->db->one('SELECT * FROM booths WHERE code_hash = ?', [Crypto::codeHash($code)]);
    }

    public function list(): array
    {
        return $this->db->all('SELECT * FROM booths ORDER BY name');
    }

    public function load(int $id, $php): float
    {
        $php = self::amount($php, false);
        $this->db->pdo->beginTransaction();
        try {
            $this->get($id);
            $this->db->run('UPDATE booths SET balance = ROUND(balance + ?, 4), loaded = ROUND(loaded + ?, 4) WHERE id = ?',
                [$php, $php, $id]);
            $after = (float)$this->get($id)['balance'];
            $this->db->run('INSERT INTO loads (booth_id, at, kind, php, after) VALUES (?, ?, ?, ?, ?)',
                [$id, $this->stamp(), 'add', $php, $after]);
            $this->db->pdo->commit();
        } catch (Throwable $e) {
            $this->db->pdo->rollBack();
            throw $e;
        }
        return $after;
    }

    /** A correction: the balance becomes exactly this amount (kept in the load history). */
    public function setBalance(int $id, $php): float
    {
        $php = self::amount($php, true);
        $this->db->pdo->beginTransaction();
        try {
            $this->get($id);
            $this->db->run('UPDATE booths SET balance = ? WHERE id = ?', [$php, $id]);
            $this->db->run('INSERT INTO loads (booth_id, at, kind, php, after) VALUES (?, ?, ?, ?, ?)',
                [$id, $this->stamp(), 'set', $php, $php]);
            $this->db->pdo->commit();
        } catch (Throwable $e) {
            $this->db->pdo->rollBack();
            throw $e;
        }
        return $php;
    }

    public function setOptions(int $id, array $o): void
    {
        $b = $this->get($id);
        $name = array_key_exists('name', $o) ? self::cleanName((string)$o['name']) : $b['name'];
        if ($name !== $b['name'] && $this->db->one('SELECT id FROM booths WHERE name = ? AND id <> ?', [$name, $id])) {
            throw new InvalidArgumentException('A booth with that name already exists');
        }
        $markup = $b['markup'];
        if (array_key_exists('markup', $o)) {
            $m = $o['markup'];
            if (is_bool($m) || !is_numeric($m) || (float)$m < 0.1 || (float)$m > 100) {
                throw new InvalidArgumentException('Price multiplier must be 0.1 to 100');
            }
            $markup = round((float)$m, 3);
        }
        $this->db->run('UPDATE booths SET name = ?, markup = ?, stop_empty = ?, active = ? WHERE id = ?', [
            $name, $markup,
            array_key_exists('stop_empty', $o) ? (int)(bool)$o['stop_empty'] : (int)$b['stop_empty'],
            array_key_exists('active', $o) ? (int)(bool)$o['active'] : (int)$b['active'],
            $id]);
    }

    public function delete(int $id): void
    {
        $this->get($id);
        $this->db->run('DELETE FROM booths WHERE id = ?', [$id]);
    }

    /** With pausing on: no AI when the load is used up, and no picture when the load left is less than an
     *  average picture (so the balance does not go far below zero). */
    public static function blocked(array $b, bool $picture = false): bool
    {
        if ((int)$b['stop_empty'] !== 1) {
            return false;
        }
        $balance = (float)$b['balance'];
        if ($balance <= 0) {
            return true;
        }
        $each = (int)$b['pictures'] > 0 ? (float)$b['pic_used'] / (int)$b['pictures'] : 0.0;
        return $picture && $each > 0 && $balance < $each;
    }

    /** Take one paid AI answer from the booth's load. $usd null means the price is unknown (counted, not charged). */
    public function charge(int $id, string $part, string $provider, string $model, array $u, ?float $usd,
                           bool $picture, float $usdPhp): array
    {
        $b = $this->get($id);
        $php = ($usd === null || $usdPhp <= 0) ? 0.0 : round($usd * $usdPhp * (float)$b['markup'], 4);
        $now = $this->now();
        $countPic = $picture && $part !== 'roast';
        $this->db->pdo->beginTransaction();
        try {
            $this->db->run('UPDATE booths SET balance = ROUND(balance - ?, 4), used = ROUND(used + ?, 4),
                pic_used = ROUND(pic_used + ?, 4), charges = charges + 1, pictures = pictures + ? WHERE id = ?',
                [$php, $php, $countPic ? $php : 0, $countPic ? 1 : 0, $id]);
            $this->db->run('INSERT INTO calls (booth_id, at, day, part, provider, model, picture, in_text, in_image,
                out_text, out_image, usd, php) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
                $id, $now->format('Y-m-d H:i:s'), $now->format('Y-m-d'), $part, $provider, substr($model, 0, 60),
                (int)$picture, (int)($u['in_text'] ?? 0), (int)($u['in_image'] ?? 0), (int)($u['out_text'] ?? 0),
                (int)($u['out_image'] ?? 0), $usd ?? 0, $php]);
            $this->db->pdo->commit();
        } catch (Throwable $e) {
            $this->db->pdo->rollBack();
            throw $e;
        }
        if (random_int(1, 200) === 1) {        // now and then: drop call lines older than about 13 months
            $old = $now->modify('-' . self::KEEP_CALLS_DAYS . ' days')->format('Y-m-d');
            $this->db->run('DELETE FROM calls WHERE day < ?', [$old]);
        }
        return ['php' => $php, 'usd' => $usd];
    }

    /** What the booth (and so the client) may see: balance, about how many pictures are left, the loads. No cost. */
    public function publicView(array $b): array
    {
        $balance = round((float)$b['balance'], 2);
        $each = (int)$b['pictures'] > 0 ? (float)$b['pic_used'] / (int)$b['pictures'] : 0.0;
        $last = $this->db->one("SELECT php FROM loads WHERE booth_id = ? AND kind = 'add' ORDER BY id DESC LIMIT 1",
            [(int)$b['id']]);
        $loads = [];
        foreach ($this->db->all('SELECT at, kind, php FROM loads WHERE booth_id = ? ORDER BY id DESC LIMIT 10',
            [(int)$b['id']]) as $l) {
            $loads[] = $l['kind'] === 'set' ? ['at' => substr($l['at'], 0, 16), 'set' => (float)$l['php']]
                : ['at' => substr($l['at'], 0, 16), 'php' => (float)$l['php']];
        }
        return [
            'booth' => $b['name'],
            'active' => (bool)$b['active'],
            'balance_php' => $balance,
            'empty' => $balance <= 0,
            'low' => $last !== null && $balance > 0 && $balance <= 0.2 * (float)$last['php'],
            'blocked' => !$b['active'] || self::blocked($b),
            'pictures_blocked' => !$b['active'] || self::blocked($b, true),
            'pictures_left' => ($each > 0 && $balance > 0) ? (int)floor($balance / $each) : null,
            'loads' => $loads,
            'rates' => $this->rates($b),
        ];
    }

    /**
     * What one AI use costs this booth (pesos, multiplier included): the Friendship Receipt online check and one AI
     * picture. From this booth's last calls; with none yet, from other booths' real cost times this booth's multiplier
     * (estimate = true). Null when nothing is known yet.
     */
    public function rates(array $b): array
    {
        $out = ['estimate' => false];
        foreach (['roast_php' => "c.part = 'roast'", 'picture_php' => "c.part IN ('aifun', 'look') AND c.picture = 1"] as $key => $where) {
            $own = $this->db->one("SELECT AVG(php) AS a FROM (SELECT c.php AS php FROM calls c WHERE c.booth_id = ? AND $where
                AND c.php > 0 ORDER BY c.id DESC LIMIT 30)", [(int)$b['id']]);
            if ($own !== null && $own['a'] !== null) {
                $out[$key] = round((float)$own['a'], 2);
                continue;
            }
            $all = $this->db->one("SELECT AVG(php) AS a FROM (SELECT c.php / bo.markup AS php FROM calls c JOIN booths bo ON bo.id = c.booth_id
                WHERE $where AND c.php > 0 AND bo.markup > 0 ORDER BY c.id DESC LIMIT 60)");
            if ($all !== null && $all['a'] !== null) {
                $out[$key] = round((float)$all['a'] * (float)$b['markup'], 2);
                $out['estimate'] = true;
            } else {
                $out[$key] = null;
            }
        }
        return $out;
    }

    /** Count one booth call this minute; false when the booth asked for more than $limit in the last minute. */
    public function hit(int $id, int $limit): bool
    {
        $minute = intdiv($this->now()->getTimestamp(), 60);
        $this->db->run('INSERT INTO hits (booth_id, minute, n) VALUES (?, ?, 1)
            ON CONFLICT(booth_id, minute) DO UPDATE SET n = n + 1', [$id, $minute]);
        $this->db->run('DELETE FROM hits WHERE minute < ?', [$minute - 2]);
        $row = $this->db->one('SELECT n FROM hits WHERE booth_id = ? AND minute = ?', [$id, $minute]);
        return (int)$row['n'] <= $limit;
    }

    public function seen(int $id): void
    {
        $this->db->run('UPDATE booths SET last_seen = ? WHERE id = ?', [$this->stamp(), $id]);
    }
}
