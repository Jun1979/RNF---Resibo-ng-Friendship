<?php
declare(strict_types=1);

/**
 * What one AI answer cost, from the token numbers the service sends back (same rules as the booth's app/aispend.py).
 * Picture models are priced from the list prices below; text models (Smart roast) from the supplier's own prices.
 */
final class Pricing
{
    public const RATES_READ_ON = 'Dec 14, 2026';
    /** US$ per 1 million tokens: text in, image in, text out incl. thinking, picture out. */
    public const RATES = [
        'gemini-3.1-flash-lite-image' => [0.25, 0.25, 1.50, 30.0],
        'gemini-3.1-flash-image' => [0.50, 0.50, 3.00, 60.0],
        'gemini-3-pro-image' => [2.00, 2.00, 12.00, 120.0],
        'gemini-2.5-flash-image' => [0.30, 0.30, 2.50, 30.0],
        'gemini-nano-banana-2.1' => [1.50, 1.50, 7.50, 30.0],
        'gemini-nano-banana-3' => [1.50, 1.50, 7.50, 30.0],
        'gpt-image-2.5-sunburst' => [5.0, 8.0, 30.0, 30.0],
        'gpt-image-2.5-flare' => [5.0, 8.0, 30.0, 30.0],
        'gpt-image-2.6-sunburst' => [5.0, 8.0, 30.0, 30.0],
        'gpt-image-2.6-flare' => [5.0, 8.0, 30.0, 30.0],
    ];
    /** Smart roast text models, US$ per 1M tokens (in, out): the supplier can change these on the Settings page. */
    public const TEXT_PRICES = ['anthropic' => [0.10, 0.50], 'openai' => [1.00, 5.00], 'deepseek' => [0.30, 1.20]];
    public const TOKEN_KEYS = ['in_text', 'in_image', 'out_text', 'out_image'];

    public static function ratesFor(string $model): ?array
    {
        $m = strtolower(trim($model));
        $known = array_keys(self::RATES);
        usort($known, fn($a, $b) => strlen($b) <=> strlen($a));
        foreach ($known as $k) {
            if ($m === $k || str_starts_with($m, $k . '-') || str_starts_with($m, $k . '@')) {
                return self::RATES[$k];
            }
        }
        return null;
    }

    private static function num($v): int
    {
        if (is_bool($v) || !is_numeric($v)) {
            return 0;
        }
        $n = (int)$v;
        return ($n >= 0 && $n < 100000000) ? $n : 0;
    }

    private static function byModality($details): array
    {
        $out = [];
        if (is_array($details)) {
            foreach ($details as $d) {
                if (is_array($d)) {
                    $mod = strtoupper((string)($d['modality'] ?? ''));
                    $out[$mod] = ($out[$mod] ?? 0) + self::num($d['tokenCount'] ?? 0);
                }
            }
        }
        return $out;
    }

