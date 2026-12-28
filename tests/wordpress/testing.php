<?php
/**
 * Lets the tests do what a manager does in the admin, and break things at an exact moment. Lives only in throw-away sites.
 *
 * @package ShopfrontBridge
 */

declare( strict_types=1 );

// The bot under test listens on this computer, at any port.
add_filter( 'http_request_host_is_external', '__return_true' );
add_filter( 'http_allowed_safe_ports', static fn( array $ports, string $host, string $url ): array => array( ...$ports, (int) wp_parse_url( $url, PHP_URL_PORT ) ), 10, 3 );
add_filter( 'pre_wp_mail', '__return_true' );

/*
 * A file `faults/<hook>.<priority>.die` ends the process at that hook, once. A file `.pause` makes it wait there until the
 * test deletes `.paused`. A file `.undo` does what a database does to the loser of a deadlock: undoes the transaction
 * and says nothing. A file `.lose` breaks the connection to the database, and then waits like `.pause`. A file `.unsaved`
 * makes every later attempt of this process to save an order fail.
 */
foreach ( (array) glob( WP_CONTENT_DIR . '/faults/*.{die,pause,undo,lose,unsaved}', GLOB_BRACE ) as $file ) {
	list( $hook, $priority, $kind ) = explode( '.', basename( $file ) );
	add_action(
		$hook,
		static function ( mixed $value = null ) use ( $file, $kind ): mixed {
			// Only one process can rename the file.
			if ( ! @rename( $file, $file . 'd' ) ) {
				return $value;
			}
			if ( 'die' === $kind ) {
				exit;
			}
			if ( 'undo' === $kind ) {
				$GLOBALS['wpdb']->query( 'ROLLBACK' );
				return $value;
			}
			if ( 'unsaved' === $kind ) {
				add_action( 'woocommerce_before_order_object_save', static fn() => throw new Exception( 'not saved' ) );
				return $value;
			}
			if ( 'lose' === $kind ) {
				mysqli_query( $GLOBALS['wpdb']->dbh, 'KILL ' . mysqli_thread_id( $GLOBALS['wpdb']->dbh ) );
			}
			set_time_limit( 120 );
			for ( $i = 0; $i < 1000 && file_exists( $file . 'd' ); $i++ ) {
				usleep( 20000 );
				clearstatcache();
			}
			return $value;
		},
		(int) $priority
	);
}

