<?php
/**
 * Table, role and key.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

/** What the plugin needs in the database, and access for the bot. */
final class Setup {

	public const CAPABILITY = 'shopfront_sell';

	private const ROLE    = 'shopfront_bot';
	private const VERSION = 'shopfront_bridge_version';
	private const USER    = 'shopfront_bridge_user';

	/** Installs after an update that did not run the activation hook. */
	public static function maybe_install(): void {
		if ( get_option( self::VERSION ) !== VERSION ) {
			self::install();
		}
	}

	/** Creates the table and the role. */
	public static function install(): void {
		global $wpdb;
		require_once ABSPATH . 'wp-admin/includes/upgrade.php';
		$table   = $wpdb->prefix . 'shopfront_orders';
		$charset = $wpdb->get_charset_collate();
		dbDelta(
			"CREATE TABLE $table (
			order_key char(36) CHARACTER SET ascii NOT NULL,
			order_id bigint(20) unsigned DEFAULT NULL,
			attempt char(36) CHARACTER SET ascii NOT NULL,
			request_hash char(64) CHARACTER SET ascii NOT NULL,
			payment varchar(10) NOT NULL,
			status varchar(40) NOT NULL,
			revision int(10) unsigned NOT NULL,
			transaction_id varchar(190) DEFAULT NULL,
			PRIMARY KEY  (order_key),
			UNIQUE KEY order_id (order_id)
			) ENGINE=InnoDB $charset;"
		);
		// One capability that nothing else in WordPress asks for: no reading of customers, orders or users.
		remove_role( self::ROLE );
		add_role( self::ROLE, 'Shopfront bot', array( self::CAPABILITY => true ) );
		update_option( self::VERSION, VERSION );
	}

	/**
	 * What the bot checks when it starts.
	 *
	 * @return array<string, mixed>
	 */
	public static function status(): array {
		$cash = WC()->payment_gateways()->payment_gateways()['cod'] ?? null;
		return array(
			'bridge'      => VERSION,
			'woocommerce' => WC()->version,
			'name'        => Catalog::plain( (string) get_bloginfo( 'name' ) ),
			'currency'    => get_woocommerce_currency(),
			'accepts_cod' => 'yes' === ( $cash->enabled ?? 'no' ),
			'webhooks_ok' => Webhooks::working(),
		);
	}

	/**
	 * Gives the bot a new key and new webhooks. The old ones stop working.
	 *
	 * @param string $address Public address of the bot.
	 * @return array{key: string, secret: string, webhook_secret: string} Shown once and never again.
	 */
	public static function connect( string $address ): array {
		global $wpdb;
		$user_id = self::user();
		self::revoke_keys( $user_id );
		$key    = 'ck_' . wc_rand_hash();
		$secret = 'cs_' . wc_rand_hash();
		$saved  = $wpdb->insert(
			$wpdb->prefix . 'woocommerce_api_keys',
			array(
				'user_id'         => $user_id,
				'description'     => 'Shopfront bot',
				'permissions'     => 'read_write',
				'consumer_key'    => wc_api_hash( $key ),
				'consumer_secret' => $secret,
				'truncated_key'   => substr( $key, -7 ),
			)
		);
		if ( ! $saved ) {
			throw new \RuntimeException( 'The key could not be saved.' );
		}
		$webhook_secret = wp_generate_password( 48, false );
		Webhooks::create( untrailingslashit( $address ), $webhook_secret, $user_id );
		return compact( 'key', 'secret', 'webhook_secret' );
	}

	/** Takes the access away. */
	public static function disconnect(): void {
		Webhooks::delete();
		$user_id = (int) get_option( self::USER );
		if ( $user_id > 0 ) {
			self::revoke_keys( $user_id );
		}
	}

	/** Removes everything except the orders. */
	public static function uninstall(): void {
		global $wpdb;
		$user_id = (int) get_option( self::USER );
		if ( $user_id > 0 ) {
			self::revoke_keys( $user_id );
			require_once ABSPATH . 'wp-admin/includes/user.php';
			wp_delete_user( $user_id );
		}
		// WooCommerce may already be gone here, so its classes cannot be used.
		foreach ( (array) get_option( 'shopfront_bridge_webhooks', array() ) as $id ) {
			$wpdb->delete( $wpdb->prefix . 'wc_webhooks', array( 'webhook_id' => $id ) );
		}
		$wpdb->query( $wpdb->prepare( 'DROP TABLE IF EXISTS %i', $wpdb->prefix . 'shopfront_orders' ) );
		remove_role( self::ROLE );
		foreach ( array( self::VERSION, self::USER, 'shopfront_bridge_webhooks' ) as $option ) {
			delete_option( $option );
		}
	}

	/**
	 * The user the key belongs to.
	 *
	 * @return int
	 */
	private static function user(): int {
		$user = get_user_by( 'id', (int) get_option( self::USER ) );
		if ( ! $user ) {
			$user_id = wp_insert_user(
				array(
					// The random end keeps it apart from a person who already has this name.
					'user_login'   => 'shopfront-bot-' . strtolower( wp_generate_password( 6, false ) ),
					'user_pass'    => wp_generate_password( 64 ),
					'display_name' => 'Shopfront bot',
					'role'         => self::ROLE,
				)
			);
			if ( is_wp_error( $user_id ) ) {
				throw new \RuntimeException( $user_id->get_error_message() );
			}
			update_option( self::USER, $user_id );
			return $user_id;
		}
		$user->set_role( self::ROLE );
		return $user->ID;
	}

	/**
	 * Deletes the keys of the bot.
	 *
	 * @param int $user_id User.
	 */
	private static function revoke_keys( int $user_id ): void {
		global $wpdb;
		$wpdb->delete( $wpdb->prefix . 'woocommerce_api_keys', array( 'user_id' => $user_id ) );
	}
}
