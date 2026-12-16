<?php
declare(strict_types=1);

// Tests of the supplier server. Run: php server/tests/run.php   (no network: a fake AI service answers)
require __DIR__ . '/../src/App.php';

$GLOBALS['fails'] = 0;
$GLOBALS['count'] = 0;
function ok($cond, string $what): void
{
    $GLOBALS['count']++;
    if (!$cond) {
        $GLOBALS['fails']++;
        $bt = debug_backtrace()[0];
        fwrite(STDOUT, "FAIL line {$bt['line']}: $what\n");
    }
}
function test(string $name, callable $fn): void
{
    try {
        $fn();
    } catch (Throwable $e) {
        $GLOBALS['fails']++;
        fwrite(STDOUT, "ERROR in $name: " . get_class($e) . ': ' . $e->getMessage() . ' (' . basename($e->getFile()) . ':' . $e->getLine() . ")\n");
    }
}

const KEY_G = 'AIzaFAKEgeminiKEY1234567890abcd';
const KEY_A = 'sk-ant-FAKEanthropicKEY1234567890';

final class Fake
{
    public array $calls = [];
    public array $next = [];
    public function __invoke(string $method, string $url, array $headers, string $body, int $timeout): array
    {
        $this->calls[] = compact('method', 'url', 'headers', 'body', 'timeout');
        return array_shift($this->next) ?? [200, '{}', 'application/json'];
    }
}

function geminiReply(): string
{
    return json_encode(['candidates' => [['content' => ['parts' => [['inlineData' => ['mimeType' => 'image/png', 'data' => base64_encode('PNGDATA')]]]]]],
        'usageMetadata' => ['promptTokenCount' => 1290, 'candidatesTokenCount' => 1120, 'thoughtsTokenCount' => 200,
            'promptTokensDetails' => [['modality' => 'TEXT', 'tokenCount' => 32], ['modality' => 'IMAGE', 'tokenCount' => 1258]],
            'candidatesTokensDetails' => [['modality' => 'IMAGE', 'tokenCount' => 1120]]]]);
}

function makeApp(?Fake &$fake = null, array $cfg = [], ?DateTimeImmutable &$now = null): App
{
    $fake = new Fake();
    $now = new DateTimeImmutable('2026-12-15 10:00:00', new DateTimeZone('Asia/Manila'));
    $clock = function () use (&$now) { return $now; };
    $config = $cfg + ['app_key' => base64_encode(str_repeat('k', 32)), 'admin_hash' => password_hash('correct horse 1', PASSWORD_DEFAULT),
        'data_dir' => '/nonexistent', 'upstream_timeout' => 50, 'https_only' => true];
    return new App($config, new Db(':memory:'), $fake, $clock);
}

function apiReq(string $code, string $method, string $path, ?array $json = null, bool $https = true): Request
{
    return new Request($method, $path, [], ['authorization' => 'Bearer ' . $code, 'content-type' => 'application/json'],
        $json === null ? '' : json_encode($json), [], [], '1.2.3.4', $https);
}

function aiBody(string $provider, string $path, array|string $body, string $part = 'aifun', string $ctype = 'application/json'): array
{
    return ['provider' => $provider, 'method' => 'POST', 'path' => $path, 'part' => $part, 'content_type' => $ctype,
        'body_b64' => base64_encode(is_string($body) ? $body : json_encode($body))];
}

function saveKey(App $app, string $prov, string $key): void
{
    $keys = $app->db->setting('keys', []);
    $c = new Crypto($app->config['app_key']);
    $keys[$prov] = $c->seal($key);
    $app->db->setSetting('keys', $keys);
}

