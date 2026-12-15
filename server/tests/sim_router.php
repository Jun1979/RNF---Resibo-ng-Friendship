<?php
declare(strict_types=1);

// Local simulation only (never deployed: tests/ is outside the public folder). Same App as the real server, but
// the AI service is a fake that answers like Gemini after a short wait, so no key or money is needed.
// Run: RNF_SUPPLIER_CONFIG=/tmp/x/config.local.php php -S 127.0.0.1:8801 tests/sim_router.php
require __DIR__ . '/../src/App.php';

if (PHP_SAPI !== 'cli-server') {
    exit(1);
}
$fakePng = 'iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAIAAADTED8xAAAE6klEQVR42u3bO0jVfRjA8d9Ru2FpdBEDNbrB6bJkiVYuQbhE5NgWFDQ11BJE0FRLi7S0FTQItnShvQvdLEikqGzoxomiJMysSFFPgyBxGjKKwv/z+az6vrznOc/3PP/T+765/KnuBFGVGQECAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAPyZCiP4Z7obL079l1t62k1MAFHWfSp/uSQEkP29n8rfWQkCCLT3ShCAvVeCAKz+r/5hZCCAcKsvAwFYfRkIwOrLQABWXwa/y38Kkdntz9ircAEsjVPgAth+r0sAtsSr8whkOTwOuQC23+sVgG3wqgVgD7x2AdgAExCA994cBOBdNw0BeL/NRADeaZMRgO03HwHYflNyASBoAD7+zSpuALbfxOIGYPvNzSMQhAzAx7/pxQ3A9puhRyAIGYCPf5OMG4DtN0+PQBAyAB//puoCQMgAfPybrQsAIQPw8W/CLgCEDMDHvzm7ABAyAB//pu0CQMgAfPybuQsAAoBoAXj+MXkXAAQA0QLw/GP+LgAIAKIF4PnHu+ACgABAABAoAF8AvBcuAAgABAACgBgB+AbsHXEBQAAgABAACAAEAFkOwJ+Bel9cABAACAAEAAIAAYAAQAAgABAACAAEAAIAAYAAEAAIAAQAApgGWnravXPeFxcABAACAAGAAEAAkPEA/Emod8QFAAGAAEAAECkA34O9Fy4ACAAEAOEC8DXAu+ACgAAgZgCegszfBQABQMwAPAWZvAsAAoCYAXgKMnMXAAIH4AiYtgsAgQNwBMzZBYDAATgCJuwCQOAAHAGzdQEgcACOgKm6ABA4AEfAPKNfAA2YpEcgCByAI2CG0S+ABkzPIxAEDsARMLfoF0ADJhb9EUgDZuU7AAQOwBEwpegXQAPmE/0RSAMmE/07gAbMJPqXYA2YRgr+p0AaMIcy770JRH75/j1A6A3QvwDi7oHtF0DcbbD9EyqMoGQnuhsvWn0XwCnw6gSgAa/LI5DHIavvAjgFXoUL4BRYfQHIwOoLQAZWXwAysPoCkIHVF0D0DP5XCfZeABFLsPcCiFiCvRfAtCxh0m8lYd0FkP0k+O/8pxAIAAQAAgABgABAACAAEAAIAAQw/a1ZXHl6R/7sztVnduRr585MKd3bu3HiR737mjraVk3+5oltK3r3NdkSAWTK8a3Lj1x9vvvSk65H7w9tbvjxRyNjxWXzZ5fncimlXEoNVbNHxoq2RACZsnDOjJnlZSmlKy8HOh++K/np4/4v62oqU0r5RZVPP3y1IgLImo67hc72Nce2Lt+wZN79t0MlP71ZGGytr04ptdZX3ywMWhEBZM2Fvv7tXQ963g4d3rJ0f1NdyU9vFQY31VWnlFrqqu68FoAAsmXBnBnra+d9Gh4939e/53LfrrU1Jb8wODxaLKaJL8efR8asiAAypVgsdrStnNjv+bMq3gyN/Pw7NwofDzbX3/bxH0C4/yNs4Nvo0WsvTrat+jY2Pj6ejlx99vPvXH/18UBz/c5zD+xH5uXyp7pNAY9AIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAAgABAACAAGAAEAAIAAQAPw93wE16ZsvETJDtQAAAABJRU5ErkJggg==';   // a real 256x256 PNG, so the booth can open the "AI picture"
$fake = function (string $method, string $url, array $headers, string $body, int $timeout) use ($fakePng): array {
    usleep(400000);
    if (str_contains($url, 'api.anthropic.com/v1/messages')) {         // Smart roast (receipt lines)
        if (($headers['x-api-key'] ?? '') === '') {
            return [401, '{"error":{"message":"fake: no key"}}', 'application/json'];
        }
        $text = json_encode(['items' => ['Ngiti na pang-commercial', 'Pose ng artista, budget ng estudyante',
            'Isang tingin, sold out ang camera', 'Kilay on fleek, wallet on leave']]);
        return [200, json_encode(['content' => [['type' => 'text', 'text' => $text]], 'stop_reason' => 'end_turn',
            'usage' => ['input_tokens' => 1650, 'output_tokens' => random_int(60, 120)]]), 'application/json'];
    }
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
        'data' => $fakePng]]]]]],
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
