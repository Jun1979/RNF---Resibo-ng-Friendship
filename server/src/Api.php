<?php
declare(strict_types=1);

/**
 * What a booth may ask: its load and the supplier's choices (GET /api/v1/config), and one AI call
 * (POST /api/v1/ai). The server adds the supplier's key, sends the call to the AI service, takes the
 * real cost from the booth's load and hands the answer back unchanged. Only known AI addresses are allowed,
 * so the server is never an open relay. No photo, prompt or answer is written to disk or to the log.
 */
final class Api
{
    public const PROVIDERS = ['gemini', 'openai', 'anthropic', 'deepseek'];
    public const LABELS = ['gemini' => 'Gemini (Google)', 'openai' => 'OpenAI', 'anthropic' => 'Claude (Anthropic)',
        'deepseek' => 'DeepSeek'];
    public const HOSTS = ['gemini' => 'https://generativelanguage.googleapis.com', 'openai' => 'https://api.openai.com',
        'anthropic' => 'https://api.anthropic.com', 'deepseek' => 'https://api.deepseek.com'];
    public const PARTS = ['aifun', 'look', 'test', 'roast'];
    public const MAX_BODY = 9000000;          // decoded request to the AI service (a shrunk photo is well under this)
    public const MAX_REPLY = 30000000;
    public const PER_MINUTE = 30;
    public const DEFAULTS = ['image_provider' => 'gemini', 'image_model' => 'gemini-3.1-flash-image',
        'vision_provider' => 'anthropic', 'vision_model' => 'claude-haiku-5-5'];

    /** @var callable */
    private $send;

    public function __construct(private array $config, private Db $db, private Booths $booths,
                                private ?Crypto $crypto, callable $send, private array $hosts = self::HOSTS)
    {
        $this->send = $send;
    }

    // ---- settings the supplier keeps on the server ----

    public static function usdPhp(Db $db): float
    {
        $v = $db->setting('usd_php', 58.0);
        return (is_numeric($v) && (float)$v > 0) ? (float)$v : 58.0;
    }

    public static function textPrices(Db $db): array
    {
        $out = Pricing::TEXT_PRICES;
        $saved = $db->setting('text_prices', []);
        foreach (is_array($saved) ? $saved : [] as $p => $pr) {
            if (isset($out[$p]) && is_array($pr) && count($pr) === 2 && is_numeric($pr[0]) && is_numeric($pr[1])
                && $pr[0] >= 0 && $pr[1] >= 0) {
                $out[$p] = [(float)$pr[0], (float)$pr[1]];
            }
        }
        return $out;
    }

    public static function choices(Db $db): array
    {
        $out = self::DEFAULTS;
        $saved = $db->setting('choices', []);
        foreach (is_array($saved) ? $saved : [] as $k => $v) {
            if (isset($out[$k]) && is_string($v) && $v !== '') {
                $out[$k] = $v;
            }
        }
        return $out;
    }

    public function key(string $provider): ?string
    {
        $keys = $this->db->setting('keys', []);
        $sealed = is_array($keys) ? ($keys[$provider] ?? null) : null;
        return (is_string($sealed) && $this->crypto) ? $this->crypto->open($sealed) : null;
    }

    // ---- requests ----

    public function handle(Request $r): Response
    {
        if (!empty($this->config['https_only']) && !$r->https) {
            return Response::error(403, 'https_only', 'Use the https:// address of the supplier server.');
        }
        if ($r->path === '/api/v1/health') {
            return Response::json(200, ['ok' => true, 'service' => 'rnf-supplier']);
        }
        $auth = $r->header('authorization');
        $booth = str_starts_with($auth, 'Bearer ') ? $this->booths->byCode(substr($auth, 7)) : null;
        if (!$booth) {
            usleep(300000);                    // slows down guessing of booth codes
            return Response::error(401, 'bad_code', 'Unknown booth code. Ask your booth supplier for the right code.');
        }
        $id = (int)$booth['id'];
        if (!$this->booths->hit($id, self::PER_MINUTE)) {
            return Response::error(429, 'too_many', 'Too many AI requests from this booth in one minute. Try again shortly.');
        }
        $this->booths->seen($id);
        if ($r->path === '/api/v1/config' && $r->method === 'GET') {
            return Response::json(200, $this->configFor($booth));
        }
        if ($r->path === '/api/v1/ai' && $r->method === 'POST') {
            return $this->ai($r, $booth);
        }
        return Response::error(404, 'not_found', 'Unknown address.');
    }