    /** Token counts of a picture answer, split the way the price list splits them. Null when the answer has none. */
    public static function imageUsage($data, string $provider): ?array
    {
        if (!is_array($data)) {
            return null;
        }
        $u = null;
        if ($provider === 'gemini') {
            $um = $data['usageMetadata'] ?? null;
            if (is_array($um)) {
                $prompt = self::num($um['promptTokenCount'] ?? 0);
                $cand = self::num($um['candidatesTokenCount'] ?? 0);
                $thoughts = self::num($um['thoughtsTokenCount'] ?? 0);
                $pin = self::byModality($um['promptTokensDetails'] ?? null);
                $pout = self::byModality($um['candidatesTokensDetails'] ?? null);
                $inImage = min($pin['IMAGE'] ?? 0, $prompt);
                if ($pout) {
                    $outImage = $pout['IMAGE'] ?? 0;
                    $outText = $cand - $outImage;
                } else {
                    $outImage = $cand;
                    $outText = 0;
                }
                $u = ['in_text' => $prompt - $inImage, 'in_image' => $inImage,
                    'out_text' => max(0, $outText) + $thoughts, 'out_image' => $outImage];
            } elseif (is_array($data['usage'] ?? null)) {      // the newer interactions call
                $us = $data['usage'];
                $tin = self::num($us['total_input_tokens'] ?? ($us['input_tokens'] ?? 0));
                $tout = self::num($us['total_output_tokens'] ?? ($us['output_tokens'] ?? 0));
                $think = self::num($us['total_thought_tokens'] ?? ($us['thought_tokens'] ?? ($us['thoughts_tokens'] ?? 0)));
                $u = ['in_text' => $tin, 'in_image' => 0, 'out_text' => $think, 'out_image' => $tout];
            }
        } elseif ($provider === 'openai') {
            $us = $data['usage'] ?? null;
            if (is_array($us)) {
                $tin = self::num($us['input_tokens'] ?? 0);
                $tout = self::num($us['output_tokens'] ?? 0);
                $din = is_array($us['input_tokens_details'] ?? null) ? $us['input_tokens_details'] : [];
                $dout = is_array($us['output_tokens_details'] ?? null) ? $us['output_tokens_details'] : [];
                $inImage = min(self::num($din['image_tokens'] ?? 0), $tin);
                $outText = min(self::num($dout['text_tokens'] ?? 0), $tout);
                $u = ['in_text' => $tin - $inImage, 'in_image' => $inImage, 'out_text' => $outText,
                    'out_image' => $tout - $outText];
            }
        }
        if ($u === null || array_sum($u) === 0) {
            return null;
        }
        return $u;
    }

    /** Token counts of a Smart roast text answer: [in, out]. Null when the answer has none. */
    public static function textUsage($data, string $provider): ?array
    {
        if (!is_array($data) || !is_array($data['usage'] ?? null)) {
            return null;
        }
        $us = $data['usage'];
        if ($provider === 'anthropic') {
            $in = self::num($us['input_tokens'] ?? 0) + self::num($us['cache_creation_input_tokens'] ?? 0)
                + self::num($us['cache_read_input_tokens'] ?? 0);
            $out = self::num($us['output_tokens'] ?? 0);
        } else {
            $in = self::num($us['prompt_tokens'] ?? 0);
            $out = self::num($us['completion_tokens'] ?? 0);
        }
        return ($in + $out) > 0 ? ['in_text' => $in, 'in_image' => 0, 'out_text' => $out, 'out_image' => 0] : null;
    }

    public static function imageUsd(string $model, array $u): ?float
    {
        $r = self::ratesFor($model);
        if ($r === null) {
            return null;
        }
        $sum = 0.0;
        foreach (self::TOKEN_KEYS as $i => $k) {
            $sum += self::num($u[$k] ?? 0) * $r[$i];
        }
        return round($sum / 1000000, 6);
    }

    public static function textUsd(array $prices, string $provider, array $u): float
    {
        $p = $prices[$provider] ?? self::TEXT_PRICES[$provider] ?? [0, 0];
        return round((self::num($u['in_text'] ?? 0) * (float)$p[0] + self::num($u['out_text'] ?? 0) * (float)$p[1]) / 1000000, 6);
    }

    /** True when the answer carries a finished picture (Gemini parts, interactions outputs or OpenAI b64_json). */
    public static function hasPicture($data): bool
    {
        if (!is_array($data)) {
            return false;
        }
        foreach ($data['candidates'] ?? [] as $c) {
            foreach (($c['content']['parts'] ?? []) as $p) {
                if (is_array($p) && (isset($p['inlineData']['data']) || isset($p['inline_data']['data']))) {
                    return true;
                }
            }
        }
        foreach ($data['data'] ?? [] as $d) {
            if (is_array($d) && isset($d['b64_json'])) {
                return true;
            }
        }
        $json = json_encode($data);
        return is_string($json) && str_contains($json, '"type":"image"') && str_contains($json, '"data":"');
    }
}
