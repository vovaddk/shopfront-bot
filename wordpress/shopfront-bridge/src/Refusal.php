<?php
/**
 * The answer "no".
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

/**
 * A final answer: nothing was done, and the same question will get the same answer.
 *
 * The bot trusts only codes that start with `shopfront_`. Anything else, such as a 401 or a 503,
 * tells it nothing about what happened, so it asks again.
 */
final class Refusal extends \RuntimeException {

	/**
	 * Constructor.
	 *
	 * @param string               $reason  Code without the prefix.
	 * @param int                  $status  HTTP status.
	 * @param array<string, mixed> $details More for the bot.
	 */
	public function __construct( public readonly string $reason, public readonly int $status = 409, public readonly array $details = array() ) {
		parent::__construct( $reason );
	}
}
