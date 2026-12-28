<?php
/**
 * Messages for the bot.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

use WC_Webhook;

/**
 * Two ordinary WooCommerce webhooks that carry only an id.
 *
 * WooCommerce signs, sends and logs them. The bot then asks for the details with its own key, so names, addresses and
 * orders of the site never leave it.
 */
final class Webhooks {

	private const OPTION = 'shopfront_bridge_webhooks';
	private const HOOKS  = array(
		'product' => array(
			'woocommerce_new_product',
			'woocommerce_update_product',
			'woocommerce_new_product_variation',
			'woocommerce_update_product_variation',
			'wp_trash_post',
			'untrashed_post',
		),
		'order'   => array(
			'woocommerce_update_order',
			'woocommerce_trash_order',
			'woocommerce_untrash_order',
			'wp_trash_post',
			'untrashed_post',
		),
	);

	/** Adds the filters. */
	public static function register(): void {
		add_filter( 'woocommerce_webhook_hooks', array( self::class, 'hooks' ), 10, 2 );
		add_filter( 'woocommerce_webhook_should_deliver', array( self::class, 'should_deliver' ), 10, 3 );
		add_filter( 'woocommerce_webhook_payload', array( self::class, 'payload' ), 10, 4 );
		add_action( 'before_delete_post', array( self::class, 'on_delete' ) );
	}

	/**
	 * Tells about goods deleted for good. WooCommerce makes the message later, when nobody can say any more which product
	 * a variation belonged to.
	 *
	 * @param int $post_id Post.
	 */
	public static function on_delete( int $post_id ): void {
		$product = match ( get_post_type( $post_id ) ) {
			'product'           => $post_id,
			'product_variation' => (int) wp_get_post_parent_id( $post_id ),
			default             => 0,
		};
		$webhook = $product > 0 ? wc_get_webhook( self::ids()['product'] ?? 0 ) : null;
		if ( $webhook instanceof WC_Webhook && 'active' === $webhook->get_status() ) {
			// phpcs:ignore WooCommerce.Commenting.CommentHooks.MissingHookComment, WordPress.NamingConventions.PrefixAllGlobals.NonPrefixedHooknameFound -- The queue of WooCommerce itself.
			do_action( 'woocommerce_webhook_process_delivery', $webhook, $product );
		}
	}

	/**
	 * One webhook for everything that can happen to a product, one for orders.
	 *
	 * @param array<string> $hooks Hooks of the topic.
	 * @param int           $id    Webhook.
	 * @return array<string>
	 */
	public static function hooks( array $hooks, int $id ): array {
		return self::HOOKS[ self::ours( $id ) ?? '' ] ?? $hooks;
	}

	/**
	 * Keeps orders of the site to the site.
	 *
	 * @param bool       $yes     Decision of WooCommerce.
	 * @param WC_Webhook $webhook Webhook.
	 * @param mixed      $id      Order or product.
	 */
	public static function should_deliver( bool $yes, WC_Webhook $webhook, mixed $id ): bool {
		if ( ! $yes || 'order' !== self::ours( $webhook->get_id() ) ) {
			return $yes;
		}
		return is_numeric( $id ) && null !== Orders::key_of( (int) $id );
	}

	/**
	 * Only the id.
	 *
	 * @param mixed  $payload Data WooCommerce wanted to send.
	 * @param string $kind    Kind.
	 * @param mixed  $id      Order or product.
	 * @param int    $webhook Webhook.
	 */
	public static function payload( mixed $payload, string $kind, mixed $id, int $webhook ): mixed {
		$id = $id instanceof \WC_Product ? $id->get_id() : (int) $id;
		return match ( self::ours( $webhook ) ) {
			'product' => array( 'id' => (int) wp_get_post_parent_id( $id ) ?: $id ), // phpcs:ignore Universal.Operators.DisallowShortTernary.Found
			'order'   => array(
				'id'            => $id,
				'shopfront_key' => Orders::key_of( $id ),
			),
			default   => $payload,
		};
	}

	/**
	 * Replaces the webhooks with new ones.
	 *
	 * @param string $address Address of the bot.
	 * @param string $secret  Secret for the signature.
	 * @param int    $user_id Owner.
	 */
	public static function create( string $address, string $secret, int $user_id ): void {
		self::delete();
		$ids = array();
		foreach ( array_keys( self::HOOKS ) as $kind ) {
			$webhook = new WC_Webhook();
			$webhook->set_name( "Shopfront bot: $kind" );
			$webhook->set_status( 'active' );
			$webhook->set_topic( "$kind.updated" );
			$webhook->set_delivery_url( $address . '/hooks/shop' );
			$webhook->set_secret( $secret );
			$webhook->set_user_id( $user_id );
			$webhook->set_api_version( 'wp_api_v3' );
			$ids[ $kind ] = $webhook->save();
		}
		update_option( self::OPTION, $ids );
	}

	/** Deletes the webhooks. */
	public static function delete(): void {
		foreach ( self::ids() as $id ) {
			wc_get_webhook( $id )?->delete( true );
		}
		delete_option( self::OPTION );
	}

	/** Whether both are switched on. WooCommerce switches one off after several failures in a row. */
	public static function working(): bool {
		$ids = self::ids();
		foreach ( $ids as $id ) {
			if ( 'active' !== wc_get_webhook( $id )?->get_status() ) {
				return false;
			}
		}
		return count( $ids ) === count( self::HOOKS );
	}

	/** Switches them on again and forgets the failures. */
	public static function switch_on(): void {
		foreach ( self::ids() as $id ) {
			$webhook = wc_get_webhook( $id );
			if ( $webhook instanceof WC_Webhook ) {
				$webhook->set_status( 'active' );
				$webhook->set_failure_count( 0 );
				$webhook->save();
			}
		}
	}

	/** Where they go, or an empty string. */
	public static function address(): string {
		$first = array_values( self::ids() )[0] ?? 0;
		return (string) ( $first ? wc_get_webhook( $first )?->get_delivery_url() : '' );
	}

	/**
	 * Kind of our webhook, or null for somebody else's.
	 *
	 * @param int $id Webhook.
	 */
	private static function ours( int $id ): ?string {
		$kind = array_search( $id, self::ids(), true );
		return is_string( $kind ) ? $kind : null;
	}

	/**
	 * Our webhooks.
	 *
	 * @return array<string, int>
	 */
	private static function ids(): array {
		return array_map( 'intval', (array) get_option( self::OPTION, array() ) );
	}
}