// ---------------- pricing ----------------
test('pricing', function () {
    $d = json_decode(geminiReply(), true);
    $u = Pricing::imageUsage($d, 'gemini');
    ok($u === ['in_text' => 32, 'in_image' => 1258, 'out_text' => 200, 'out_image' => 1120], 'gemini usage split ' . json_encode($u));
    // same numbers as app/aispend.py: (32*0.5 + 1258*0.5 + 200*3 + 1120*60) / 1e6
    ok(abs(Pricing::imageUsd('gemini-3.1-flash-image', $u) - 0.068445) < 1e-9, 'gemini cost');
    ok(Pricing::ratesFor('gemini-3.1-flash-image-preview') !== null, 'preview name priced');
    ok(Pricing::ratesFor('gemini-3.1-flash-image-x') === Pricing::RATES['gemini-3.1-flash-image'], 'longest name wins');
    ok(Pricing::ratesFor('gemini-3.1-flash-lite-image') === Pricing::RATES['gemini-3.1-flash-lite-image'], 'lite not taken as flash');
    ok(Pricing::ratesFor('cheap-model') === null, 'unknown model');
    $o = ['usage' => ['input_tokens' => 500, 'output_tokens' => 4200, 'input_tokens_details' => ['image_tokens' => 400],
        'output_tokens_details' => ['text_tokens' => 200]], 'data' => [['b64_json' => 'x']]];
    ok(Pricing::imageUsage($o, 'openai') === ['in_text' => 100, 'in_image' => 400, 'out_text' => 200, 'out_image' => 4000], 'openai usage');
    ok(Pricing::hasPicture($o) && Pricing::hasPicture($d) && !Pricing::hasPicture(['candidates' => []]), 'picture found');
    ok(Pricing::imageUsage(['usageMetadata' => ['promptTokenCount' => true]], 'gemini') === null, 'bool tokens ignored');
    ok(Pricing::textUsage(['usage' => ['input_tokens' => 1500, 'output_tokens' => 120]], 'anthropic')['in_text'] === 1500, 'anthropic tokens');
    ok(Pricing::textUsage(['usage' => ['prompt_tokens' => 900, 'completion_tokens' => 80]], 'deepseek')['out_text'] === 80, 'deepseek tokens');
    ok(Pricing::textUsd(Pricing::TEXT_PRICES, 'anthropic', ['in_text' => 1000000, 'out_text' => 1000000]) == 0.6, 'text cost');
});

// ---------------- booths and load ----------------
test('booths', function () {
    $app = makeApp($fake);
    $b = $app->booths;
    [$id, $code] = $b->add('Booth 1');
    ok(preg_match('/^RNF-([A-HJ-NP-Z2-9]{4}-){4}[A-HJ-NP-Z2-9]{4}$/', $code) === 1, 'code shape ' . $code);
    ok($b->byCode($code)['id'] == $id && $b->byCode(strtolower($code))['id'] == $id, 'code found, any case');
    ok($b->byCode('RNF-NOPE') === null && $b->byCode('') === null, 'wrong code');
    $row = $app->db->one('SELECT * FROM booths WHERE id = ?', [$id]);
    ok(!str_contains(json_encode($row), $code) && $row['code_end'] === substr($code, -4), 'only the hash is kept');
    foreach (['', '<b>', str_repeat('x', 61), 'a"b'] as $bad) {
        try { $b->add($bad); ok(false, "bad name taken: $bad"); } catch (InvalidArgumentException) { ok(true, ''); }
    }
    try { $b->add('Booth 1'); ok(false, 'same name twice'); } catch (InvalidArgumentException) { ok(true, ''); }
    ok($b->load($id, '500') == 500.0 && $b->load($id, '1,000.50') == 1500.5, 'loads add up');
    foreach ([0, -5, 'abc', true, 1000001, 'NaN', ''] as $bad) {
        try { $b->load($id, $bad); ok(false, 'bad load ' . var_export($bad, true)); } catch (InvalidArgumentException) { ok(true, ''); }
    }
    $b->setOptions($id, ['markup' => 1.5]);
    $r = $b->charge($id, 'aifun', 'gemini', 'gemini-3.1-flash-image', ['out_image' => 1000], 0.1, true, 60.0);
    ok($r['php'] == 9.0, 'charge = usd x rate x multiplier: ' . $r['php']);
    $after = $b->get($id);
    ok($after['balance'] == 1491.5 && $after['pictures'] == 1 && $after['charges'] == 1, 'balance taken');
    $b->charge($id, 'roast', 'anthropic', 'claude', ['in_text' => 10], 0.01, false, 60.0);
    ok($b->get($id)['pictures'] == 1, 'Smart roast is not a picture');
    $v = $b->publicView($b->get($id));
    ok(!array_key_exists('markup', $v) && !array_key_exists('used', $v) && !array_key_exists('pic_used', $v), 'client view has no cost');
    ok($v['rates']['picture_php'] == 9.0 && $v['rates']['roast_php'] == 0.9 && $v['rates']['estimate'] === false, 'client sees the price of one picture and one roast: ' . json_encode($v['rates']));
    $id2 = $b->add('Booth 2')[0];
    $b->setOptions($id2, ['markup' => 3]);
    $r2 = $b->publicView($b->get($id2))['rates'];
    ok($r2['picture_php'] == 18.0 && $r2['roast_php'] == 1.8 && $r2['estimate'] === true, 'new booth gets an estimate with its own multiplier: ' . json_encode($r2));
    $b->delete($id2);
    ok($v['pictures_left'] === 165, 'pictures left ' . json_encode($v['pictures_left']));
    ok($b->setBalance($id, 0) == 0.0 && Booths::blocked($b->get($id)), 'empty load blocks');
    $b->setOptions($id, ['stop_empty' => false]);
    ok(!Booths::blocked($b->get($id)), 'pause off: not blocked');
    $new = $b->newCode($id);
    ok($b->byCode($code) === null && $b->byCode($new)['id'] == $id, 'new code replaces the old one');
    try { $b->setOptions($id, ['markup' => 0]); ok(false, 'markup 0'); } catch (InvalidArgumentException) { ok(true, ''); }
    $b->delete($id);
    ok($app->db->one('SELECT COUNT(*) n FROM loads')['n'] == 0, 'delete removes the history');
});

