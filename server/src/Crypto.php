<?php
declare(strict_types=1);

/** Encrypts the AI keys before they go into the database (libsodium secretbox, key from config.local.php). */
final class Crypto
{
    private string $key;

    public function __construct(string $appKeyB64)
    {
        $key = base64_decode($appKeyB64, true);
        if ($key === false || strlen($key) !== SODIUM_CRYPTO_SECRETBOX_KEYBYTES) {
            throw new RuntimeException('app_key in config.local.php is missing or wrong: run php bin/setup.php');
        }
        $this->key = $key;
    }

    public function seal(string $plain): string
    {
        $nonce = random_bytes(SODIUM_CRYPTO_SECRETBOX_NONCEBYTES);
        return base64_encode($nonce . sodium_crypto_secretbox($plain, $nonce, $this->key));
    }

    public function open(string $sealed): ?string
    {
        $raw = base64_decode($sealed, true);
        if ($raw === false || strlen($raw) <= SODIUM_CRYPTO_SECRETBOX_NONCEBYTES) {
            return null;
        }
        $nonce = substr($raw, 0, SODIUM_CRYPTO_SECRETBOX_NONCEBYTES);
        $plain = sodium_crypto_secretbox_open(substr($raw, SODIUM_CRYPTO_SECRETBOX_NONCEBYTES), $nonce, $this->key);
        return $plain === false ? null : $plain;
    }

    /** Booth codes are stored only as a hash: a stolen database does not give working codes. */
    public static function codeHash(string $code): string
    {
        return hash('sha256', 'rnf-booth|' . trim($code));
    }

    public static function newCode(): string
    {
        // 20 characters from an alphabet with no look-alikes (no 0/O, 1/I/L), in groups of 4 for typing
        $abc = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789';
        $out = '';
        for ($i = 0; $i < 20; $i++) {
            $out .= $abc[random_int(0, strlen($abc) - 1)];
        }
        return 'RNF-' . implode('-', str_split($out, 4));
    }
}
