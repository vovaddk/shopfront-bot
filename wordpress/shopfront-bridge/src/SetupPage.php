<?php
/**
 * WooCommerce → Telegram shop.
 *
 * @package ShopfrontBridge
 */

declare(strict_types=1);

namespace ShopfrontBridge;

/** The page where the owner gives the bot its key. */
final class SetupPage {

	private const SLUG       = 'shopfront-bridge';
	private const PERMISSION = 'manage_woocommerce';

	/** Adds the page. */
	public static function register(): void {
		add_action(
			'admin_menu',
			static function (): void {
				$title = __( 'Telegram shop', 'shopfront-bridge' );
				add_submenu_page( 'woocommerce', $title, $title, self::PERMISSION, self::SLUG, array( self::class, 'show' ) );
			}
		);
	}

	/** Handles the form and draws the page. The new secrets are only in this one answer. */
	public static function show(): void {
		if ( ! current_user_can( self::PERMISSION ) ) {
			wp_die( esc_html__( 'You are not allowed to do this.', 'shopfront-bridge' ) );
		}
		$access = null;
		$error  = '';
		$done   = isset( $_POST['shopfront_action'] ) ? sanitize_key( $_POST['shopfront_action'] ) : '';
		if ( '' !== $done ) {
			check_admin_referer( self::SLUG );
			$address = isset( $_POST['address'] ) ? untrailingslashit( esc_url_raw( sanitize_text_field( wp_unslash( $_POST['address'] ) ), array( 'https' ) ) ) : '';
			if ( 'connect' === $done && ! wp_http_validate_url( $address ) ) {
				$error = __( 'Please enter a public address that starts with https://.', 'shopfront-bridge' );
			} elseif ( 'connect' === $done ) {
				$access = Setup::connect( $address );
			} elseif ( 'switch_on' === $done ) {
				Webhooks::switch_on();
			} elseif ( 'disconnect' === $done ) {
				Setup::disconnect();
			}
		}
		$connected = '' !== Webhooks::address();

		echo '<div class="wrap"><h1>' . esc_html__( 'Telegram shop', 'shopfront-bridge' ) . '</h1>';
		if ( '' !== $error ) {
			echo '<div class="notice notice-error" role="alert"><p>' . esc_html( $error ) . '</p></div>';
		}
		if ( null !== $access ) {
			self::show_access( $access );
		} elseif ( $connected && Webhooks::working() ) {
			echo '<div class="notice notice-success inline"><p>' . esc_html__( 'The bot is connected, and webhooks are on.', 'shopfront-bridge' ) . '</p></div>';
		} elseif ( $connected ) {
			echo '<div class="notice notice-warning inline"><p>' . esc_html__( 'WooCommerce switched the webhooks off, because the bot did not answer several times. The bot still checks the shop regularly, but learns about changes later.', 'shopfront-bridge' ) . '</p>';
			self::button( 'switch_on', __( 'Switch on', 'shopfront-bridge' ), 'secondary' );
			echo '</div>';
		}

		echo '<p style="max-width:46em">' . esc_html__( 'The bot gets its own key. With it the bot can read products that are for sale, count a basket, and create, pay for or cancel its own orders. It cannot see customers, other orders or settings.', 'shopfront-bridge' ) . '</p>';
		echo '<form method="post"><table class="form-table" role="presentation"><tr><th scope="row"><label for="shopfront-address">' . esc_html__( 'Address of the bot', 'shopfront-bridge' ) . '</label></th><td>';
		printf(
			'<input type="url" class="regular-text" id="shopfront-address" name="address" required placeholder="https://bot.example.com" value="%s">',
			esc_attr( (string) preg_replace( '#/hooks/shop$#', '', Webhooks::address() ) )
		);
		echo '</td></tr></table>';
		wp_nonce_field( self::SLUG );
		echo '<input type="hidden" name="shopfront_action" value="connect">';
		submit_button( $connected ? __( 'Create a new key', 'shopfront-bridge' ) : __( 'Connect', 'shopfront-bridge' ) );
		if ( $connected ) {
			echo '<p class="description">' . esc_html__( 'The old key stops working at once.', 'shopfront-bridge' ) . '</p>';
		}
		echo '</form>';
		if ( $connected ) {
			self::button( 'disconnect', __( 'Take the access away', 'shopfront-bridge' ), 'delete' );
		}
		echo '</div>';
	}

	/**
	 * Lines for the settings of the bot.
	 *
	 * @param array{key: string, secret: string, webhook_secret: string} $access New access.
	 */
	private static function show_access( array $access ): void {
		$text = implode(
			"\n",
			array(
				'SHOPFRONT_SHOP_URL=' . untrailingslashit( home_url() ),
				'SHOPFRONT_SHOP_KEY=' . $access['key'],
				'SHOPFRONT_SHOP_SECRET=' . $access['secret'],
				'SHOPFRONT_WEBHOOK_SECRET=' . $access['webhook_secret'],
			)
		);
		echo '<div class="notice notice-success inline"><p><label for="shopfront-access"><strong>' . esc_html__( 'Copy these lines to the settings of the bot now. They will not be shown again.', 'shopfront-bridge' ) . '</strong></label></p>';
		echo '<p><textarea id="shopfront-access" class="large-text code" rows="4" readonly>' . esc_textarea( $text ) . '</textarea></p></div>';
	}

	/**
	 * A form with one button.
	 *
	 * @param string $action What it does.
	 * @param string $label  What it says.
	 * @param string $kind   How it looks.
	 */
	private static function button( string $action, string $label, string $kind ): void {
		echo '<form method="post">';
		wp_nonce_field( self::SLUG );
		printf( '<input type="hidden" name="shopfront_action" value="%s">', esc_attr( $action ) );
		submit_button( $label, $kind, 'submit', false );
		echo '</form>';
	}
}