// ---------------- booth API ----------------
test('api basics', function () {
    $app = makeApp($fake);
    [$id, $code] = $app->booths->add('Booth 1');
    $r = $app->handle(apiReq($code, 'GET', '/api/v1/health', null, false));
    ok($r->status === 403, 'plain http refused');
    ok($app->handle(apiReq('x', 'GET', '/api/v1/health'))->status === 200, 'health needs no code');
    ok($app->handle(apiReq('RNF-WRONG', 'GET', '/api/v1/config'))->status === 401, 'wrong code 401');
    saveKey($app, 'gemini', KEY_G);
    $r = $app->handle(apiReq($code, 'GET', '/api/v1/config'));
    $j = json_decode($r->body, true);
    ok($r->status === 200 && $j['providers_ready']['gemini'] === true && $j['providers_ready']['openai'] === false, 'config');
    ok(!str_contains($r->body, KEY_G) && !str_contains($r->body, substr(KEY_G, -4)), 'config holds no key');
    ok($j['choices']['image_model'] === 'gemini-3.1-flash-image' && $j['wallet']['balance_php'] == 0, 'choices and wallet');
    ok($app->booths->get($id)['last_seen'] !== '', 'last seen noted');
});

test('api picture call', function () {
    $app = makeApp($fake);
    [$id, $code] = $app->booths->add('Booth 1');
    saveKey($app, 'gemini', KEY_G);
    $app->db->setSetting('usd_php', 60.0);
    $req = aiBody('gemini', '/v1beta/models/gemini-3.1-flash-image:generateContent', ['contents' => [['parts' => [['text' => 'hi']]]]]);
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 402 && count($fake->calls) === 0, 'no load: refused before any AI call');
    $app->booths->load($id, 100);
    $fake->next[] = [200, geminiReply(), 'application/json; charset=UTF-8'];
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 200 && $r->body === geminiReply(), 'answer handed back unchanged');
    $c = $fake->calls[0];
    ok($c['url'] === 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-image:generateContent', 'right address');
    ok($c['headers']['x-goog-api-key'] === KEY_G && $c['body'] === json_encode(['contents' => [['parts' => [['text' => 'hi']]]]]), 'key added, body as sent');
    ok($c['timeout'] === 50, 'timeout from config');
    $b = $app->booths->get($id);
    ok(abs((float)$b['balance'] - (100 - round(0.068445 * 60, 4))) < 1e-6, 'real cost taken: ' . $b['balance']);
    $w = json_decode($r->headers['X-RNF-Wallet'], true);
    ok($w['balance_php'] == round((float)$b['balance'], 2) && $r->headers['X-RNF-Charged'] === '1', 'wallet header');
    ok(!str_contains(implode('', array_map('strval', $r->headers)), 'usd'), 'no cost in headers');
    $call = $app->db->one('SELECT * FROM calls');
    ok($call['part'] === 'aifun' && $call['picture'] == 1 && $call['in_image'] == 1258, 'call recorded');
    ok(!str_contains(json_encode($app->db->all('SELECT * FROM calls')), 'hi'), 'no prompt kept');
});

