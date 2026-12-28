<?php
/**
 * Orders of the bot.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

use Automattic\WooCommerce\Checkout\Helpers\ReserveStock;
use Automattic\WooCommerce\Checkout\Helpers\ReserveStockException;
use Automattic\WooCommerce\Utilities\OrderUtil;
use WC_Order;

/**
 * Every order has a key chosen by the bot before the first request. Repeating a request with the same key continues the
 * same order from wherever it stopped, so a lost answer never makes a second one.
 */
final class Orders {

	public const CREATED_VIA = 'shopfront-bot';

	private const LOCK_SECONDS = 10;
	private const ATTEMPTS     = 5;
	private const TAKES_STOCK  = array( 'processing', 'on-hold', 'completed' );

	/** Adds the hooks. */
	public static function register(): void {
		add_action( 'woocommerce_order_status_changed', array( self::class, 'on_status_changed' ), 5, 3 );
		if ( version_compare( WC()->version, '11.3.1', '<' ) ) {
			add_filter( 'woocommerce_query_for_reserved_stock', array( self::class, 'count_accepted_too' ) );
		}
	}

	/**
	 * Closes a gap that WooCommerce closed itself in 11.3.1: an accepted order stops holding its goods a moment before
	 * they are taken from the shelf, and somebody else can buy the last piece in between.
	 *
	 * @param string $query Query that counts what is held.
	 */
	public static function count_accepted_too( string $query ): string {
		return str_replace( "'wc-checkout-draft', 'wc-pending'", "'wc-checkout-draft', 'wc-pending', 'wc-processing', 'wc-on-hold', 'wc-completed'", $query );
	}

	/**
	 * Name of the table.
	 */
	public static function table(): string {
		global $wpdb;
		return $wpdb->prefix . 'shopfront_orders';
	}

	/**
	 * Creates an order, or continues the one with this key.
	 *
	 * @param string               $key     Key from the bot.
	 * @param array<string, mixed> $request What to order.
	 * @return array<string, mixed>
	 */
	public static function place( string $key, array $request ): array {
		return self::alone(
			$key,
			static function () use ( $key, $request ): array {
				$hash = self::fingerprint( $request );
				$row  = self::row( $key );
				if ( null === $row ) {
					$basket = Basket::of( $request['lines'], $request['contact'], $request['shipping_id'] );
					$basket->must_match( $request );
					self::create( $key, $hash, $request );
					$row = self::row( $key ) ?? throw new Busy( 'not saved' );
				} elseif ( ! hash_equals( $row->request_hash, $hash ) ) {
					throw new Refusal( 'key_reused' );
				}
				$order = self::order( $row );
				// Revision 1 means nobody has touched the order since it was created.
				if ( 'cod' === $row->payment && 1 === (int) $row->revision && $order->has_status( 'pending' ) ) {
					// phpcs:ignore WooCommerce.Commenting.CommentHooks.MissingHookComment, WordPress.NamingConventions.PrefixAllGlobals.NonPrefixedHooknameFound -- The filter of the payment method itself.
					$status = apply_filters( 'woocommerce_cod_process_payment_order_status', 'processing', $order );
					$order->update_status( $status, __( 'Payment to be made upon delivery.', 'shopfront-bridge' ) );
					// WooCommerce does not say when it could not save the status.
					if ( 'pending' !== $status && 'pending' === self::status_now( $order->get_id() ) ) {
						throw new Busy( 'status not saved' );
					}
				}
				self::settle_stock( $order );
				return self::view( $key );
			}
		);
	}

	/**
	 * What the bot may know about an order.
	 *
	 * The revision is read before the status. An old revision with a new status is asked about again, but a new
	 * revision with an old status would be believed.
	 *
	 * @param string $key Key.
	 * @return array<string, mixed>
	 */
	public static function view( string $key ): array {
		$row    = self::row( $key ) ?? throw new Refusal( 'no_order', 404 );
		$order  = self::order( $row );
		$status = self::status_now( (int) $row->order_id );
		if ( $status !== $row->status ) {
			// The process that changed the status died before counting it, or is about to.
			self::count_change( (int) $row->order_id, $status, (int) $row->revision );
			$row    = self::row( $key ) ?? throw new Refusal( 'no_order', 404 );
			$status = self::status_now( (int) $row->order_id );
		}
		return array(
			'id'       => (int) $row->order_id,
			'key'      => $key,
			'number'   => (string) $order->get_order_number(),
			'status'   => $status,
			'revision' => (int) $row->revision,
			'total'    => Catalog::money( (float) $order->get_total() ),
			'currency' => $order->get_currency(),
			'paid'     => null !== $order->get_date_paid(),
		);
	}