add_action(
	'wp_loaded',
	static function (): void {
		if ( ! str_starts_with( (string) $_SERVER['REQUEST_URI'], '/__test/' ) ) {
			return;
		}
		$do     = array(
			'connect'      => static fn( array $in ): array => ShopfrontBridge\Setup::connect( $in['address'] ),
			'uninstall'    => static function (): array {
				require_once ABSPATH . 'wp-admin/includes/plugin.php';
				deactivate_plugins( 'shopfront-bridge/shopfront-bridge.php' );
				uninstall_plugin( 'shopfront-bridge/shopfront-bridge.php' );
				global $wpdb;
				return array(
					'left' => array_filter(
						array(
							...$wpdb->get_col( "SELECT option_name FROM $wpdb->options WHERE option_name LIKE '%shopfront%'" ),
							...$wpdb->get_col( "SELECT user_login FROM $wpdb->users WHERE user_login LIKE '%shopfront%'" ),
							...$wpdb->get_col( "SHOW TABLES LIKE '%shopfront%'" ),
							...$wpdb->get_col( "SELECT name FROM {$wpdb->prefix}wc_webhooks" ),
							...$wpdb->get_col( "SELECT description FROM {$wpdb->prefix}woocommerce_api_keys" ),
							get_role( 'shopfront_bot' ) ? 'role' : '',
						)
					),
				);
			},
			'product'      => static function ( array $in ): array {
				$variants = $in['variants'] ?? array();
				$product  = $variants ? new WC_Product_Variable() : new WC_Product_Simple();
				$props    = $in['props'];
				if ( $variants ) {
					$attributes = array();
					foreach ( $in['attributes'] as $name => $options ) {
						$attribute = new WC_Product_Attribute();
						$attribute->set_name( $name );
						$attribute->set_options( $options );
						$attribute->set_visible( true );
						$attribute->set_variation( true );
						$attributes[] = $attribute;
					}
					$product->set_attributes( $attributes );
				}
				$product->set_props( $props );
				$product->save();
				$offers = array( $product->get_id() );
				if ( $variants ) {
					$offers = array();
					foreach ( $variants as $props ) {
						$variation = new WC_Product_Variation();
						$variation->set_parent_id( $product->get_id() );
						$chosen = array();
						foreach ( $props['options'] as $name => $value ) {
							$chosen[ sanitize_title( $name ) ] = $value;
						}
						unset( $props['options'] );
						$variation->set_attributes( $chosen );
						$variation->set_props( $props );
						$offers[] = $variation->save();
					}
					WC_Product_Variable::sync( $product->get_id() );
				}
				return array( 'id' => $product->get_id(), 'offers' => $offers );
			},
			'change'       => static function ( array $in ): array {
				$product = wc_get_product( $in['id'] );
				$product->set_props( $in['props'] );
				$product->save();
				return array();
			},
			'delete'       => static fn( array $in ): array => array( 'done' => wc_get_product( $in['id'] )->delete( $in['force'] ?? true ) ),
			'stock'        => static fn( array $in ): array => array( 'stock' => wc_get_product( $in['id'] )->get_stock_quantity() ),
			'set_status'   => static fn( array $in ): array => array( 'done' => wc_get_order( $in['id'] )->update_status( $in['status'] ) ),
			'delete_order' => static fn( array $in ): array => array( 'done' => wc_get_order( $in['id'] )->delete( true ) ),
			'trash_order'  => static fn( array $in ): array => array( 'done' => wc_get_order( $in['id'] )->delete( false ) ),
			'site_order'   => static function ( array $in ): array {
				// An unpaid order from the site itself, which holds its goods.
				$order = wc_create_order( array( 'status' => 'pending' ) );
				$order->add_product( wc_get_product( $in['offer'] ), $in['quantity'] );
				$order->calculate_totals();
				$order->save();
				wc_reserve_stock_for_order( $order );
				return array( 'id' => $order->get_id() );
			},
			'orders'       => static fn(): array => array(
				'orders' => array_map(
					static fn( WC_Order $order ): array => array(
						'id'       => $order->get_id(),
						'status'   => $order->get_status(),
						'total'    => $order->get_total(),
						'name'     => $order->get_formatted_billing_full_name(),
						'phone'    => $order->get_billing_phone(),
						'city'     => $order->get_shipping_city(),
						'shipping' => $order->get_shipping_method(),
						'tax'      => $order->get_total_tax(),
						'note'     => $order->get_customer_note(),
						'method'   => $order->get_payment_method(),
						'title'    => $order->get_payment_method_title(),
						'customer' => $order->get_customer_id(),
						'paid'     => null !== $order->get_date_paid(),
						'tx'       => $order->get_transaction_id(),
						'items'    => array_values( array_map( static fn( $item ): array => array( $item->get_name(), $item->get_quantity(), $item->get_total() ), $order->get_items() ) ),
						'notes'    => wp_list_pluck( wc_get_order_notes( array( 'order_id' => $order->get_id() ) ), 'content' ),
					),
					wc_get_orders( array( 'limit' => -1, 'status' => array_keys( wc_get_order_statuses() ), 'type' => 'shop_order' ) )
				),
			),
			'option'       => static fn( array $in ): array => array( 'done' => update_option( $in['name'], $in['value'] ) ),
			'tax'          => static fn( array $in ): array => array( 'id' => WC_Tax::_insert_tax_rate( array( 'tax_rate_country' => 'UA', 'tax_rate' => $in['rate'], 'tax_rate_name' => 'ПДВ', 'tax_rate_shipping' => 0 ) ) ),
			'untax'        => static function ( array $in ): array {
				WC_Tax::_delete_tax_rate( $in['id'] );
				return array();
			},
			'image'        => static function ( array $in ): array {
				require_once ABSPATH . 'wp-admin/includes/image.php';
				$file = wp_upload_bits( $in['name'], null, base64_decode( $in['data'] ) );
				$id   = wp_insert_attachment( array( 'post_mime_type' => 'image/png', 'post_title' => $in['name'], 'post_status' => 'inherit' ), $file['file'] );
				wp_update_attachment_metadata( $id, wp_generate_attachment_metadata( $id, $file['file'] ) );
				return array( 'id' => $id );
			},
			'category'     => static fn( array $in ): array => array( 'id' => wp_insert_term( $in['name'], 'product_cat', array( 'parent' => $in['parent'] ?? 0 ) )['term_id'] ),
			'run_queue'    => static function (): array {
				// What cron does on a real site: Action Scheduler sends the webhooks.
				$done = 0;
				while ( $batch = ActionScheduler_QueueRunner::instance()->run( 'test' ) ) {
					$done += $batch;
				}
				return array( 'done' => $done );
			},
			'forget_queue' => static function (): array {
				global $wpdb;
				$wpdb->query( "DELETE FROM {$wpdb->prefix}actionscheduler_actions WHERE status = 'pending'" );
				return array();
			},
			'orphans'      => static function (): array {
				// Pieces of orders without the order itself. `_deleted_from` is a note WooCommerce leaves after every deletion.
				global $wpdb;
				$orders = "SELECT ID FROM $wpdb->posts UNION SELECT id FROM {$wpdb->prefix}wc_orders";
				$left   = array();
				foreach ( array( 'wc_order_addresses', 'wc_order_operational_data', 'wc_orders_meta', 'woocommerce_order_items', 'wc_reserved_stock', 'shopfront_orders' ) as $table ) {
					$left[ $table ] = (int) $wpdb->get_var( "SELECT COUNT(*) FROM {$wpdb->prefix}$table WHERE ( order_id IS NULL OR order_id NOT IN ( $orders ) )" . ( 'wc_orders_meta' === $table ? " AND meta_key <> '_deleted_from'" : '' ) );
				}
				$left['postmeta'] = (int) $wpdb->get_var( "SELECT COUNT(*) FROM $wpdb->postmeta WHERE meta_key = '_order_key' AND post_id NOT IN ( $orders )" );
				$left['notes']    = (int) $wpdb->get_var( "SELECT COUNT(*) FROM $wpdb->comments WHERE comment_type = 'order_note' AND comment_post_ID NOT IN ( $orders )" );
				return array( 'left' => array_filter( $left ) );
			},
			'webhooks'     => static fn(): array => array(
				'webhooks' => array_map(
					static function ( $id ): array {
						$webhook = wc_get_webhook( $id );
						return array( 'id' => $id, 'status' => $webhook->get_status(), 'failures' => $webhook->get_failure_count() );
					},
					WC_Data_Store::load( 'webhook' )->get_webhooks_ids()
				),
			),
			'webhooks_on'  => static function (): array {
				ShopfrontBridge\Webhooks::switch_on();
				return array();
			},
		);
		$action = substr( strtok( (string) $_SERVER['REQUEST_URI'], '?' ), 8 );
		$in     = (array) json_decode( (string) file_get_contents( 'php://input' ), true );
		$answer = $do[ $action ]( $in );
		// Webhooks are queued when the process ends.
		wp_send_json( $answer );
	},
	99
);
