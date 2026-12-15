<?php
declare(strict_types=1);

require_once __DIR__ . '/Http.php';
require_once __DIR__ . '/Db.php';
require_once __DIR__ . '/Crypto.php';
require_once __DIR__ . '/Pricing.php';
require_once __DIR__ . '/Booths.php';
require_once __DIR__ . '/Api.php';
require_once __DIR__ . '/Panel.php';

/** One supplier server: booth API under /api/, the supplier's pages everywhere else. */
final class App
{
    public Db $db;
    public Booths $booths;
    public Api $api;
    public Panel $panel;

    public function __construct(public array $config, ?Db $db = null, ?callable $send = null, ?callable $clock = null,
                                ?array $hosts = null)
    {
        $this->db = $db ?? new Db(rtrim((string)$config['data_dir'], '/') . '/supplier.sqlite');
        $this->booths = new Booths($this->db, $clock);
        $crypto = empty($config['app_key']) ? null : new Crypto((string)$config['app_key']);
        $this->api = new Api($config, $this->db, $this->booths, $crypto, $send ?? 'rnf_curl_send', $hosts ?? Api::HOSTS);
        $this->panel = new Panel($config, $this->db, $this->booths, $crypto);
    }

    public static function loadConfig(string $file): array
    {
        if (!is_file($file)) {
            throw new RuntimeException('Not set up yet: run php bin/setup.php in the server folder.');
        }
        $c = require $file;
        if (!is_array($c) || empty($c['app_key']) || empty($c['admin_hash']) || empty($c['data_dir'])) {
            throw new RuntimeException('config.local.php is incomplete: run php bin/setup.php again.');
        }
        return $c + ['upstream_timeout' => 110, 'https_only' => true];
    }

    public function handle(Request $r): Response
    {
        try {
            if (str_starts_with($r->path, '/api/')) {
                return $this->api->handle($r);
            }
            return $this->panel->handle($r);
        } catch (Throwable $e) {
            error_log('rnf-supplier: ' . get_class($e) . ' at ' . basename($e->getFile()) . ':' . $e->getLine());
            return str_starts_with($r->path, '/api/')
                ? Response::error(500, 'server_error', 'The supplier server had a problem. Try again shortly.')
                : new Response(500, ['Content-Type' => 'text/plain'], 'The supplier server had a problem. Try again shortly.');
        }
    }
}
