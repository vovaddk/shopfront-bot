<?php
/**
 * Creates a shop in two steps, because a plugin needs a request of its own after its activation.
 *
 *   php install.php wordpress
 *   php install.php shop
 *
 * @package ShopfrontBridge
 */

declare( strict_types=1 );

use Automattic\WooCommerce\Utilities\OrderUtil;

$_SERVER['HTTP_HOST'] = '127.0.0.1';
$step                 = $argv[1] ?? '';

if ( 'wordpress' === $step ) {
	$name = (string) getenv( 'TEST_DB_NAME' );
	if ( 1 !== preg_match( '/^shopfront_\w+$/', $name ) ) {
		fwrite( STDERR, "Refusing to reset the database $name.\n" );
		exit( 1 );
	}
	$host   = explode( ':', (string) getenv( 'TEST_DB_HOST' ) );
	$mysqli = new mysqli( $host[0], (string) getenv( 'TEST_DB_USER' ), (string) getenv( 'TEST_DB_PASSWORD' ), '', (int) ( $host[1] ?? 3306 ) );
	$mysqli->query( "DROP DATABASE IF EXISTS `$name`" );
	$mysqli->query( "CREATE DATABASE `$name` DEFAULT CHARACTER SET utf8mb4" );
	define( 'WP_INSTALLING', true );
}

require getenv( 'TEST_SITE' ) . '/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/upgrade.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';

if ( 'wordpress' === $step ) {
	wp_install( 'Комора', 'admin', 'admin@example.test', false, '', 'admin' );
	update_option( 'woocommerce_custom_orders_table_enabled', 'posts' === getenv( 'TEST_ORDER_STORAGE' ) ? 'no' : 'yes' );
	update_option( 'active_plugins', array( 'woocommerce/woocommerce.php' ) );
	update_option( 'permalink_structure', '/%postname%/' );
	exit( 0 );
}

WC_Install::install();
$error = activate_plugin( 'shopfront-bridge/shopfront-bridge.php' );
if ( is_wp_error( $error ) ) {
	fwrite( STDERR, $error->get_error_message() . "\n" );
	exit( 1 );
}

foreach (
	array(
		'woocommerce_currency'                   => 'UAH',
		'woocommerce_default_country'            => 'UA',
		'woocommerce_coming_soon'                => 'no',
		'woocommerce_cod_settings'               => array(
			'enabled'            => 'yes',
			'title'              => 'Cash on delivery',
			'enable_for_methods' => array(),
			'enable_for_virtual' => 'yes',
		),
		'woocommerce_task_list_hidden'           => 'yes',
		'woocommerce_allow_tracking'             => 'no',
		'woocommerce_shipping_cost_requires_address' => 'yes', // The bridge must cope with it.
	) as $name => $value
) {
	update_option( $name, $value );
}

$zone = new WC_Shipping_Zone();
$zone->set_zone_name( 'Україна' );
$zone->add_location( 'UA', 'country' );
$zone->save();
foreach ( array( 'flat_rate' => 'Нова пошта', 'local_pickup' => 'Самовивіз' ) as $method => $title ) {
	$id = $zone->add_shipping_method( $method );
	update_option( "woocommerce_{$method}_{$id}_settings", array( 'title' => $title, 'tax_status' => 'none', 'cost' => 'flat_rate' === $method ? '80' : '' ) );
}
flush_rewrite_rules();

printf(
	"WordPress %s, WooCommerce %s, PHP %s, %s, orders in %s\n",
	get_bloginfo( 'version' ),
	WC()->version,
	PHP_VERSION,
	$GLOBALS['wpdb']->db_server_info(),
	OrderUtil::custom_orders_table_usage_is_enabled() ? 'their own tables' : 'posts'
);
if ( OrderUtil::custom_orders_table_usage_is_enabled() === ( 'posts' === getenv( 'TEST_ORDER_STORAGE' ) ) ) {
	fwrite( STDERR, "The order storage is not the one that should be tested.\n" );
	exit( 1 );
}
