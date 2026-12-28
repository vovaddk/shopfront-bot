<?php
/**
 * Removes the key, the user, the webhooks and the table. Orders stay.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

defined( 'WP_UNINSTALL_PLUGIN' ) || exit;

require_once __DIR__ . '/shopfront-bridge.php';

Setup::uninstall();
