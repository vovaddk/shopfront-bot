<?php
/**
 * The answer "ask again".
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

/** Something temporary went wrong. The bot repeats the request with the same key. */
final class Busy extends \RuntimeException {}