	/**
	 * Keeps the goods while the buyer pays.
	 *
	 * @param string $key     Key.
	 * @param int    $minutes How long from now.
	 * @return array<string, mixed>
	 */
	public static function hold( string $key, int $minutes ): array {
		return self::alone(
			$key,
			static function () use ( $key, $minutes ): array {
				$row   = self::row( $key ) ?? throw new Refusal( 'no_order', 404 );
				$order = self::order( $row );
				if ( ! $order->has_status( 'pending' ) || null !== $row->transaction_id ) {
					throw new Refusal( 'not_payable' );
				}
				foreach ( $order->get_items() as $item ) {
					// WooCommerce skips lines whose product was deleted. Money must not be taken for them.
					if ( ! $item instanceof \WC_Order_Item_Product || ! $item->get_product() ) {
						throw new Refusal( 'out_of_stock' );
					}
				}
				// Always a new time: when nothing in the row changes, WooCommerce takes that for a shortage.
				self::reserve( $order, max( $minutes, self::minutes_left( $order->get_id() ) + 1 ) );
				return self::view( $key );
			}
		);
	}

	/**
	 * Marks an order as paid.
	 *
	 * @param string                $key     Key.
	 * @param array<string, string> $payment What Telegram said.
	 * @return array<string, mixed>
	 */
	public static function paid( string $key, array $payment ): array {
		return self::alone(
			$key,
			static function () use ( $key, $payment ): array {
				global $wpdb;
				$row         = self::row( $key ) ?? throw new Refusal( 'no_order', 404 );
				$order       = self::order( $row );
				$transaction = $payment['transaction_id'];
				if ( null === $row->transaction_id ) {
					$reason = match ( true ) {
						null !== $order->get_date_paid() => 'already_paid',
						! $order->has_status( 'pending' ) => 'not_payable',
						! Catalog::same_money( (string) $order->get_total(), $payment['amount'] ) || $order->get_currency() !== $payment['currency'] => 'wrong_amount',
						default => null,
					};
					if ( null !== $reason ) {
						self::tell_about_money( $order, $payment );
						throw new Refusal( $reason );
					}
					// Written first: if the rest dies, a repeat with this transaction finishes the work.
					$wpdb->update( self::table(), array( 'transaction_id' => $transaction ), array( 'order_key' => $key ) );
					Catalog::stop_on_database_error();
				} elseif ( $row->transaction_id !== $transaction ) {
					self::tell_about_money( $order, $payment );
					throw new Refusal( 'already_paid' );
				}
				if ( null === $order->get_date_paid() ) {
					$order->update_meta_data( '_shopfront_telegram_charge_id', $payment['telegram_charge_id'] );
					$saved = $order->payment_complete( $transaction );
					$order = self::order( $row );
					if ( ! $saved || null === $order->get_date_paid() ) {
						throw new Busy( 'payment not saved' );
					}
				}
				self::settle_stock( $order );
				return self::view( $key );
			}
		);
	}