test('api refusals', function () {
    $app = makeApp($fake);
    [$id, $code] = $app->booths->add('Booth 1');
    $app->booths->load($id, 100);
    saveKey($app, 'gemini', KEY_G);
    $send = fn($body) => $app->handle(apiReq($code, 'POST', '/api/v1/ai', $body));
    $bad = [
        aiBody('gemini', '/v1beta/models/x:generateContent?alt=sse', '{}'),
        aiBody('gemini', '/v1beta/../v1/files', '{}'),
        aiBody('gemini', '/v1beta/files', '{}'),
        aiBody('gemini', '/v1/models/gemini-3.1-flash-image:streamGenerateContent', '{}'),
        aiBody('openai', '/v1/files', '{}'),
        aiBody('anthropic', '/v1/complete', '{}'),
        ['provider' => 'gemini', 'method' => 'DELETE', 'path' => '/v1beta/interactions', 'part' => 'aifun', 'body_b64' => base64_encode('{}')],
    ];
    foreach ($bad as $b) {
        ok($send($b)->status === 403, 'not allowed: ' . $b['path']);
    }
    ok($send(aiBody('evil', '/x', '{}'))->status === 400, 'unknown provider');
    ok($send(aiBody('gemini', '/v1beta/interactions', '{}', 'art'))->status === 400, 'unknown part');
    ok($send(aiBody('gemini', '/v1beta/interactions', '{}', 'aifun', "text/html"))->status === 400, 'odd content type');
    ok($send(aiBody('gemini', '/v1beta/interactions', '{"model":"cheap-model"}'))->status === 403, 'unpriced picture model refused');
    ok($send(aiBody('gemini', '/v1beta/interactions', '{"input":1}'))->status === 400, 'model must be readable');
    ok(count($fake->calls) === 0, 'none of these reached the AI service');
    ok($send(aiBody('openai', '/v1/images/edits', "--b\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\ngpt-image-2.5-sunburst\r\n--b--", 'aifun', 'multipart/form-data; boundary=b'))->status === 503, 'no OpenAI key: 503');
    $app->booths->setOptions($id, ['active' => false]);
    ok($send(aiBody('gemini', '/v1beta/interactions', '{"model":"gemini-3.1-flash-image"}'))->status === 403, 'booth off');
    $app->booths->setOptions($id, ['active' => true]);
    $r = $app->handle(new Request('POST', '/api/v1/ai', [], ['authorization' => 'Bearer ' . $code, 'x-rnf-too-large' => '1'], '', [], [], '', true));
    ok($r->status === 413, 'too large');
    ok($app->handle(apiReq($code, 'POST', '/api/v1/other', []))->status === 404, 'unknown address');
});

