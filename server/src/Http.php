<?php
declare(strict_types=1);

final class Request
{
    public function __construct(
        public string $method,
        public string $path,
        public array $query = [],
        public array $headers = [],      // lower-case names
        public string $body = '',
        public array $post = [],
        public array $cookies = [],
        public string $ip = '',
        public bool $https = true,
    ) {
    }

    public static function fromGlobals(): self
    {
        $headers = [];
        foreach ($_SERVER as $k => $v) {
            if (str_starts_with($k, 'HTTP_')) {
                $headers[strtolower(str_replace('_', '-', substr($k, 5)))] = (string)$v;
            }
        }
        if (isset($_SERVER['CONTENT_TYPE'])) {
            $headers['content-type'] = (string)$_SERVER['CONTENT_TYPE'];
        }
        if (!isset($headers['authorization']) && isset($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) {
            $headers['authorization'] = (string)$_SERVER['REDIRECT_HTTP_AUTHORIZATION'];
        }
        $path = parse_url((string)($_SERVER['REQUEST_URI'] ?? '/'), PHP_URL_PATH) ?: '/';
        $max = 12 * 1024 * 1024;
        $len = (int)($_SERVER['CONTENT_LENGTH'] ?? 0);
        $body = $len > $max ? '' : (string)file_get_contents('php://input', false, null, 0, $max + 1);
        if ($len > $max || strlen($body) > $max) {
            $headers['x-rnf-too-large'] = '1';
            $body = '';
        }
        $https = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off')
            || (($_SERVER['SERVER_PORT'] ?? '') === '443')
            || strtolower((string)($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '')) === 'https';
        return new self(strtoupper((string)($_SERVER['REQUEST_METHOD'] ?? 'GET')), $path, $_GET, $headers,
            $body, $_POST, $_COOKIE, (string)($_SERVER['REMOTE_ADDR'] ?? ''), $https);
    }

    public function header(string $name): string
    {
        return $this->headers[strtolower($name)] ?? '';
    }
}

final class Response
{
    public function __construct(public int $status = 200, public array $headers = [], public string $body = '')
    {
    }

    public static function json(int $status, array $data, array $headers = []): self
    {
        return new self($status, ['Content-Type' => 'application/json'] + $headers,
            json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
    }

    public static function error(int $status, string $code, string $message): self
    {
        return self::json($status, ['error' => ['code' => $code, 'message' => $message]], ['X-RNF-Server-Error' => '1']);
    }

    public static function redirect(string $to, array $headers = []): self
    {
        return new self(303, ['Location' => $to] + $headers);
    }

    public function send(): void
    {
        http_response_code($this->status);
        foreach ($this->headers as $k => $v) {
            foreach ((array)$v as $one) {
                header($k . ': ' . $one, false);
            }
        }
        echo $this->body;
    }
}

/** The real call to an AI service (curl). Tests pass their own function instead. Returns [status, body, content-type]. */
function rnf_curl_send(string $method, string $url, array $headers, string $body, int $timeout): array
{
    $ch = curl_init($url);
    $h = [];
    foreach ($headers as $k => $v) {
        $h[] = $k . ': ' . $v;
    }
    $h[] = 'Expect:';
    curl_setopt_array($ch, [
        CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_HTTPHEADER => $h,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CONNECTTIMEOUT => 15,
        CURLOPT_TIMEOUT => $timeout,
        CURLOPT_PROTOCOLS => CURLPROTO_HTTPS,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_SSL_VERIFYPEER => true,
        CURLOPT_SSL_VERIFYHOST => 2,
    ]);
    if ($method !== 'GET') {
        curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
    }
    $out = curl_exec($ch);
    if ($out === false) {
        $err = curl_errno($ch);
        curl_close($ch);
        return [0, $err === CURLE_OPERATION_TIMEDOUT ? 'timeout' : 'no connection', ''];
    }
    $status = (int)curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
    $ctype = (string)curl_getinfo($ch, CURLINFO_CONTENT_TYPE);
    curl_close($ch);
    return [$status, (string)$out, $ctype];
}
