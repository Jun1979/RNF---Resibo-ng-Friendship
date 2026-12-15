<?php
// Sample only. The real file is config.local.php, made by: php bin/setup.php
// It holds secrets, so it is never committed (see .gitignore) and is readable only by the hosting account.
return [
    'app_key' => '',                    // base64 of 32 random bytes; encrypts the AI keys saved in the database
    'admin_hash' => '',                 // password_hash() of the supplier password
    'data_dir' => __DIR__ . '/data',    // the SQLite database lives here, outside the public folder
    'upstream_timeout' => 110,          // seconds to wait for Google, OpenAI, Anthropic or DeepSeek
    'https_only' => true,               // refuse booth calls over plain http (turn off only for a local test)
];