test('api upstream results', function () {
    $app = makeApp($fake);
    [$id, $code] = $app->booths->add('Booth 1');
    $app->booths->load($id, 100);
    saveKey($app, 'gemini', KEY_G);
    saveKey($app, 'anthropic', KEY_A);
    $req = aiBody('gemini', '/v1beta/interactions', '{"model":"gemini-3.1-flash-image"}');
    $fake->next[] = [429, '{"error":{"code":429,"message":"quota"}}', 'application/json'];
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 429 && str_contains($r->body, 'quota') && $app->booths->get($id)['balance'] == 100, 'refused call: passed on, free');
    ok(!isset($r->headers['X-RNF-Server-Error']), 'service error is not marked as a server error');
    $fake->next[] = [0, 'timeout', ''];
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 504 && isset($r->headers['X-RNF-Server-Error']), 'timeout 504');
    // Smart roast through Claude, priced with the supplier's text prices
    $app->db->setSetting('usd_php', 50.0);
    $app->db->setSetting('text_prices', ['anthropic' => [1.0, 5.0]]);
    $fake->next[] = [200, json_encode(['content' => [['type' => 'text', 'text' => 'x']], 'usage' => ['input_tokens' => 2000, 'output_tokens' => 200]]), 'application/json'];
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', aiBody('anthropic', '/v1/messages', '{"model":"claude-haiku-5-5"}', 'roast') + ['anthropic_version' => '2023-06-01']));
    $c = end($fake->calls);
    ok($r->status === 200 && $c['headers']['x-api-key'] === KEY_A && $c['headers']['anthropic-version'] === '2023-06-01', 'Claude call');
    ok(abs($app->booths->get($id)['balance'] - (100 - 0.15)) < 1e-6, 'roast cost (2000*1 + 200*5)/1e6*50 = 0.15');
    ok($app->booths->get($id)['pictures'] == 0, 'roast not counted as picture');
    // a picture model answer without usage is not charged but still handed back
    $fake->next[] = [200, '{"candidates":[]}', 'application/json'];
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 200 && $r->headers['X-RNF-Charged'] === '0', 'no usage: not charged');
    // less load left than one average picture: pictures stop, Smart roast still works
    $fake->next[] = [200, geminiReply(), 'application/json'];
    ok($app->handle(apiReq($code, 'POST', '/api/v1/ai', $req))->status === 200, 'one picture made');
    $each = $app->booths->get($id)['pic_used'] / $app->booths->get($id)['pictures'];
    $app->booths->setBalance($id, round($each / 2, 2));
    $n = count($fake->calls);
    $r = $app->handle(apiReq($code, 'POST', '/api/v1/ai', $req));
    ok($r->status === 402 && str_contains($r->body, 'not enough') && count($fake->calls) === $n, 'too little for a picture');
    $v = $app->booths->publicView($app->booths->get($id));
    ok($v['pictures_blocked'] && !$v['blocked'], 'client view: pictures paused, load not empty');
    $fake->next[] = [200, json_encode(['usage' => ['input_tokens' => 10, 'output_tokens' => 10]]), 'application/json'];
    ok($app->handle(apiReq($code, 'POST', '/api/v1/ai', aiBody('anthropic', '/v1/messages', '{"model":"claude-haiku-5-5"}', 'roast')))->status === 200, 'roast still allowed');
    // load runs out mid-way (before any average is known): the call already made finishes, the next is refused
    $app->db->run('UPDATE booths SET pictures = 0, pic_used = 0 WHERE id = ?', [$id]);
    $app->booths->setBalance($id, 0.5);
    $fake->next[] = [200, geminiReply(), 'application/json'];
    ok($app->handle(apiReq($code, 'POST', '/api/v1/ai', $req))->status === 200, 'last picture finishes');
    ok($app->booths->get($id)['balance'] < 0, 'balance may go a little below zero');
    $n = count($fake->calls);
    ok($app->handle(apiReq($code, 'POST', '/api/v1/ai', $req))->status === 402 && count($fake->calls) === $n, 'then refused');
});

test('api rate limit', function () {
    $app = makeApp($fake);
    [, $code] = $app->booths->add('Booth 1');
    $codes = [];
    for ($i = 0; $i < Api::PER_MINUTE + 2; $i++) {
        $codes[] = $app->handle(apiReq($code, 'GET', '/api/v1/config'))->status;
    }
    ok($codes[Api::PER_MINUTE - 1] === 200 && end($codes) === 429, 'over the limit: 429');
});

// ---------------- supplier pages ----------------
function page(App $app, string $method, string $path, array $post = [], ?string $cookie = null, array $query = []): Response
{
    return $app->handle(new Request($method, $path, $query, [], '', $post, $cookie ? [Panel::COOKIE => $cookie] : [], '5.6.7.8', true));
}

function signIn(App $app): array
{
    $r = page($app, 'POST', '/login', ['password' => 'correct horse 1']);
    preg_match('/rnf_s=([a-f0-9]{64})/', (string)$r->headers['Set-Cookie'][0], $m);
    $cookie = $m[1] ?? '';
    $html = page($app, 'GET', '/', [], $cookie)->body;
    preg_match('/name="csrf" value="([a-f0-9]+)"/', $html, $m);
    return [$cookie, $m[1] ?? ''];
}

