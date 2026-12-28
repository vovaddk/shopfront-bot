<?php
/**
 * What the bot may sell.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

use WC_Product;
use WC_Product_Variable;
use WC_Product_Variation;

/**
 * Reads products the way a stranger sees them on the site.
 *
 * An "offer" is what can be put in a basket: a simple product or one variation.
 */
final class Catalog {

	/**
	 * One page of the catalogue, ordered by id so that changes during the reading skip nothing.
	 *
	 * @param int $after Last id of the previous page.
	 * @param int $limit How many products to look at.
	 * @return array{products: list<array<string, mixed>>, next_after: int|null}
	 */
	public static function page( int $after, int $limit ): array {
		global $wpdb;
		$ids = $wpdb->get_col(
			$wpdb->prepare(
				"SELECT ID FROM {$wpdb->posts} WHERE post_type = 'product' AND post_status = 'publish' AND ID > %d ORDER BY ID LIMIT %d",
				$after,
				$limit
			)
		);
		self::stop_on_database_error();
		$products = array();
		foreach ( $ids as $id ) {
			$found = self::describe( (int) $id );
			if ( null !== $found ) {
				$products[] = $found;
			}
		}
		self::stop_on_database_error();
		return array(
			'products'   => $products,
			'next_after' => count( $ids ) === $limit ? (int) end( $ids ) : null,
		);
	}

	/**
	 * One product.
	 *
	 * @param int $id Product.
	 * @return array<string, mixed>
	 * @throws Refusal If the bot must not sell it.
	 */
	public static function product( int $id ): array {
		$found = self::describe( $id );
		// "Not found" removes the product from the bot, so a database that is down must not say it.
		self::stop_on_database_error();
		return $found ?? throw new Refusal( 'no_product', 404 );
	}

	/**
	 * The tree of categories in the order of the site.
	 *
	 * @return list<array{id: int, parent_id: int, name: string, position: int}>
	 */
	public static function categories(): array {
		$terms = get_terms(
			array(
				'taxonomy'   => 'product_cat',
				'hide_empty' => false,
			)
		);
		if ( ! is_array( $terms ) ) {
			throw new Busy( 'categories' );
		}
		self::stop_on_database_error();
		$found = array();
		foreach ( array_values( $terms ) as $position => $term ) {
			$found[] = array(
				'id'        => $term->term_id,
				'parent_id' => $term->parent,
				'name'      => self::plain( $term->name ),
				'position'  => $position,
			);
		}
		return $found;
	}

	/**
	 * Finds what can be put in a basket.
	 *
	 * @param int $id Offer.
	 */
	public static function offer( int $id ): ?WC_Product {
		$offer = wc_get_product( $id );
		if ( ! $offer instanceof WC_Product || ! in_array( $offer->get_type(), array( 'simple', 'variation' ), true ) ) {
			return null;
		}
		$product = $offer;
		if ( $offer instanceof WC_Product_Variation ) {
			$product = wc_get_product( $offer->get_parent_id() );
			// "Any size" leaves the size open, and an offer must say exactly what will be packed.
			if ( ! $product instanceof WC_Product || ! $product->is_type( 'variable' ) || in_array( '', $offer->get_attributes(), true ) ) {
				return null;
			}
		}
		return self::is_public( $product ) && self::is_sellable( $offer ) ? $offer : null;
	}

	/**
	 * How many pieces can still be promised. Null means the shop does not count them.
	 *
	 * @param WC_Product $offer Offer.
	 */
	public static function free( WC_Product $offer ): ?int {
		if ( ! $offer->is_in_stock() ) {
			return 0;
		}
		if ( ! $offer->managing_stock() || $offer->backorders_allowed() ) {
			return null;
		}
		// Unpaid orders, from the bot and from the site, already hold some of them.
		return max( 0, (int) floor( (float) $offer->get_stock_quantity() - (float) wc_get_held_stock_quantity( $offer ) ) );
	}

	/**
	 * Text without tags and entities.
	 *
	 * @param string $html HTML.
	 */
	public static function plain( string $html ): string {
		$html = (string) preg_replace( '#</(p|div|li|h[1-6])>|<br\s*/?>#i', "\n", strip_shortcodes( $html ) );
		$text = html_entity_decode( wp_strip_all_tags( $html ), ENT_QUOTES | ENT_HTML5, 'UTF-8' );
		return trim( (string) preg_replace( array( '/[^\S\n]+/u', '/\s*\n\s*/u' ), array( ' ', "\n" ), $text ) );
	}

	/**
	 * Amount as the shop writes it.
	 *
	 * @param float|string $amount Amount.
	 */
	public static function money( float|string $amount ): string {
		return wc_format_decimal( $amount, wc_get_price_decimals() );
	}

	/**
	 * Compares amounts and not the way they are written: "100", "100.0" and "100.00" are one price.
	 *
	 * The bot always writes the decimals of the currency, and a shop may show prices without them.
	 *
	 * @param string $one     Amount.
	 * @param string $another Amount.
	 */
	public static function same_money( string $one, string $another ): bool {
		return wc_format_decimal( $one, 4 ) === wc_format_decimal( $another, 4 );
	}

	/**
	 * An empty answer from a broken connection looks like "there is nothing".
	 *
	 * @throws Busy If the last query failed.
	 */
	public static function stop_on_database_error(): void {
		global $wpdb;
		if ( '' !== $wpdb->last_error ) {
			throw new Busy( 'database' );
		}
	}

