<?php
declare(strict_types=1);

// Local simulation only (never deployed: tests/ is outside the public folder). Same App as the real server, but
// the AI service is a fake that answers like Gemini after a short wait, so no key or money is needed.
// Run: RNF_SUPPLIER_CONFIG=/tmp/x/config.local.php php -S 127.0.0.1:8801 tests/sim_router.php
require __DIR__ . '/../src/App.php';

if (PHP_SAPI !== 'cli-server') {
    exit(1);
}
$fake = function (string $method, string $url, array $headers, string $body, int $timeout): array {
    usleep(400000);
    if (!str_contains($url, 'generativelanguage.googleapis.com') || ($headers['x-goog-api-key'] ?? '') === '') {
        return [400, '{"error":{"message":"fake: wrong address or no key"}}', 'application/json'];
    }
    $in = json_decode($body, true);
    $photo = $in['contents'][0]['parts'][0]['inline_data']['data'] ?? '';
    if ($photo === '') {
        return [400, '{"error":{"message":"fake: no photo"}}', 'application/json'];
    }
    $think = random_int(150, 400);
    return [200, json_encode(['candidates' => [['content' => ['parts' => [['inlineData' => ['mimeType' => 'image/png',
        'data' => base64_encode('fake picture')]]]]]],
        'usageMetadata' => ['promptTokenCount' => 1290, 'candidatesTokenCount' => 1120, 'thoughtsTokenCount' => $think,
            'promptTokensDetails' => [['modality' => 'TEXT', 'tokenCount' => 32], ['modality' => 'IMAGE', 'tokenCount' => 1258]],
            'candidatesTokensDetails' => [['modality' => 'IMAGE', 'tokenCount' => 1120]]]]), 'application/json'];
};
$path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
if ($path === '/panel.css') {
    header('Content-Type: text/css');
    readfile(__DIR__ . '/../public/panel.css');
    return true;
}
$app = new App(App::loadConfig((string)getenv('RNF_SUPPLIER_CONFIG')), null, $fake);
$app->handle(Request::fromGlobals())->send();
return true;