	/**
	 * Cancels an order nobody paid for.
	 *
	 * @param string $key    Key.
	 * @param string $reason Why.
	 * @return array<string, mixed>
	 */
	public static function cancel( string $key, string $reason ): array {
		return self::alone(
			$key,
			static function () use ( $key, $reason ): array {
				$row   = self::row( $key ) ?? throw new Refusal( 'no_order', 404 );
				$order = self::order( $row );
				if ( ! $order->has_status( 'cancelled' ) ) {
					if ( null !== $row->transaction_id || null !== $order->get_date_paid() || ! $order->has_status( array( 'pending', 'on-hold', 'processing' ) ) ) {
						throw new Refusal( 'not_cancellable' );
					}
					$order->update_status(
						'cancelled',
						match ( $reason ) {
							'buyer'   => __( 'The buyer cancelled the order in Telegram.', 'shopfront-bridge' ),
							'expired' => __( 'Not paid in time in Telegram.', 'shopfront-bridge' ),
							default   => __( 'Telegram cannot take a payment for this order.', 'shopfront-bridge' ),
						}
					);
					// Only now may the goods go back. A repeat finishes what was not saved.
					if ( 'cancelled' !== self::status_now( $order->get_id() ) ) {
						throw new Busy( 'cancellation not saved' );
					}
				}
				wc_maybe_increase_stock_levels( $order->get_id() );
				return self::view( $key );
			}
		);
	}

	/**
	 * Counts a change made by anybody: a manager, another plugin or the bot.
	 *
	 * @param int    $order_id Order.
	 * @param string $from     Old status.
	 * @param string $to       New status.
	 */
	public static function on_status_changed( int $order_id, string $from, string $to ): void {
		// WooCommerce announces a change even if the database refused to save it.
		if ( null !== self::key_of( $order_id ) && self::status_now( $order_id ) === $to ) {
			self::count_change( $order_id, $to );
		}
	}

	/**
	 * Key of an order of the bot, or null for any other order.
	 *
	 * @param int $order_id Order.
	 */
	public static function key_of( int $order_id ): ?string {
		global $wpdb;
		return $wpdb->get_var( $wpdb->prepare( 'SELECT order_key FROM %i WHERE order_id = %d', self::table(), $order_id ) );
	}

	/**
	 * Saves the order, its key and the hold on the goods together or not at all.
	 *
	 * @param string               $key     Key.
	 * @param string               $hash    Fingerprint of the request.
	 * @param array<string, mixed> $request Request that matches the basket.
	 * @throws Refusal If somebody else took the last piece.
	 * @throws Busy If the database could not save it.
	 */
	private static function create( string $key, string $hash, array $request ): void {
		for ( $attempt = 0; $attempt < self::ATTEMPTS; $attempt++ ) {
			usleep( $attempt * wp_rand( 10000, 50000 ) );
			if ( self::try_to_create( $key, $hash, $request ) ) {
				return;
			}
		}
		throw new Busy( 'conflict' );
	}

	/**
	 * One attempt.
	 *
	 * When two transactions collide, the database undoes the whole of one of them, and PHP is not told: the queries that
	 * follow are saved one by one, outside of any transaction. So the row with the key is written first. If it is not
	 * there at the end, neither is the transaction, and whatever was saved after that has to be removed.
	 *
	 * The same happens when the connection breaks and WordPress quietly opens a new one. Then the lock is gone too, and
	 * another request may have written its own row for this key. So each attempt signs its row and looks only for that.
	 *
	 * @param string               $key     Key.
	 * @param string               $hash    Fingerprint of the request.
	 * @param array<string, mixed> $request Request that matches the basket.
	 * @return bool False if it has to be tried again.
	 * @throws Busy If another request has just made an order with this key.
	 * @throws \Throwable What went wrong, unless a collision was the reason.
	 */
	private static function try_to_create( string $key, string $hash, array $request ): bool {
		global $wpdb;
		$mine    = array(
			'order_key' => $key,
			'attempt'   => wp_generate_uuid4(),
		);
		$order   = null;
		$problem = null;
		$watch   = static function ( WC_Order $made ) use ( &$order ): void {
			$order = $made;
		};
		wc_transaction_query( 'start', true );
		$saved = $wpdb->insert(
			self::table(),
			$mine + array(
				'request_hash' => $hash,
				'payment'      => $request['payment'],
				'status'       => 'pending',
				'revision'     => 1,
			)
		);
		if ( 1 !== $saved ) {
			wc_transaction_query( 'rollback', true );
			return null === self::row( $key ) ? false : throw new Busy( 'another request was faster' );
		}
		add_action( 'woocommerce_checkout_create_order', $watch, 1 );
		try {
			$order = self::checkout( $request );
			$wpdb->update(
				self::table(),
				array(
					'order_id' => $order->get_id(),
					'status'   => $order->get_status(),
				),
				$mine
			);
			self::reserve( $order, $request['hold_minutes'] );
		} catch ( \Throwable $error ) {
			$problem = $error;
		} finally {
			remove_action( 'woocommerce_checkout_create_order', $watch, 1 );
		}
		$whole = self::has_row( $mine );
		if ( $whole && null === $problem ) {
			wc_transaction_query( 'commit', true );
			return true;
		}
		wc_transaction_query( 'rollback', true );
		// A row that survives the rollback means that a plugin ended our transaction, or that the tables have none.
		if ( ! $whole || self::has_row( $mine ) ) {
			self::sweep( $mine, $order );
		}
		if ( $whole && null !== $problem ) {
			throw $problem;
		}
		return false;
	}