	/**
	 * Everything the Mini App shows about a product.
	 *
	 * @param int $id Product.
	 * @return array<string, mixed>|null
	 */
	private static function describe( int $id ): ?array {
		$product = wc_get_product( $id );
		if ( ! $product instanceof WC_Product || ! $product->is_type( array( 'simple', 'variable' ) ) || ! self::is_public( $product ) ) {
			return null;
		}
		$ids    = $product instanceof WC_Product_Variable ? $product->get_children() : array( $id );
		$offers = array_values( array_filter( array_map( array( self::class, 'offer' ), $ids ) ) );
		if ( array() === $offers ) {
			return null;
		}
		return array(
			'id'           => $id,
			'name'         => self::plain( $product->get_name() ),
			'summary'      => mb_substr( self::plain( $product->get_short_description() ), 0, 500 ),
			'description'  => mb_substr( self::plain( $product->get_description() ), 0, 5000 ),
			'images'       => self::images( $product ),
			'attributes'   => $product instanceof WC_Product_Variable ? self::attributes( $product, $offers ) : array(),
			'category_ids' => array_map( 'intval', $product->get_category_ids() ),
			'position'     => $product->get_menu_order(),
			'offers'       => array_map( array( self::class, 'describe_offer' ), $offers ),
		);
	}

	/**
	 * Everything the Mini App shows about an offer.
	 *
	 * @param WC_Product $offer Offer.
	 * @return array<string, mixed>
	 */
	private static function describe_offer( WC_Product $offer ): array {
		$free = self::free( $offer );
		return array(
			'id'            => $offer->get_id(),
			'options'       => (object) ( $offer instanceof WC_Product_Variation ? $offer->get_attributes() : array() ),
			'label'         => $offer instanceof WC_Product_Variation ? self::plain( wc_get_formatted_variation( $offer, true, false ) ) : '',
			'price'         => self::with_tax( $offer, (string) $offer->get_price() ),
			'regular_price' => self::with_tax( $offer, (string) $offer->get_regular_price() ),
			'in_stock'      => 0 !== $free,
			'stock_left'    => $free,
			'image'         => self::image( (int) $offer->get_image_id() ),
		);
	}

	/**
	 * What a buyer pays, whatever the shop shows on its pages.
	 *
	 * @param WC_Product $offer Offer.
	 * @param string     $price Price from the product.
	 */
	private static function with_tax( WC_Product $offer, string $price ): string {
		return self::money( (float) wc_get_price_including_tax( $offer, array( 'price' => $price ) ) );
	}

	/**
	 * Attributes the buyer chooses from, with the options that exist.
	 *
	 * @param WC_Product_Variable $product Product.
	 * @param list<WC_Product>    $offers  Its offers.
	 * @return list<array{key: string, name: string, options: list<array{value: string, name: string}>}>
	 */
	private static function attributes( WC_Product_Variable $product, array $offers ): array {
		$found = array();
		foreach ( $product->get_variation_attributes() as $name => $values ) {
			$key     = sanitize_title( $name );
			$used    = array_map( static fn( WC_Product $offer ): string => (string) ( $offer->get_attributes()[ $key ] ?? '' ), $offers );
			$options = array();
			foreach ( $values as $value ) {
				if ( in_array( (string) $value, $used, true ) ) {
					$term      = taxonomy_exists( $name ) ? get_term_by( 'slug', $value, $name ) : null;
					$options[] = array(
						'value' => (string) $value,
						'name'  => self::plain( $term instanceof \WP_Term ? $term->name : (string) $value ),
					);
				}
			}
			$found[] = array(
				'key'     => $key,
				'name'    => self::plain( wc_attribute_label( $name, $product ) ),
				'options' => $options,
			);
		}
		return $found;
	}

	/**
	 * Addresses of the photos, the main one first.
	 *
	 * @param WC_Product $product Product.
	 * @return list<string>
	 */
	private static function images( WC_Product $product ): array {
		$ids = array_slice( array_unique( array( (int) $product->get_image_id(), ...array_map( 'intval', $product->get_gallery_image_ids() ) ) ), 0, 8 );
		return array_values( array_filter( array_map( array( self::class, 'image' ), $ids ) ) );
	}

	/**
	 * Address of a photo.
	 *
	 * @param int $id Attachment.
	 */
	private static function image( int $id ): ?string {
		$address = $id > 0 ? wp_get_attachment_image_url( $id, 'woocommerce_single' ) : false;
		return is_string( $address ) ? $address : null;
	}

	/**
	 * Whether a stranger can open the page of the product.
	 *
	 * @param WC_Product $product Product, not a variation.
	 */
	private static function is_public( WC_Product $product ): bool {
		return 'publish' === $product->get_status() && '' === $product->get_post_password() && 'hidden' !== $product->get_catalog_visibility();
	}

	/**
	 * Whether the bot can sell it.
	 *
	 * Telegram allows payment cards only for physical goods. Digital ones must be sold for Stars.
	 *
	 * @param WC_Product $offer Offer.
	 */
	private static function is_sellable( WC_Product $offer ): bool {
		return 'publish' === $offer->get_status() && $offer->is_purchasable() && ! $offer->is_virtual() && ! $offer->is_downloadable();
	}
}
