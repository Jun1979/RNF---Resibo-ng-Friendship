<?php
declare(strict_types=1);

/** The supplier's pages: sign in, booths and their AI load, AI keys, prices and the real AI cost. */
final class Panel
{
    public const IDLE = 1800;              // seconds without a click before signing in again
    public const COOKIE = 'rnf_s';

    private ?array $session = null;
    private array $setCookies = [];

    public function __construct(private array $config, private Db $db, private Booths $booths, private ?Crypto $crypto)
    {
    }

    private static function h($s): string
    {
        return htmlspecialchars((string)$s, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
    }

    private static function peso($v): string
    {
        $v = (float)$v;
        return ($v < 0 ? '-' : '') . '&#8369;' . number_format(abs($v), 2);
    }

    private function headers(array $extra = []): array
    {
        $h = ['Content-Type' => 'text/html; charset=utf-8', 'Cache-Control' => 'no-store',
            'Content-Security-Policy' => "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            'X-Frame-Options' => 'DENY', 'X-Content-Type-Options' => 'nosniff', 'Referrer-Policy' => 'no-referrer'];
        if ($this->setCookies) {
            $h['Set-Cookie'] = $this->setCookies;
        }
        return $extra + $h;
    }

    private function cookie(string $value, int $maxAge, bool $https): void
    {
        $this->setCookies[] = self::COOKIE . '=' . $value . '; Path=/; Max-Age=' . $maxAge . '; HttpOnly; SameSite=Strict'
            . ($https ? '; Secure' : '');
    }

    // ---- sessions and sign-in ----

    private function loadSession(Request $r): void
    {
        $id = (string)($r->cookies[self::COOKIE] ?? '');
        if (!preg_match('/^[a-f0-9]{64}$/', $id)) {
            return;
        }
        $now = $this->booths->now()->getTimestamp();
        $this->db->run('DELETE FROM sessions WHERE seen < ?', [$now - self::IDLE]);
        $row = $this->db->one('SELECT * FROM sessions WHERE id_hash = ?', [hash('sha256', $id)]);
        if ($row) {
            $this->db->run('UPDATE sessions SET seen = ? WHERE id_hash = ?', [$now, $row['id_hash']]);
            $this->session = $row;
        }
    }

    private function flash(string $msg): void
    {
        if ($this->session) {
            $this->db->run('UPDATE sessions SET flash = ? WHERE id_hash = ?', [mb_substr($msg, 0, 600), $this->session['id_hash']]);
        }
    }

    private function takeFlash(): string
    {
        if (!$this->session || $this->session['flash'] === '') {
            return '';
        }
        $this->db->run("UPDATE sessions SET flash = '' WHERE id_hash = ?", [$this->session['id_hash']]);
        return $this->session['flash'];
    }

    private function lockedFor(string $who): int
    {
        $row = $this->db->one('SELECT until FROM logins WHERE who = ?', [$who]);
        return $row ? max(0, (int)$row['until'] - $this->booths->now()->getTimestamp()) : 0;
    }

    private function failed(string $who, int $limit, int $wait): void
    {
        $now = $this->booths->now()->getTimestamp();
        $row = $this->db->one('SELECT fails FROM logins WHERE who = ?', [$who]);
        $fails = ($row ? (int)$row['fails'] : 0) + 1;
        $until = $fails >= $limit ? $now + $wait : 0;
        $this->db->run('INSERT INTO logins (who, fails, until) VALUES (?, ?, ?) ON CONFLICT(who) DO UPDATE SET fails = ?, until = ?',
            [$who, $fails >= $limit ? 0 : $fails, $until, $fails >= $limit ? 0 : $fails, $until]);
    }

    private function login(Request $r): Response
    {
        $ipKey = 'ip:' . substr($r->ip, 0, 60);
        $wait = max($this->lockedFor($ipKey), $this->lockedFor('all'));
        if ($wait > 0) {
            return $this->loginPage("Too many wrong passwords. Try again in $wait seconds.", 429);
        }
        $pw = (string)($r->post['password'] ?? '');
        $hash = (string)($this->config['admin_hash'] ?? '');
        if ($hash === '' || strlen($pw) > 200 || !password_verify($pw, $hash)) {
            $this->failed($ipKey, 5, 60);
            $this->failed('all', 20, 900);
            usleep(400000);
            return $this->loginPage('Wrong password.', 403);
        }
        $this->db->run('DELETE FROM logins WHERE who = ?', [$ipKey]);
        $id = bin2hex(random_bytes(32));
        $this->db->run('INSERT INTO sessions (id_hash, csrf, seen) VALUES (?, ?, ?)',
            [hash('sha256', $id), bin2hex(random_bytes(24)), $this->booths->now()->getTimestamp()]);
        $this->cookie($id, self::IDLE, $r->https);
        return Response::redirect('/', $this->headers());
    }

    // ---- entry ----

    public function handle(Request $r): Response
    {
        $this->session = null;          // one object may serve many requests (tests): start clean each time
        $this->setCookies = [];
        if ($r->path === '/panel.css') {
            $css = @file_get_contents(__DIR__ . '/../public/panel.css');
            return new Response(200, ['Content-Type' => 'text/css', 'Cache-Control' => 'max-age=3600'], (string)$css);
        }
        if (!empty($this->config['https_only']) && !$r->https) {
            return new Response(403, $this->headers(), '<p>Open this page with https://</p>');
        }
        $this->loadSession($r);
        if ($r->path === '/login') {
            return $r->method === 'POST' ? $this->login($r) : $this->loginPage('');
        }
        if (!$this->session) {
            return Response::redirect('/login', $this->headers());
        }
        if ($r->method === 'POST') {
            if (!hash_equals($this->session['csrf'], (string)($r->post['csrf'] ?? ''))) {
                return new Response(403, $this->headers(), '<p>The page was old. Go back, reload it and try again.</p>');
            }
            if ($r->path === '/logout') {
                $this->db->run('DELETE FROM sessions WHERE id_hash = ?', [$this->session['id_hash']]);
                $this->cookie('', 0, $r->https);
                return Response::redirect('/login', $this->headers());
            }
            return $this->action($r);
        }
        return match ($r->path) {
            '/' => $this->home(),
            '/booth' => $this->boothPage((int)($r->query['id'] ?? 0)),
            '/settings' => $this->settingsPage(),
            '/costs' => $this->costsPage(),
            default => new Response(404, $this->headers(), $this->page('Not found', '<p>Unknown page.</p>')),
        };
    }

    private function action(Request $r): Response
    {
        $p = $r->post;
        $do = (string)($p['do'] ?? '');
        $id = (int)($p['id'] ?? 0);
        $back = $id > 0 && !in_array($do, ['booth_add', 'booth_delete'], true) ? '/booth?id=' . $id : '/';
        try {
            switch ($do) {
                case 'booth_add':
                    [$newId, $code] = $this->booths->add((string)($p['name'] ?? ''));
                    $this->flash("CODE|Booth added. Its booth code is $code - write it down now: it is shown only once.");
                    $back = '/booth?id=' . $newId;
                    break;
                case 'booth_code':
                    $code = $this->booths->newCode($id);
                    $this->flash("CODE|New booth code: $code - shown only once. The old code no longer works.");
                    break;
                case 'load_add':
                    $after = $this->booths->load($id, $p['php'] ?? '');
                    $this->flash('Load added. Balance now ' . number_format($after, 2) . ' pesos.');
                    break;
                case 'load_set':
                    $this->booths->setBalance($id, $p['php'] ?? '');
                    $this->flash('Balance set.');
                    break;
                case 'booth_save':
                    $this->booths->setOptions($id, ['name' => $p['name'] ?? '', 'markup' => $p['markup'] ?? '',
                        'stop_empty' => !empty($p['stop_empty']), 'active' => !empty($p['active'])]);
                    $this->flash('Saved.');
                    break;
                case 'booth_delete':
                    if (($p['confirm'] ?? '') !== 'DELETE') {
                        throw new InvalidArgumentException('Type DELETE in the box to remove the booth.');
                    }
                    $this->booths->delete($id);
                    $this->flash('Booth removed.');
                    break;
                case 'key_save':
                    $prov = (string)($p['provider'] ?? '');
                    $key = trim((string)($p['key'] ?? ''));
                    if (!in_array($prov, Api::PROVIDERS, true)) {
                        throw new InvalidArgumentException('Unknown AI service');
                    }
                    if (strlen($key) < 20 || strlen($key) > 300 || !preg_match('/^[A-Za-z0-9_\-.:]+$/', $key)) {
                        throw new InvalidArgumentException('That does not look like an API key (paste the whole key, no spaces).');
                    }
                    if (!$this->crypto) {
                        throw new InvalidArgumentException('The server has no app key: run php bin/setup.php');
                    }
                    $keys = $this->db->setting('keys', []);
                    $keys = is_array($keys) ? $keys : [];
                    $keys[$prov] = $this->crypto->seal($key);
                    $ends = $this->db->setting('key_ends', []);
                    $ends = is_array($ends) ? $ends : [];
                    $ends[$prov] = substr($key, -4);
                    $this->db->setSetting('keys', $keys);
                    $this->db->setSetting('key_ends', $ends);
                    $this->flash(Api::LABELS[$prov] . ' key saved.');
                    $back = '/settings';
                    break;
                case 'key_remove':
                    $prov = (string)($p['provider'] ?? '');
                    foreach (['keys', 'key_ends'] as $s) {
                        $v = $this->db->setting($s, []);
                        if (is_array($v)) {
                            unset($v[$prov]);
                            $this->db->setSetting($s, $v);
                        }
                    }
                    $this->flash('Key removed.');
                    $back = '/settings';
                    break;
                case 'settings_save':
                    $rate = str_replace(',', '', trim((string)($p['usd_php'] ?? '')));
                    if (!is_numeric($rate) || (float)$rate < 1 || (float)$rate > 1000) {
                        throw new InvalidArgumentException('Exchange rate: 1 to 1000 pesos per US dollar');
                    }
                    $prices = [];
                    foreach (array_keys(Pricing::TEXT_PRICES) as $prov) {
                        $a = $p["price_{$prov}_in"] ?? '';
                        $b = $p["price_{$prov}_out"] ?? '';
                        if (!is_numeric($a) || !is_numeric($b) || $a < 0 || $b < 0 || $a > 1000 || $b > 1000) {
                            throw new InvalidArgumentException('Smart roast prices: 0 to 1000 US dollars per 1M tokens');
                        }
                        $prices[$prov] = [(float)$a, (float)$b];
                    }
                    $choices = [];
                    $ip = (string)($p['image_provider'] ?? '');
                    $vp = (string)($p['vision_provider'] ?? '');
                    if (!in_array($ip, ['gemini', 'openai'], true) || !in_array($vp, ['anthropic', 'openai', 'deepseek'], true)) {
                        throw new InvalidArgumentException('Pick an AI service for pictures and for Smart roast');
                    }
                    foreach (['image_model', 'vision_model'] as $k) {
                        $m = trim((string)($p[$k] ?? ''));
                        if (!preg_match('/^[A-Za-z0-9.\-_:@]{1,80}$/', $m)) {
                            throw new InvalidArgumentException('Model names: letters, digits and . - _ : @ only');
                        }
                        $choices[$k] = $m;
                    }
                    if (Pricing::ratesFor($choices['image_model']) === null) {
                        throw new InvalidArgumentException("The picture model '{$choices['image_model']}' has no known price, so booths could not be charged for it.");
                    }
                    $choices['image_provider'] = $ip;
                    $choices['vision_provider'] = $vp;
                    $this->db->setSetting('usd_php', round((float)$rate, 4));
                    $this->db->setSetting('text_prices', $prices);
                    $this->db->setSetting('choices', $choices);
                    $this->flash('Settings saved. Booths use them on their next AI picture.');
                    $back = '/settings';
                    break;
                default:
                    throw new InvalidArgumentException('Unknown action');
            }
        } catch (InvalidArgumentException $e) {
            $this->flash('ERR|' . $e->getMessage());
            if (in_array($do, ['key_save', 'key_remove', 'settings_save'], true)) {
                $back = '/settings';
            }
        }
        return Response::redirect($back, $this->headers());
    }

    // ---- pages ----

    private function page(string $title, string $body, bool $nav = true): string
    {
        $flash = $this->takeFlash();
        $msg = '';
        if ($flash !== '') {
            [$kind, $text] = str_contains($flash, '|') ? explode('|', $flash, 2) : ['OK', $flash];
            $cls = ['ERR' => 'msg err', 'CODE' => 'msg code'][$kind] ?? 'msg';
            $msg = '<div class="' . $cls . '">' . self::h($text) . '</div>';
        }
        $menu = '';
        if ($nav && $this->session) {
            $csrf = self::h($this->session['csrf']);
            $menu = '<nav><b>RNF Supplier</b><a href="/">Booths</a><a href="/costs">AI cost</a><a href="/settings">Keys and prices</a>'
                . '<form method="post" action="/logout"><input type="hidden" name="csrf" value="' . $csrf . '"><button>Log out</button></form></nav>';
        }
        return '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            . '<meta name="robots" content="noindex, nofollow"><title>' . self::h($title) . ' - RNF Supplier</title>'
            . '<link rel="stylesheet" href="/panel.css"></head><body>' . $menu . '<main>' . $msg . $body . '</main></body></html>';
    }

    private function form(string $do, string $inner, array $hidden = [], string $cls = ''): string
    {
        $h = '<input type="hidden" name="csrf" value="' . self::h($this->session['csrf']) . '"><input type="hidden" name="do" value="' . self::h($do) . '">';
        foreach ($hidden as $k => $v) {
            $h .= '<input type="hidden" name="' . self::h($k) . '" value="' . self::h($v) . '">';
        }
        return '<form method="post" action="/action"' . ($cls ? ' class="' . $cls . '"' : '') . '>' . $h . $inner . '</form>';
    }

    private function loginPage(string $error, int $status = 200): Response
    {
        $body = '<div class="card narrow"><h1>Supplier sign-in</h1>'
            . ($error ? '<div class="msg err">' . self::h($error) . '</div>' : '')
            . '<form method="post" action="/login"><label>Password<input type="password" name="password" autocomplete="current-password" required autofocus></label>'
            . '<button class="primary">Sign in</button></form></div>';
        return new Response($status, $this->headers(), $this->page('Sign in', $body, false));
    }

    private function warnings(): string
    {
        $w = [];
        $ends = $this->db->setting('key_ends', []);
        $choices = Api::choices($this->db);
        foreach (array_unique([$choices['image_provider'], $choices['vision_provider']]) as $p) {
            if (empty($ends[$p])) {
                $w[] = 'No ' . Api::LABELS[$p] . ' key saved yet: booths cannot use it. Add it on Keys and prices.';
            }
        }
        if ($this->db->setting('usd_php', null) === null) {
            $w[] = 'The exchange rate is still the starting guess (58). Set the real rate on Keys and prices.';
        }
        return $w ? '<div class="msg warn">' . implode('<br>', array_map([self::class, 'h'], $w)) . '</div>' : '';
    }

    private function home(): Response
    {
        $rows = '';
        foreach ($this->booths->list() as $b) {
            $v = $this->booths->publicView($b);
            $state = !$b['active'] ? '<span class="tag off">AI off</span>'
                : ($v['blocked'] ? '<span class="tag off">Load used up</span>'
                    : ($v['low'] ? '<span class="tag low">Low</span>' : '<span class="tag ok">OK</span>'));
            $rows .= '<tr><td><a href="/booth?id=' . (int)$b['id'] . '">' . self::h($b['name']) . '</a></td>'
                . '<td class="num">' . self::peso($b['balance']) . '</td>'
                . '<td class="num">' . ($v['pictures_left'] === null ? '-' : (int)$v['pictures_left']) . '</td>'
                . '<td>' . $state . '</td><td>' . self::h($b['last_seen'] ? substr($b['last_seen'], 0, 16) : 'never') . '</td></tr>';
        }
        $table = $rows === '' ? '<p class="muted">No booths yet. Add the first one below.</p>'
            : '<table><tr><th>Booth</th><th class="num">AI load left</th><th class="num">About pictures left</th><th>State</th><th>Last seen</th></tr>' . $rows . '</table>';
        $add = $this->form('booth_add', '<label>New booth name<input name="name" maxlength="60" required placeholder="e.g. Booth 1 Legazpi"></label><button class="primary">Add booth</button>', [], 'row');
        $body = $this->warnings() . '<div class="card"><h1>Booths</h1>' . $table . '</div><div class="card"><h2>Add a booth</h2>'
            . '<p class="muted">You get a booth code once. The client types it in the booth\'s Supplier screen, and the booth then uses your keys, prices and this load.</p>' . $add . '</div>';
        return new Response(200, $this->headers(), $this->page('Booths', $body));
    }

    private function boothPage(int $id): Response
    {
        try {
            $b = $this->booths->get($id);
        } catch (InvalidArgumentException) {
            return new Response(404, $this->headers(), $this->page('Not found', '<p>No such booth.</p>'));
        }
        $v = $this->booths->publicView($b);
        $each = (int)$b['pictures'] > 0 ? (float)$b['pic_used'] / (int)$b['pictures'] : 0;
        $hid = ['id' => $id];
        $top = '<div class="card"><h1>' . self::h($b['name']) . '</h1>'
            . '<div class="big ' . ((float)$b['balance'] <= 0 ? 'red' : 'green') . '">' . self::peso($b['balance']) . '</div>'
            . '<p class="center muted">AI load left' . ($v['pictures_left'] !== null ? ' - about ' . (int)$v['pictures_left'] . ' AI pictures' : '') . '</p>'
            . ($v['blocked'] ? '<div class="msg err">' . (!$b['active'] ? 'AI is turned off for this booth.' : 'The load is used up, so this booth\'s AI is paused.') . '</div>' : '')
            . '<div class="stats"><div><b>' . self::peso($b['loaded']) . '</b><span>loaded in all</span></div>'
            . '<div><b>' . self::peso($b['used']) . '</b><span>taken by ' . (int)$b['charges'] . ' AI use(s)</span></div>'
            . '<div><b>' . self::peso($each) . '</b><span>charged per AI picture (average)</span></div></div>'
            . $this->form('load_add', '<label>Add load (pesos)<input name="php" inputmode="decimal" required placeholder="e.g. 500"></label><button class="primary">Add load</button>', $hid, 'row')
            . '<details><summary>Correct the balance to an exact amount</summary>'
            . $this->form('load_set', '<label>Exact balance (pesos)<input name="php" inputmode="decimal" required></label><button>Set balance</button>', $hid, 'row')
            . '</details></div>';
        $opts = '<div class="card"><h2>Booth settings</h2>' . $this->form('booth_save',
                '<label>Name<input name="name" maxlength="60" value="' . self::h($b['name']) . '" required></label>'
                . '<label>Price multiplier (1 = the real cost, 1.5 = real cost plus half)<input name="markup" inputmode="decimal" value="' . self::h($b['markup']) . '"></label>'
                . '<label class="check"><input type="checkbox" name="stop_empty" value="1"' . ($b['stop_empty'] ? ' checked' : '') . '> Pause the AI when the load is used up (recommended)</label>'
                . '<label class="check"><input type="checkbox" name="active" value="1"' . ($b['active'] ? ' checked' : '') . '> AI on for this booth</label>'
                . '<button class="primary">Save</button>', $hid)
            . '<p class="muted">Booth code ends in <b>' . self::h($b['code_end']) . '</b>. Made ' . self::h(substr($b['created'], 0, 16)) . '.</p>'
            . $this->form('booth_code', '<button>Make a new booth code</button><span class="muted"> The old code stops working at once.</span>', $hid, 'row')
            . '</div>';
        $loads = '';
        foreach ($this->db->all('SELECT * FROM loads WHERE booth_id = ? ORDER BY id DESC LIMIT 30', [$id]) as $l) {
            $loads .= '<tr><td>' . self::h(substr($l['at'], 0, 16)) . '</td><td>' . ($l['kind'] === 'set' ? 'Set to ' . self::peso($l['php']) : '+' . self::peso($l['php']))
                . '</td><td class="num">' . self::peso($l['after']) . '</td></tr>';
        }
        $calls = '';
        foreach ($this->db->all('SELECT * FROM calls WHERE booth_id = ? ORDER BY id DESC LIMIT 40', [$id]) as $c) {
            $calls .= '<tr><td>' . self::h(substr($c['at'], 5, 11)) . '</td><td>' . self::h($this->partLabel($c['part'])) . '</td><td>' . self::h($c['model'])
                . '</td><td class="num">' . number_format($c['in_text'] + $c['in_image']) . ' / ' . number_format($c['out_text'] + $c['out_image'])
                . '</td><td class="num">' . self::peso($c['php']) . '</td></tr>';
        }
        $hist = '<div class="card"><h2>Load history</h2>' . ($loads ? '<table><tr><th>When</th><th>Load</th><th class="num">Balance after</th></tr>' . $loads . '</table>' : '<p class="muted">No load yet.</p>')
            . '</div><div class="card"><h2>Last paid AI uses</h2>' . ($calls ? '<table><tr><th>When</th><th>Part</th><th>Model</th><th class="num">Tokens in / out</th><th class="num">Taken</th></tr>' . $calls . '</table>' : '<p class="muted">None yet.</p>') . '</div>';
        $del = '<div class="card"><h2>Remove this booth</h2>' . $this->form('booth_delete',
                '<label>Type DELETE to remove the booth, its load and its history<input name="confirm" autocomplete="off"></label><button class="danger">Remove booth</button>', $hid, 'row') . '</div>';
        return new Response(200, $this->headers(), $this->page($b['name'], $top . $opts . $hist . $del));
    }

    private function partLabel(string $p): string
    {
        return ['aifun' => 'AI Photo Fun', 'look' => 'Online strip look', 'test' => 'Owner test', 'roast' => 'Smart roast'][$p] ?? $p;
    }

    private function settingsPage(): Response
    {
        $ends = $this->db->setting('key_ends', []);
        $keys = '';
        foreach (Api::PROVIDERS as $p) {
            $has = !empty($ends[$p]);
            $keys .= '<div class="keyrow"><b>' . self::h(Api::LABELS[$p]) . '</b> <span class="muted">' . ($has ? 'saved, ends in ' . self::h($ends[$p]) : 'no key') . '</span>'
                . $this->form('key_save', '<input type="password" name="key" autocomplete="off" placeholder="Paste the ' . self::h(Api::LABELS[$p]) . ' key"><button>Save key</button>', ['provider' => $p], 'row')
                . ($has ? $this->form('key_remove', '<button class="danger small">Remove</button>', ['provider' => $p]) : '') . '</div>';
        }
        $c = Api::choices($this->db);
        $tp = Api::textPrices($this->db);
        $sel = function (string $name, array $opts, string $cur): string {
            $o = '';
            foreach ($opts as $k) {
                $o .= '<option value="' . self::h($k) . '"' . ($k === $cur ? ' selected' : '') . '>' . self::h(Api::LABELS[$k]) . '</option>';
            }
            return '<select name="' . $name . '">' . $o . '</select>';
        };
        $prices = '';
        foreach ($tp as $p => [$a, $b]) {
            $prices .= '<div class="row3"><span>' . self::h(Api::LABELS[$p]) . '</span><input name="price_' . $p . '_in" inputmode="decimal" value="' . self::h($a) . '" aria-label="in">'
                . '<input name="price_' . $p . '_out" inputmode="decimal" value="' . self::h($b) . '" aria-label="out"></div>';
        }
        $rates = '';
        foreach (Pricing::RATES as $m => $r) {
            $rates .= '<tr><td>' . self::h($m) . '</td><td class="num">' . implode('</td><td class="num">', array_map(fn($x) => number_format($x, 2), $r)) . '</td></tr>';
        }
        $form = $this->form('settings_save',
            '<label>Exchange rate (pesos per US dollar)<input name="usd_php" inputmode="decimal" value="' . self::h(Api::usdPhp($this->db)) . '"></label>'
            . '<h3>AI pictures (AI Photo Fun and online strip looks)</h3><div class="row2"><label>Service' . $sel('image_provider', ['gemini', 'openai'], $c['image_provider']) . '</label>'
            . '<label>Model<input name="image_model" value="' . self::h($c['image_model']) . '"></label></div>'
            . '<h3>Smart roast (receipt jokes)</h3><div class="row2"><label>Service' . $sel('vision_provider', ['anthropic', 'openai', 'deepseek'], $c['vision_provider']) . '</label>'
            . '<label>Model<input name="vision_model" value="' . self::h($c['vision_model']) . '"></label></div>'
            . '<h3>Smart roast prices (US$ per 1 million tokens: in, out)</h3>' . $prices
            . '<button class="primary">Save settings</button>');
        $body = $this->warnings() . '<div class="card"><h1>AI keys</h1><p class="muted">Keys are kept encrypted on this server. Booths never receive them: every AI call goes through this server.</p>' . $keys . '</div>'
            . '<div class="card"><h2>Prices and models</h2>' . $form . '</div>'
            . '<div class="card"><h2>Picture price list</h2><p class="muted">US$ per 1 million tokens, from the Google and OpenAI pricing pages read ' . Pricing::RATES_READ_ON . '. Only these picture models can be used, because only they can be charged.</p>'
            . '<table><tr><th>Model</th><th class="num">Text in</th><th class="num">Photo in</th><th class="num">Text out</th><th class="num">Picture out</th></tr>' . $rates . '</table></div>';
        return new Response(200, $this->headers(), $this->page('Keys and prices', $body));
    }

    private function costsPage(): Response
    {
        $now = $this->booths->now();
        $month = $now->format('Y-m');
        $today = $now->format('Y-m-d');
        $sum = fn(string $where, array $args) => $this->db->one("SELECT COUNT(*) n, COALESCE(SUM(picture),0) pics, COALESCE(SUM(usd),0) usd, COALESCE(SUM(php),0) php FROM calls WHERE $where", $args);
        $t = $sum('day = ?', [$today]);
        $m = $sum('day LIKE ?', [$month . '-%']);
        $rate = Api::usdPhp($this->db);
        $top = '<div class="card"><h1>Real AI cost</h1><p class="muted">From the token numbers each AI answer sends back, at the list prices and your rate of ' . self::h($rate) . ' pesos per US dollar. "Charged" is what the booths\' loads paid (cost x each booth\'s multiplier).</p>'
            . '<div class="stats"><div><b>' . self::peso($t['usd'] * $rate) . '</b><span>real cost today, ' . (int)$t['n'] . ' paid call(s)</span></div>'
            . '<div><b>' . self::peso($m['usd'] * $rate) . '</b><span>real cost this month, ' . (int)$m['pics'] . ' picture(s)</span></div>'
            . '<div><b>' . self::peso($m['php']) . '</b><span>charged to loads this month</span></div></div></div>';
        $rows = '';
        foreach ($this->db->all("SELECT b.name, c.part, COUNT(*) n, SUM(c.picture) pics, SUM(c.usd) usd, SUM(c.php) php FROM calls c JOIN booths b ON b.id = c.booth_id WHERE c.day LIKE ? GROUP BY b.name, c.part ORDER BY b.name, c.part", [$month . '-%']) as $r) {
            $rows .= '<tr><td>' . self::h($r['name']) . '</td><td>' . self::h($this->partLabel($r['part'])) . '</td><td class="num">' . (int)$r['n'] . '</td><td class="num">' . (int)$r['pics']
                . '</td><td class="num">' . self::peso($r['usd'] * $rate) . '</td><td class="num">' . self::peso($r['php']) . '</td></tr>';
        }
        $by = '<div class="card"><h2>This month by booth and part</h2>' . ($rows ? '<table><tr><th>Booth</th><th>Part</th><th class="num">Paid calls</th><th class="num">Pictures</th><th class="num">Real cost</th><th class="num">Charged</th></tr>' . $rows . '</table>' : '<p class="muted">No paid AI calls this month.</p>') . '</div>';
        $recent = '';
        foreach ($this->db->all('SELECT c.*, b.name FROM calls c JOIN booths b ON b.id = c.booth_id ORDER BY c.id DESC LIMIT 60') as $c) {
            $recent .= '<tr><td>' . self::h(substr($c['at'], 5, 11)) . '</td><td>' . self::h($c['name']) . '</td><td>' . self::h($this->partLabel($c['part'])) . '</td><td>' . self::h($c['model'])
                . '</td><td class="num">' . number_format((int)$c['in_text'] + (int)$c['in_image']) . '</td><td class="num">' . number_format((int)$c['out_text']) . '</td><td class="num">' . number_format((int)$c['out_image'])
                . '</td><td class="num">' . self::peso($c['usd'] * $rate) . '</td></tr>';
        }
        $last = '<div class="card"><h2>Last 60 paid calls</h2>' . ($recent ? '<div class="wide"><table><tr><th>When</th><th>Booth</th><th>Part</th><th>Model</th><th class="num">In</th><th class="num">Thinking / text</th><th class="num">Picture</th><th class="num">Real cost</th></tr>' . $recent . '</table></div>' : '<p class="muted">None yet.</p>') . '</div>';
        return new Response(200, $this->headers(), $this->page('AI cost', $top . $by . $last));
    }
}
