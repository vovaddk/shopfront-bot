<?php
/**
 * Prices, taxes and delivery.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

use WC_Cart;
use WC_Customer;
use WC_Product;
use WC_Shipping_Rate;

/**
 * Counts an order with the same basket as the checkout of the site, so sale prices, taxes, delivery zones and plugins
 * that change prices all work.
 */
final class Basket {

	/**
	 * Constructor.
	 *
	 * @param list<array<string, mixed>>      $lines       Lines with today's price and problems.
	 * @param array<string, WC_Shipping_Rate> $rates       Ways to deliver.
	 * @param string|null                     $shipping_id The chosen one.
	 */
	private function __construct(
		private readonly array $lines,
		private readonly array $rates,
		public readonly ?string $shipping_id,
	) {}

	/**
	 * Fills the basket of this request.
	 *
	 * @param list<array{offer_id: int, quantity: int}> $wanted      What the buyer wants.
	 * @param array<string, string>                     $contact     Where to.
	 * @param string|null                               $shipping_id How.
	 */
	public static function of( array $wanted, array $contact, ?string $shipping_id ): self {
		self::open( $contact );
		$cart  = WC()->cart;
		$lines = array();
		$taken = array();
		foreach ( $wanted as $line ) {
			$offer    = Catalog::offer( $line['offer_id'] );
			$quantity = $line['quantity'];
			$free     = 0;
			$key      = false;
			if ( $offer ) {
				// Two variations can share one pile on the shelf.
				$pile = $offer->get_stock_managed_by_id();
				$free = Catalog::free( $offer );
				$free = null === $free ? null : max( 0, $free - ( $taken[ $pile ] ?? 0 ) );
				if ( $offer->is_sold_individually() ) {
					$free = min( $free ?? 1, 1 );
				}
				$packed = min( $free ?? $quantity, $quantity );
				if ( $packed > 0 ) {
					$taken[ $pile ] = ( $taken[ $pile ] ?? 0 ) + $packed;
					$key            = self::put( $cart, $offer, $packed );
				}
			}
			$lines[] = array(
				'offer_id' => $line['offer_id'],
				'name'     => $offer ? Catalog::plain( $offer->get_name() ) : '',
				'quantity' => $quantity,
				'free'     => $free,
				'key'      => $key,
				'problem'  => match ( true ) {
					null === $offer => 'gone',
					0 === $free => 'out_of_stock',
					false === $key => 'gone',
					null !== $free && $free < $quantity => 'less_stock',
					default => null,
				},
			);
		}
		Catalog::stop_on_database_error();

		if ( null !== $shipping_id ) {
			WC()->session->set( 'chosen_shipping_methods', array( $shipping_id ) );
		}
		$cart->calculate_totals();
		$rates  = $cart->needs_shipping() ? ( WC()->shipping()->get_packages()[0]['rates'] ?? array() ) : array();
		$chosen = WC()->session->get( 'chosen_shipping_methods' )[0] ?? null;

		$contents = $cart->get_cart();
		foreach ( $lines as &$line ) {
			$item  = is_string( $line['key'] ) ? ( $contents[ $line['key'] ] ?? null ) : null;
			$total = $item ? (float) $item['line_total'] + (float) $item['line_tax'] : 0.0;
			$line  = array(
				'offer_id'  => $line['offer_id'],
				'name'      => $line['name'],
				'quantity'  => $line['quantity'],
				'available' => $line['free'],
				'unit'      => Catalog::money( $item ? $total / $item['quantity'] : 0.0 ),
				'total'     => Catalog::money( $total ),
				'problem'   => $line['problem'],
			);
		}
		unset( $line );
		return new self( $lines, $rates, is_string( $chosen ) && isset( $rates[ $chosen ] ) ? $chosen : null );
	}

	/**
	 * The answer for the bot.
	 *
	 * @return array<string, mixed>
	 */
	public function quote(): array {
		$cart = WC()->cart;
		return array(
			'currency'    => get_woocommerce_currency(),
			'lines'       => $this->lines,
			'shipping'    => array_values(
				array_map(
					static fn( WC_Shipping_Rate $rate ): array => array(
						'id'    => $rate->get_id(),
						'label' => Catalog::plain( $rate->get_label() ),
						'total' => Catalog::money( (float) $rate->get_cost() + (float) $rate->get_shipping_tax() ),
					),
					$this->rates
				)
			),
			'shipping_id' => $this->shipping_id,
			'items_total' => Catalog::money( (float) $cart->get_cart_contents_total() + (float) $cart->get_cart_contents_tax() ),
			'total'       => Catalog::money( (float) $cart->get_total( 'edit' ) ),
		);
	}

	/**
	 * Compares the basket with what the buyer agreed to.
	 *
	 * @param array<string, mixed> $request Request to place an order.
	 * @throws Refusal If anything is different.
	 */
	public function must_match( array $request ): void {
		foreach ( $this->lines as $line ) {
			if ( null !== $line['problem'] ) {
				throw new Refusal( 'out_of_stock', 409, array( 'lines' => $this->lines ) );
			}
		}
		if ( null === $this->shipping_id || $this->shipping_id !== $request['shipping_id'] ) {
			throw new Refusal( 'no_shipping' );
		}
		$now  = $this->quote();
		$same = $now['currency'] === $request['currency'] && Catalog::same_money( $now['total'], $request['expected_total'] );
		foreach ( $this->lines as $index => $line ) {
			$same = $same && Catalog::same_money( $line['unit'], $request['lines'][ $index ]['unit'] );
		}
		if ( ! $same ) {
			throw new Refusal( 'price_changed', 409, array( 'total' => $now['total'] ) );
		}
		if ( 'cod' === $request['payment'] && ! isset( WC()->payment_gateways()->get_available_payment_gateways()['cod'] ) ) {
			throw new Refusal( 'no_cash' );
		}
	}

	/**
	 * Starts an empty basket for a buyer the shop does not know.
	 *
	 * @param array<string, string> $contact Where to.
	 */
	private static function open( array $contact ): void {
		$shop = WC();
		include_once WC_ABSPATH . 'includes/wc-cart-functions.php';
		include_once WC_ABSPATH . 'includes/wc-notice-functions.php';
		$shop->session  = new MemorySession();
		$shop->customer = new WC_Customer( 0, true );
		$shop->cart     = new WC_Cart();
		$place          = array(
			'country'   => $shop->countries->get_base_country(),
			'state'     => '',
			'postcode'  => '',
			'city'      => sanitize_text_field( $contact['city'] ),
			'address_1' => sanitize_text_field( $contact['address'] ),
		);
		foreach ( $place as $field => $value ) {
			$shop->customer->{"set_billing_$field"}( $value );
			$shop->customer->{"set_shipping_$field"}( $value );
		}
		$shop->customer->set_calculated_shipping( true );
		// The bot has the whole address already, so there is nothing to wait for.
		add_filter( 'pre_option_woocommerce_shipping_cost_requires_address', static fn(): string => 'no' );
	}

	/**
	 * Puts an offer into the basket.
	 *
	 * @param WC_Cart    $cart     Basket.
	 * @param WC_Product $offer    Offer.
	 * @param int        $quantity How many.
	 * @return string|false Key of the line, or false if WooCommerce or a plugin does not allow it.
	 */
	private static function put( WC_Cart $cart, WC_Product $offer, int $quantity ): string|false {
		$parent = $offer->get_parent_id();
		$key    = $parent > 0 ? $cart->add_to_cart( $parent, $quantity, $offer->get_id() ) : $cart->add_to_cart( $offer->get_id(), $quantity );
		return is_string( $key ) ? $key : false;
	}
}