	/**
	 * Removes what a rollback did not.
	 *
	 * @param array{order_key: string, attempt: string} $mine  The row of this attempt.
	 * @param WC_Order|null                             $order Order, if it got that far.
	 */
	private static function sweep( array $mine, ?WC_Order $order ): void {
		global $wpdb;
		if ( null !== $order && ! self::id_was_reused( $order ) ) {
			$id = $order->get_id();
			( new ReserveStock() )->release_stock_for_order( $order );
			// If the order lives in the posts and its post is gone, or was never saved, deleting it does not touch the rest.
			$items = $order->get_items( array( 'line_item', 'shipping', 'fee', 'tax', 'coupon' ) );
			$ids   = array_map( static fn( $item ) => $item->get_id(), array_values( $items ) );
			if ( $id > 0 ) {
				$ids = array_merge( $ids, $wpdb->get_col( $wpdb->prepare( 'SELECT order_item_id FROM %i WHERE order_id = %d', $wpdb->prefix . 'woocommerce_order_items', $id ) ) );
			}
			foreach ( array_filter( array_unique( array_map( 'intval', $ids ) ) ) as $item_id ) {
				wc_delete_order_item( $item_id );
			}
			$order->delete( true );
			clean_post_cache( $id );
			if ( $id > 0 && null === get_post( $id ) ) {
				$wpdb->delete( $wpdb->postmeta, array( 'post_id' => $id ) );
				foreach ( $wpdb->get_col( $wpdb->prepare( 'SELECT comment_ID FROM %i WHERE comment_post_ID = %d', $wpdb->comments, $id ) ) as $note ) {
					wp_delete_comment( (int) $note, true );
				}
			}
		}
		$wpdb->delete( self::table(), $mine );
	}

	/**
	 * Whether the id of an undone order already belongs to something else.
	 *
	 * An old database that restarts in the middle can give the same number again.
	 *
	 * @param WC_Order $order Order that was undone.
	 */
	private static function id_was_reused( WC_Order $order ): bool {
		$id = $order->get_id();
		if ( $id <= 0 ) {
			return false;
		}
		clean_post_cache( $id );
		$post = get_post( $id );
		if ( null !== $post && ! in_array( $post->post_type, array( 'shop_order', 'shop_order_placehold' ), true ) ) {
			return true;
		}
		$stored = wc_get_order( $id );
		return $stored instanceof WC_Order && ! in_array( $stored->get_order_key(), array( '', $order->get_order_key() ), true );
	}

	/**
	 * Whether the row of this attempt is in the table at this moment.
	 *
	 * @param array{order_key: string, attempt: string} $mine The row.
	 */
	private static function has_row( array $mine ): bool {
		global $wpdb;
		return '1' === (string) $wpdb->get_var( $wpdb->prepare( 'SELECT COUNT(*) FROM %i WHERE order_key = %s AND attempt = %s', self::table(), $mine['order_key'], $mine['attempt'] ) );
	}