    private function configFor(array $booth): array
    {
        $ready = [];
        foreach (self::PROVIDERS as $p) {
            $ready[$p] = $this->key($p) !== null;
        }
        return ['wallet' => $this->booths->publicView($booth), 'choices' => self::choices($this->db),
            'providers_ready' => $ready];
    }

    /** Which AI address a call may go to, and what kind of call it is. Null: not allowed. */
    public static function route(string $provider, string $method, string $path): ?array
    {
        if (strlen($path) > 200 || str_contains($path, '..') || str_contains($path, '?') || str_contains($path, '#')) {
            return null;
        }
        $m = [];
        switch ($provider) {
            case 'gemini':
                if ($method === 'POST' && preg_match('#^/v1(beta)?/models/([A-Za-z0-9.\-]{1,80}):generateContent$#', $path, $m)) {
                    return ['kind' => 'image', 'model_from_path' => $m[2]];
                }
                if ($method === 'POST' && $path === '/v1beta/interactions') {
                    return ['kind' => 'image'];
                }
                return null;
            case 'openai':
                if ($method === 'POST' && $path === '/v1/images/edits') {
                    return ['kind' => 'image'];
                }
                if ($method === 'POST' && $path === '/v1/chat/completions') {
                    return ['kind' => 'text'];
                }
                if ($method === 'GET' && $path === '/v1/models') {
                    return ['kind' => 'free'];
                }
                return null;
            case 'anthropic':
                return ($method === 'POST' && $path === '/v1/messages') ? ['kind' => 'text'] : null;
            case 'deepseek':
                return ($method === 'POST' && $path === '/chat/completions') ? ['kind' => 'text'] : null;
        }
        return null;
    }

    /** The model a call really asks for, read from the call itself (never from what the booth says about it). */
    public static function modelOf(array $route, string $ctype, string $body): string
    {
        if (isset($route['model_from_path'])) {
            return $route['model_from_path'];
        }
        if (str_starts_with($ctype, 'multipart/form-data')) {
            if (preg_match('/name="model"\r\n\r\n([A-Za-z0-9.\-_:@]{1,80})\r\n/', $body, $m)) {
                return $m[1];
            }
            return '';
        }
        $j = json_decode($body, true);
        $model = is_array($j) ? ($j['model'] ?? '') : '';
        return (is_string($model) && preg_match('/^[A-Za-z0-9.\-_:@]{1,80}$/', $model)) ? $model : '';
    }

