<?php
/**
 * The addresses the bot calls.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

use WP_Error;
use WP_REST_Request;
use WP_REST_Response;

/**
 * REST routes under `wc-shopfront/v1`.
 *
 * The namespace starts with `wc-` because WooCommerce checks its API keys only for such routes.
 */
final class Api {

	private const ROUTE = 'wc-shopfront/v1';
	private const KEY   = '/orders/(?P<key>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})';

	/** Adds the routes. */
	public static function register(): void {
		$minutes = array(
			'type'     => 'integer',
			'minimum'  => 1,
			'maximum'  => 1440,
			'required' => true,
		);
		$text    = array(
			'type'     => 'string',
			'required' => true,
		);

		self::route( 'GET', '/status', static fn(): array => Setup::status() );
		self::route( 'GET', '/categories', static fn(): array => array( 'categories' => Catalog::categories() ) );
		self::route(
			'GET',
			'/catalog',
			static fn( WP_REST_Request $request ): array => Catalog::page( (int) $request['after'], (int) $request['limit'] ),
			array(
				'after' => array(
					'type'    => 'integer',
					'minimum' => 0,
					'default' => 0,
				),
				'limit' => array(
					'type'    => 'integer',
					'minimum' => 1,
					'maximum' => 100,
					'default' => 50,
				),
			)
		);
		self::route( 'GET', '/catalog/(?P<id>\d+)', static fn( WP_REST_Request $request ): array => Catalog::product( (int) $request['id'] ) );
		self::route(
			'POST',
			'/quote',
			static fn( WP_REST_Request $request ): array => Basket::of( $request['lines'], $request['contact'], $request['shipping_id'] )->quote(),
			self::basket_arguments( false )
		);
		self::route(
			'PUT',
			self::KEY,
			static fn( WP_REST_Request $request ): array => Orders::place( $request['key'], self::body( $request ) ),
			self::basket_arguments( true ) + array(
				'expected_total' => $text,
				'currency'       => $text,
				'payment'        => $text + array( 'enum' => array( 'card', 'cod' ) ),
				'hold_minutes'   => $minutes,
			)
		);
		self::route( 'GET', self::KEY, static fn( WP_REST_Request $request ): array => Orders::view( $request['key'] ) );
		self::route(
			'POST',
			self::KEY . '/hold',
			static fn( WP_REST_Request $request ): array => Orders::hold( $request['key'], (int) $request['minutes'] ),
			array( 'minutes' => $minutes )
		);
		self::route(
			'POST',
			self::KEY . '/paid',
			static fn( WP_REST_Request $request ): array => Orders::paid( $request['key'], self::body( $request ) ),
			array(
				'transaction_id'     => $text + array(
					'minLength' => 1,
					'maxLength' => 190,
				),
				'telegram_charge_id' => $text,
				'amount'             => $text,
				'currency'           => $text,
			)
		);
		self::route(
			'POST',
			self::KEY . '/cancel',
			static fn( WP_REST_Request $request ): array => Orders::cancel( $request['key'], $request['reason'] ),
			array( 'reason' => $text + array( 'enum' => array( 'buyer', 'expired', 'unpayable' ) ) )
		);
	}

	/**
	 * Adds one route that only the bot's key can use.
	 *
	 * @param string                                          $method    HTTP method.
	 * @param non-falsy-string                                $path      Path with parameters.
	 * @param \Closure(WP_REST_Request): array<string, mixed> $work      What to do.
	 * @param array<string, array<string, mixed>>             $arguments JSON schema of the parameters.
	 */
	private static function route( string $method, string $path, \Closure $work, array $arguments = array() ): void {
		register_rest_route(
			self::ROUTE,
			$path,
			array(
				'methods'             => $method,
				'callback'            => static fn( WP_REST_Request $request ) => self::answer( $work, $request ),
				'permission_callback' => static fn(): bool => current_user_can( Setup::CAPABILITY ),
				'args'                => $arguments,
			)
		);
	}

	/**
	 * Does the work as a guest of the shop, and turns exceptions into answers.
	 *
	 * @param \Closure(WP_REST_Request): array<string, mixed> $work    What to do.
	 * @param WP_REST_Request                                 $request Request.
	 */
	private static function answer( \Closure $work, WP_REST_Request $request ): WP_REST_Response|WP_Error {
		// Prices and visibility must be those of a stranger, not of the user the key belongs to.
		wp_set_current_user( 0 );
		try {
			return new WP_REST_Response( $work( $request ) );
		} catch ( Refusal $refusal ) {
			return new WP_Error( 'shopfront_' . $refusal->reason, $refusal->reason, array( 'status' => $refusal->status ) + $refusal->details );
		} catch ( Busy $busy ) {
			return new WP_Error( 'bridge_busy', $busy->getMessage(), array( 'status' => 503 ) );
		} catch ( \Throwable $error ) {
			// The request holds a name and a phone number, so only the place of the error is written down.
			wc_get_logger()->error(
				sprintf( '%s at %s:%d: %s', $error::class, basename( $error->getFile() ), $error->getLine(), $error->getMessage() ),
				array( 'source' => 'shopfront-bridge' )
			);
			return new WP_Error( 'bridge_failed', 'Internal error', array( 'status' => 500 ) );
		}
	}

	/**
	 * The JSON body, without what came from the address.
	 *
	 * @param WP_REST_Request $request Request.
	 * @return array<string, mixed>
	 */
	private static function body( WP_REST_Request $request ): array {
		$body = $request->get_json_params();
		return is_array( $body ) ? $body : array();
	}

	/**
	 * What `quote` and `place` have in common.
	 *
	 * @param bool $priced Whether the lines must say the price the buyer saw.
	 * @return array<string, array<string, mixed>>
	 */
	private static function basket_arguments( bool $priced ): array {
		$line = array(
			'offer_id' => array(
				'type'     => 'integer',
				'minimum'  => 1,
				'required' => true,
			),
			'quantity' => array(
				'type'     => 'integer',
				'minimum'  => 1,
				'maximum'  => 999,
				'required' => true,
			),
		);
		if ( $priced ) {
			$line['unit'] = array(
				'type'     => 'string',
				'required' => true,
			);
		}
		$contact = array();
		foreach ( array( 'first_name', 'last_name', 'phone', 'city', 'address', 'note' ) as $field ) {
			$contact[ $field ] = array(
				'type'      => 'string',
				'maxLength' => 500,
				'required'  => 'note' !== $field,
			);
		}
		return array(
			'lines'       => array(
				'type'     => 'array',
				'minItems' => 1,
				'maxItems' => 100,
				'items'    => array(
					'type'       => 'object',
					'properties' => $line,
				),
				'required' => true,
			),
			'contact'     => array(
				'type'       => 'object',
				'properties' => $contact,
				'required'   => true,
			),
			'shipping_id' => array(
				'type'    => array( 'string', 'null' ),
				'default' => null,
			),
		);
	}
}
