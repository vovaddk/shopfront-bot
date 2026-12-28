<?php
/**
 * A session that is forgotten after the request.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

/** WooCommerce counts a basket only with a session. This one sets no cookie and writes no row. */
final class MemorySession extends \WC_Session {}