    private function ai(Request $r, array $booth): Response
    {
        if ($r->header('x-rnf-too-large') !== '' || strlen($r->body) > self::MAX_BODY * 1.4 + 2000) {
            return Response::error(413, 'too_large', 'The photo sent is too large.');
        }
        $in = json_decode($r->body, true);
        if (!is_array($in)) {
            return Response::error(400, 'bad_request', 'Unreadable request.');
        }
        $provider = (string)($in['provider'] ?? '');
        $method = strtoupper((string)($in['method'] ?? 'POST'));
        $path = (string)($in['path'] ?? '');
        $part = (string)($in['part'] ?? '');
        $ctype = (string)($in['content_type'] ?? 'application/json');
        if (!in_array($provider, self::PROVIDERS, true) || !in_array($part, self::PARTS, true)) {
            return Response::error(400, 'bad_request', 'Unknown AI service or booth part.');
        }
        $route = self::route($provider, $method, $path);
        if ($route === null) {
            return Response::error(403, 'not_allowed', 'This AI address is not allowed by the supplier server.');
        }
        if (!preg_match('#^(application/json|multipart/form-data; boundary=[A-Za-z0-9\'()+_,\-./:=?]{1,70})$#', $ctype)) {
            return Response::error(400, 'bad_request', 'Unknown content type.');
        }
        $body = '';
        if ($method !== 'GET') {
            $body = base64_decode((string)($in['body_b64'] ?? ''), true);
            if ($body === false || $body === '' || strlen($body) > self::MAX_BODY) {
                return Response::error(400, 'bad_request', 'The request body is missing or too large.');
            }
        }
        if (!$booth['active']) {
            return Response::error(403, 'booth_off', 'AI is turned off for this booth. Ask your booth supplier.');
        }
        $model = '';
        if ($route['kind'] !== 'free') {
            if (Booths::blocked($booth, $route['kind'] === 'image')) {
                return Response::error(402, 'load_used_up', (float)$booth['balance'] > 0
                    ? 'The AI load left is not enough for one more AI picture. Ask your booth supplier to add load.'
                    : 'The AI load is used up. Ask your booth supplier to add load.');
            }
            $model = self::modelOf($route, $ctype, $body);
            if ($model === '') {
                return Response::error(400, 'bad_request', 'The AI model could not be read from the request.');
            }
            if ($route['kind'] === 'image' && Pricing::ratesFor($model) === null) {
                return Response::error(403, 'model_not_priced',
                    "The picture model '$model' has no price on the supplier server, so it cannot be charged.");
            }
        }
        $key = $this->key($provider);
        if ($key === null) {
            return Response::error(503, 'no_key', 'The supplier server has no ' . self::LABELS[$provider] . ' key yet.');
        }
        $headers = ['Content-Type' => $ctype, 'User-Agent' => 'RNF-Supplier'];
        if ($provider === 'gemini') {
            $headers['x-goog-api-key'] = $key;
        } elseif ($provider === 'anthropic') {
            $ver = (string)($in['anthropic_version'] ?? '2023-06-01');
            $headers['x-api-key'] = $key;
            $headers['anthropic-version'] = preg_match('/^\d{4}-\d{2}-\d{2}$/', $ver) ? $ver : '2023-06-01';
        } else {
            $headers['Authorization'] = 'Bearer ' . $key;
        }
        if ($method === 'GET') {
            unset($headers['Content-Type']);
        }
        @set_time_limit((int)($this->config['upstream_timeout'] ?? 110) + 30);
        [$status, $reply, $replyType] = ($this->send)($method, $this->hosts[$provider] . $path, $headers, $body,
            (int)($this->config['upstream_timeout'] ?? 110));
        $key = null;
        if ($status === 0) {
            return Response::error(504, 'no_answer', $reply === 'timeout'
                ? 'The AI service did not answer in time.' : 'The supplier server could not reach the AI service.');
        }
        if (strlen($reply) > self::MAX_REPLY) {
            return Response::error(502, 'too_large', 'The AI service sent a reply that is too large.');
        }
        $out = ['X-RNF-Charged' => '0'];
        if ($route['kind'] !== 'free') {
            $data = json_decode($reply, true);
            $u = $route['kind'] === 'image' ? Pricing::imageUsage($data, $provider) : Pricing::textUsage($data, $provider);
            if ($u !== null) {
                $usd = $route['kind'] === 'image' ? Pricing::imageUsd($model, $u)
                    : Pricing::textUsd(self::textPrices($this->db), $provider, $u);
                $picture = $route['kind'] === 'image' && Pricing::hasPicture($data);
                $this->booths->charge((int)$booth['id'], $part, $provider, $model, $u, $usd, $picture,
                    self::usdPhp($this->db));
                $out['X-RNF-Charged'] = '1';
            }
        }
        $after = $this->booths->publicView($this->booths->get((int)$booth['id']));
        $out['X-RNF-Wallet'] = json_encode($after, JSON_UNESCAPED_SLASHES);   // ASCII only: it is a header
        $out['Content-Type'] = (str_starts_with($replyType, 'application/json') || $replyType === '')
            ? 'application/json' : 'application/octet-stream';
        return new Response($status, $out, $reply);
    }
}