	/**
	 * Lets WooCommerce make an order from the basket.
	 *
	 * @param array<string, mixed> $request Request.
	 * @throws Busy If it could not.
	 */
	private static function checkout( array $request ): WC_Order {
		$contact = $request['contact'];
		$person  = array(
			'first_name' => sanitize_text_field( $contact['first_name'] ),
			'last_name'  => sanitize_text_field( $contact['last_name'] ),
			'phone'      => sanitize_text_field( $contact['phone'] ),
			'city'       => sanitize_text_field( $contact['city'] ),
			'address_1'  => sanitize_text_field( $contact['address'] ),
			'country'    => WC()->countries->get_base_country(),
		);
		$data    = array(
			'payment_method' => 'cod' === $request['payment'] ? 'cod' : 'shopfront_telegram',
			'order_comments' => sanitize_textarea_field( $contact['note'] ?? '' ),
		);
		foreach ( $person as $field => $value ) {
			$data[ "billing_$field" ]  = $value;
			$data[ "shipping_$field" ] = $value;
		}
		$mark = static function ( WC_Order $order ): void {
			// WooCommerce cancels unpaid orders only when they come from its own checkout. The bot does it for these,
			// because it knows whether a payment is on its way.
			$order->set_created_via( self::CREATED_VIA );
			if ( 'shopfront_telegram' === $order->get_payment_method() ) {
				$order->set_payment_method_title( __( 'Card in Telegram', 'shopfront-bridge' ) );
			}
		};
		add_action( 'woocommerce_checkout_create_order', $mark );
		remove_action( 'woocommerce_checkout_order_created', 'wc_reserve_stock_for_order' ); // Done with our own time limit.
		try {
			$order_id = WC()->checkout()->create_order( $data );
		} finally {
			remove_action( 'woocommerce_checkout_create_order', $mark );
			add_action( 'woocommerce_checkout_order_created', 'wc_reserve_stock_for_order' );
		}
		$order = is_int( $order_id ) ? wc_get_order( $order_id ) : false;
		return $order instanceof WC_Order ? $order : throw new Busy( 'order not saved' );
	}

	/**
	 * Holds the goods. WooCommerce does it in one query, so two orders cannot hold the same last piece.
	 *
	 * @param WC_Order $order   Order.
	 * @param int      $minutes How long.
	 * @throws Refusal If there are not enough.
	 */
	private static function reserve( WC_Order $order, int $minutes ): void {
		try {
			( new ReserveStock() )->reserve_stock_for_order( $order, $minutes );
		} catch ( ReserveStockException $exception ) {
			throw new Refusal( 'out_of_stock' );
		}
	}

	/**
	 * Finishes what a dead process left: takes the goods of an accepted order from the shelf. Does nothing the second time.
	 *
	 * @param WC_Order $order Order.
	 */
	private static function settle_stock( WC_Order $order ): void {
		if ( $order->has_status( self::TAKES_STOCK ) ) {
			wc_maybe_reduce_stock_levels( $order->get_id() );
			// The hold ends with the sale. WooCommerce does this in a hook that a dead process never reached.
			wc_release_stock_for_order( $order );
		}
	}

	/**
	 * Tells the manager about money that does not belong to the order. Once for each payment.
	 *
	 * @param WC_Order              $order   Order.
	 * @param array<string, string> $payment Payment.
	 */
	private static function tell_about_money( WC_Order $order, array $payment ): void {
		$told = (array) $order->get_meta( '_shopfront_unexpected_payments' );
		if ( in_array( $payment['transaction_id'], $told, true ) ) {
			return;
		}
		$order->update_meta_data( '_shopfront_unexpected_payments', array_values( array_filter( array( ...$told, $payment['transaction_id'] ) ) ) );
		$order->save();
		$order->add_order_note(
			sprintf(
				/* translators: 1: amount, 2: currency, 3: transaction id */
				__( 'Telegram took a payment of %1$s %2$s that this order did not expect (%3$s). Please return it in the dashboard of the payment provider.', 'shopfront-bridge' ),
				$payment['amount'],
				$payment['currency'],
				$payment['transaction_id']
			)
		);
	}

