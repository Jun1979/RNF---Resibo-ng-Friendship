<?php
declare(strict_types=1);

/*
 * Setup of the supplier server, run once on the hosting account (SSH), in the server folder:
 *   php bin/setup.php            first setup: makes config.local.php (secrets) and the database, asks the password
 *   php bin/setup.php password   a new supplier password (the old one stops working)
 *   php bin/setup.php check      checks PHP, the extensions, the data folder and the database
 */
if (PHP_SAPI !== 'cli') {
    exit(1);
}
require __DIR__ . '/../src/App.php';

$root = dirname(__DIR__);
$configFile = getenv('RNF_SUPPLIER_CONFIG') ?: $root . '/config.local.php';
$cmd = $argv[1] ?? 'setup';

function ask_password(): string
{
    $env = getenv('RNF_SETUP_PASSWORD');     // for an automatic setup; otherwise asked on the screen
    if (is_string($env) && $env !== '') {
        return $env;
    }
    for ($try = 0; $try < 3; $try++) {
        $a = read_hidden('New supplier password (at least 10 characters): ');
        if (strlen($a) < 10) {
            fwrite(STDOUT, "Too short.\n");
            continue;
        }
        $b = read_hidden('Type it again: ');
        if ($a !== $b) {
            fwrite(STDOUT, "The two passwords are not the same.\n");
            continue;
        }
        return $a;
    }
    fwrite(STDOUT, "Stopped.\n");
    exit(1);
}

function read_hidden(string $prompt): string
{
    fwrite(STDOUT, $prompt);
    $hide = DIRECTORY_SEPARATOR === '/' && function_exists('shell_exec');
    if ($hide) {
        @shell_exec('stty -echo 2>/dev/null');
    }
    $line = fgets(STDIN);
    if ($hide) {
        @shell_exec('stty echo 2>/dev/null');
        fwrite(STDOUT, "\n");
    }
    return rtrim((string)$line, "\r\n");
}

function write_config(string $file, array $c): void
{
    $php = "<?php\n// Made by php bin/setup.php. Secrets: never commit, never share.\nreturn " . var_export($c, true) . ";\n";
    $tmp = $file . '.tmp';
    file_put_contents($tmp, $php);
    chmod($tmp, 0600);
    rename($tmp, $file);
}

function check(string $configFile): int
{
    $ok = true;
    $line = function (bool $good, string $what) use (&$ok) {
        $ok = $ok && $good;
        fwrite(STDOUT, ($good ? '[ OK ] ' : '[FAIL] ') . $what . "\n");
    };
    $line(PHP_VERSION_ID >= 80100, 'PHP ' . PHP_VERSION . ' (8.1 or newer needed)');
    foreach (['pdo_sqlite', 'sodium', 'curl', 'mbstring', 'json'] as $ext) {
        $line(extension_loaded($ext), "PHP extension $ext");
    }
    if (!is_file($configFile)) {
        $line(false, 'config.local.php (run: php bin/setup.php)');
        return 1;
    }
    try {
        $c = App::loadConfig($configFile);
        $line(true, 'config.local.php');
        $line(is_dir($c['data_dir']) && is_writable($c['data_dir']), 'data folder can be written: ' . $c['data_dir']);
        $app = new App($c);
        $line(true, 'database opens (' . count($app->booths->list()) . ' booth(s))');
        $line((fileperms($configFile) & 0077) === 0, 'config.local.php readable only by this account');
    } catch (Throwable $e) {
        $line(false, $e->getMessage());
    }
    return $ok ? 0 : 1;
}

if ($cmd === 'check') {
    exit(check($configFile));
}

if ($cmd === 'password') {
    $c = App::loadConfig($configFile);
    $c['admin_hash'] = password_hash(ask_password(), PASSWORD_DEFAULT);
    write_config($configFile, $c);
    $app = new App($c);
    $app->db->run('DELETE FROM sessions');
    fwrite(STDOUT, "New password saved. Everyone signed in was signed out.\n");
    exit(0);
}

if ($cmd !== 'setup') {
    fwrite(STDOUT, "Use: php bin/setup.php [setup|password|check]\n");
    exit(1);
}
if (is_file($configFile)) {
    fwrite(STDOUT, "Already set up. For a new password: php bin/setup.php password\n");
    exit(check($configFile));
}
$data = getenv('RNF_SUPPLIER_DATA') ?: $root . '/data';
if (!is_dir($data) && !mkdir($data, 0700, true)) {
    fwrite(STDOUT, "Could not make the data folder $data\n");
    exit(1);
}
@chmod($data, 0700);
file_put_contents($data . '/.htaccess', "Require all denied\n");
$c = [
    'app_key' => base64_encode(random_bytes(SODIUM_CRYPTO_SECRETBOX_KEYBYTES)),
    'admin_hash' => password_hash(ask_password(), PASSWORD_DEFAULT),
    'data_dir' => $data,
    'upstream_timeout' => 110,
    'https_only' => true,
];
write_config($configFile, $c);
new App($c);
fwrite(STDOUT, "Set up. Open the server's https address in a browser and sign in with the password.\n");
exit(check($configFile));