test('panel sign-in', function () {
    $app = makeApp($fake, [], $now);
    ok(page($app, 'GET', '/')->status === 303, 'needs sign-in');
    ok(page($app, 'GET', '/settings')->headers['Location'] === '/login', 'settings needs sign-in');
    $r = page($app, 'POST', '/login', ['password' => 'nope']);
    ok($r->status === 403 && !isset($r->headers['Set-Cookie']), 'wrong password');
    for ($i = 0; $i < 4; $i++) {
        page($app, 'POST', '/login', ['password' => 'nope']);
    }
    $r = page($app, 'POST', '/login', ['password' => 'correct horse 1']);
    ok($r->status === 429, 'locked after 5 wrong tries, even with the right one');
    $now = $now->modify('+61 seconds');
    $r = page($app, 'POST', '/login', ['password' => 'correct horse 1']);
    $ck = (string)($r->headers['Set-Cookie'][0] ?? '');
    ok($r->status === 303 && str_contains($ck, 'HttpOnly') && str_contains($ck, 'Secure') && str_contains($ck, 'SameSite=Strict'), 'signed in, safe cookie');
    $page = page($app, 'GET', '/login');
    ok(str_contains($page->headers['Content-Security-Policy'], "frame-ancestors 'none'") && $page->headers['X-Frame-Options'] === 'DENY', 'safety headers');
    ok(page($app, 'GET', '/', [], str_repeat('a', 64))->status === 303, 'made-up cookie refused');
    $now = $now->modify('+31 minutes');
    preg_match('/rnf_s=([a-f0-9]{64})/', $ck, $m);
    ok(page($app, 'GET', '/', [], $m[1])->status === 303, 'signed out after 30 idle minutes');
});

