<?php
/**
 * Plugin Name:          Shopfront Bridge
 * Description:          Lets a Telegram shop bot read the catalogue and place orders, and nothing else.
 * Version:              1.0.0
 * Requires at least:    6.8
 * Requires PHP:         8.1
 * Requires Plugins:     woocommerce
 * WC requires at least: 10.0
 * WC tested up to:      11.4
 * License:              MIT
 * License URI:          https://opensource.org/license/mit
 * Text Domain:          shopfront-bridge
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

defined( 'ABSPATH' ) || exit;

const VERSION = '1.0.0';

spl_autoload_register(
	static function ( string $name ): void {
		if ( str_starts_with( $name, __NAMESPACE__ . '\\' ) ) {
			$file = __DIR__ . '/src/' . substr( $name, strlen( __NAMESPACE__ ) + 1 ) . '.php';
			if ( is_file( $file ) ) {
				require $file;
			}
		}
	}
);

register_activation_hook( __FILE__, array( Setup::class, 'install' ) );

add_action(
	'before_woocommerce_init',
	static function (): void {
		\Automattic\WooCommerce\Utilities\FeaturesUtil::declare_compatibility( 'custom_order_tables', __FILE__ );
		// WooCommerce asks webhooks for their hooks before `woocommerce_init`.
		Webhooks::register();
	}
);

add_action(
	'woocommerce_init',
	static function (): void {
		Setup::maybe_install();
		Orders::register();
		add_action( 'rest_api_init', array( Api::class, 'register' ) );
		if ( is_admin() ) {
			SetupPage::register();
		}
	}
);