	/**
	 * Runs the work while no other request touches the same order.
	 *
	 * @param string                           $key  Key.
	 * @param \Closure(): array<string, mixed> $work Work.
	 * @return array<string, mixed>
	 * @throws Busy If the other request takes too long.
	 */
	private static function alone( string $key, \Closure $work ): array {
		global $wpdb;
		$name = 'shopfront_' . md5( DB_NAME . $wpdb->prefix . $key );
		if ( '1' !== (string) $wpdb->get_var( $wpdb->prepare( 'SELECT GET_LOCK(%s, %d)', $name, self::LOCK_SECONDS ) ) ) {
			throw new Busy( 'the order is being changed' );
		}
		// The payment methods add their hooks when they are loaded. Without them WooCommerce takes an order that will be
		// paid on delivery for a paid one.
		WC()->payment_gateways();
		try {
			return $work();
		} finally {
			$wpdb->query( $wpdb->prepare( 'SELECT RELEASE_LOCK(%s)', $name ) );
		}
	}

	/**
	 * The row of an order.
	 *
	 * @param string $key Key.
	 * @return object{order_key: string, order_id: string, request_hash: string, payment: string, status: string, revision: string, transaction_id: string|null}|null
	 */
	private static function row( string $key ): ?object {
		global $wpdb;
		$row = $wpdb->get_row( $wpdb->prepare( 'SELECT * FROM %i WHERE order_key = %s', self::table(), $key ) );
		if ( null === $row ) {
			Catalog::stop_on_database_error();
		}
		return $row;
	}

	/**
	 * The order of a row.
	 *
	 * @param object{order_id: string} $row Row.
	 * @throws Refusal If somebody deleted it.
	 */
	private static function order( object $row ): WC_Order {
		$order = wc_get_order( (int) $row->order_id );
		if ( $order instanceof WC_Order ) {
			return $order;
		}
		Catalog::stop_on_database_error();
		throw new Refusal( 'no_order', 404 );
	}

	/**
	 * Status straight from the database, past every cache.
	 *
	 * @param int $order_id Order.
	 */
	private static function status_now( int $order_id ): string {
		global $wpdb;
		$status = OrderUtil::custom_orders_table_usage_is_enabled()
			? $wpdb->get_var( $wpdb->prepare( 'SELECT status FROM %i WHERE id = %d', $wpdb->prefix . 'wc_orders', $order_id ) )
			: $wpdb->get_var( $wpdb->prepare( "SELECT post_status FROM {$wpdb->posts} WHERE ID = %d", $order_id ) );
		if ( ! is_string( $status ) ) {
			throw new Busy( 'status' );
		}
		return OrderUtil::remove_status_prefix( $status );
	}

	/**
	 * Adds one to the revision, once for each change.
	 *
	 * @param int      $order_id Order.
	 * @param string   $status   New status.
	 * @param int|null $seen     Revision the caller saw, if it only repairs.
	 */
	private static function count_change( int $order_id, string $status, ?int $seen = null ): void {
		global $wpdb;
		$wpdb->query(
			$wpdb->prepare(
				'UPDATE %i SET revision = revision + 1, status = %s WHERE order_id = %d AND status <> %s AND ( %d = 0 OR revision = %d )',
				self::table(),
				$status,
				$order_id,
				$status,
				$seen ?? 0,
				$seen ?? 0
			)
		);
	}

	/**
	 * How long the goods are still held.
	 *
	 * @param int $order_id Order.
	 */
	private static function minutes_left( int $order_id ): int {
		global $wpdb;
		return (int) $wpdb->get_var(
			$wpdb->prepare( 'SELECT CEIL( MAX( TIMESTAMPDIFF( SECOND, NOW(), expires ) ) / 60 ) FROM %i WHERE order_id = %d', $wpdb->prefix . 'wc_reserved_stock', $order_id )
		);
	}

	/**
	 * The same for the same request, whatever the order of its fields.
	 *
	 * @param array<string, mixed> $request Request.
	 */
	private static function fingerprint( array $request ): string {
		$sort = static function ( array &$value ) use ( &$sort ): void {
			if ( ! array_is_list( $value ) ) {
				ksort( $value );
			}
			foreach ( $value as &$inner ) {
				if ( is_array( $inner ) ) {
					$sort( $inner );
				}
			}
		};
		$sort( $request );
		return hash( 'sha256', (string) wp_json_encode( $request ) );
	}
}