test('panel booths and keys', function () {
    $app = makeApp($fake);
    [$ck, $csrf] = signIn($app);
    ok($csrf !== '', 'csrf on page');
    $r = page($app, 'POST', '/action', ['do' => 'booth_add', 'name' => 'Booth 1'], $ck);
    ok($r->status === 403, 'no csrf: refused');
    $r = page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'booth_add', 'name' => 'Booth 1'], $ck);
    ok($r->status === 303 && str_starts_with($r->headers['Location'], '/booth?id='), 'booth added');
    $id = (int)substr($r->headers['Location'], 10);
    $html = page($app, 'GET', '/booth', [], $ck, ['id' => $id])->body;
    ok(preg_match('/(RNF-[A-Z2-9\-]{24})/', $html, $m) === 1, 'code shown once');
    $code = $m[1];
    ok($app->booths->byCode($code)['id'] == $id, 'shown code works');
    ok(!str_contains(page($app, 'GET', '/booth', [], $ck, ['id' => $id])->body, $code), 'not shown again');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'load_add', 'id' => $id, 'php' => '500'], $ck);
    ok($app->booths->get($id)['balance'] == 500, 'load added from the page');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'load_add', 'id' => $id, 'php' => '-5'], $ck);
    ok(str_contains(page($app, 'GET', '/booth', [], $ck, ['id' => $id])->body, 'msg err'), 'bad amount shows an error');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'booth_save', 'id' => $id, 'name' => 'Booth A', 'markup' => '1.25', 'active' => '1'], $ck);
    $b = $app->booths->get($id);
    ok($b['name'] === 'Booth A' && $b['markup'] == 1.25 && $b['stop_empty'] == 0 && $b['active'] == 1, 'options saved');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'booth_add', 'name' => '<script>x</script>'], $ck);
    ok(count($app->booths->list()) === 1, 'unsafe name refused');
    // keys
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'key_save', 'provider' => 'gemini', 'key' => KEY_G], $ck);
    $raw = json_encode($app->db->all('SELECT * FROM settings'));
    ok(!str_contains($raw, KEY_G), 'key stored encrypted');
    ok($app->api->key('gemini') === KEY_G, 'key opens again');
    foreach (['/', '/settings', '/costs', '/booth'] as $p) {
        $body = page($app, 'GET', $p, [], $ck, ['id' => $id])->body;
        ok(!str_contains($body, KEY_G) && !str_contains($body, substr(KEY_G, 0, 12)), "no key on $p");
    }
    ok(str_contains(page($app, 'GET', '/settings', [], $ck)->body, 'ends in ' . substr(KEY_G, -4)), 'key end shown');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'key_save', 'provider' => 'gemini', 'key' => 'short'], $ck);
    ok($app->api->key('gemini') === KEY_G, 'bad key does not replace the saved one');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'key_remove', 'provider' => 'gemini'], $ck);
    ok($app->api->key('gemini') === null, 'key removed');
    // settings
    $s = ['csrf' => $csrf, 'do' => 'settings_save', 'usd_php' => '64.07', 'image_provider' => 'gemini', 'image_model' => 'gemini-2.5-flash-image',
        'vision_provider' => 'deepseek', 'vision_model' => 'deepseek-flash'];
    foreach (['anthropic', 'openai', 'deepseek'] as $p) {
        $s["price_{$p}_in"] = '0.5';
        $s["price_{$p}_out"] = '2';
    }
    page($app, 'POST', '/action', $s, $ck);
    ok(Api::usdPhp($app->db) == 64.07 && Api::choices($app->db)['vision_provider'] === 'deepseek' && Api::textPrices($app->db)['openai'] === [0.5, 2.0], 'settings saved');
    page($app, 'POST', '/action', ['image_model' => 'cheap-model'] + $s, $ck);
    ok(Api::choices($app->db)['image_model'] === 'gemini-2.5-flash-image', 'unpriced picture model refused');
    page($app, 'POST', '/action', ['usd_php' => '0'] + $s, $ck);
    ok(Api::usdPhp($app->db) == 64.07, 'bad rate refused');
    // costs page shows a charged call
    $app->booths->charge($id, 'aifun', 'gemini', 'gemini-3.1-flash-image', ['out_image' => 1000], 0.06, true, 64.07);
    $costs = page($app, 'GET', '/costs', [], $ck)->body;
    ok(str_contains($costs, 'Booth A') && str_contains($costs, 'AI Photo Fun'), 'cost page lists the call');
    // delete needs the word
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'booth_delete', 'id' => $id, 'confirm' => 'yes'], $ck);
    ok(count($app->booths->list()) === 1, 'delete needs DELETE');
    page($app, 'POST', '/action', ['csrf' => $csrf, 'do' => 'booth_delete', 'id' => $id, 'confirm' => 'DELETE'], $ck);
    ok(count($app->booths->list()) === 0, 'deleted');
    $r = page($app, 'POST', '/logout', ['csrf' => $csrf], $ck);
    ok($r->status === 303 && page($app, 'GET', '/', [], $ck)->status === 303, 'logged out');
});

// ---------------- setup command ----------------
test('setup', function () {
    $dir = sys_get_temp_dir() . '/rnf-setup-' . bin2hex(random_bytes(4));
    mkdir($dir);
    $env = 'RNF_SUPPLIER_CONFIG=' . escapeshellarg("$dir/config.local.php") . ' RNF_SUPPLIER_DATA=' . escapeshellarg("$dir/data")
        . ' RNF_SETUP_PASSWORD=' . escapeshellarg('a long test password');
    exec("$env php " . escapeshellarg(__DIR__ . '/../bin/setup.php') . ' 2>&1', $out, $code);
    ok($code === 0, 'setup ran: ' . implode(' | ', $out));
    ok((fileperms("$dir/config.local.php") & 0777) === 0600, 'config only for this account');
    $c = App::loadConfig("$dir/config.local.php");
    ok(password_verify('a long test password', $c['admin_hash']) && strlen(base64_decode($c['app_key'])) === 32, 'config content');
    ok(is_file("$dir/data/supplier.sqlite") && is_file("$dir/data/.htaccess"), 'database made, web kept out');
    exec("$env php " . escapeshellarg(__DIR__ . '/../bin/setup.php') . ' 2>&1', $out2, $code2);
    ok($c == App::loadConfig("$dir/config.local.php"), 'second run changes nothing');
    exec("rm -rf " . escapeshellarg($dir));
});

fwrite(STDOUT, ($GLOBALS['fails'] ? "FAILED: {$GLOBALS['fails']}" : 'All passed') . " ({$GLOBALS['count']} checks)\n");
exit($GLOBALS['fails'] ? 1 : 0);
