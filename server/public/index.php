<?php
declare(strict_types=1);

// Front controller of the supplier server. The public folder holds only this file, .htaccess and the style sheet;
// the code, config.local.php (secrets) and the database live one folder up, out of reach of the web.
require __DIR__ . '/../src/App.php';

header_remove('X-Powered-By');
try {
    $config = App::loadConfig(getenv('RNF_SUPPLIER_CONFIG') ?: __DIR__ . '/../config.local.php');
} catch (RuntimeException $e) {
    http_response_code(503);
    header('Content-Type: text/plain');
    echo 'The supplier server is not set up yet.';
    exit;
}
(new App($config))->handle(Request::fromGlobals())->send();
