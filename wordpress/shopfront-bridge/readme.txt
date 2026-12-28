=== Shopfront Bridge ===
Contributors: vovaddk
Tags: woocommerce, telegram, orders, api
Requires at least: 6.8
Tested up to: 7.2
Requires PHP: 8.1
Stable tag: 1.0.0
License: MIT
License URI: https://opensource.org/license/mit

Lets a Telegram shop bot read the catalogue and place orders, and nothing else.

== Description ==

This plugin is one half of shopfront-bot. It gives the bot its own key and a small API:

* products that are for sale, with their photos, variations and stock;
* the exact price of a basket with delivery, counted by WooCommerce itself;
* orders that cannot be created twice, even if the answer gets lost on the way.

The key cannot read customers, other orders or settings. It does not open the usual REST API of WooCommerce.

The plugin sends the address of your choice two signed webhooks with ids of changed products and of orders made by the bot. It sends nothing else and talks to nobody else.

This is an unofficial project. It is not connected with Telegram or WooCommerce.

== Installation ==

1. Install and activate WooCommerce, then this plugin. The site must use https.
2. Open WooCommerce → Telegram shop and enter the public address of the bot.
3. Copy the lines it shows into the settings of the bot. They are shown once.

Deleting the plugin removes its key, webhooks, role and table. Orders stay.

== Changelog ==

= 1.0.0 =
* First version.
