import uuid
from decimal import Decimal
from unittest.mock import patch
from types import SimpleNamespace

from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.db.models.signals import post_save
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.contrib.sessions.models import Session

from .models import Category, Order, OrderItem, Product, ProductImage
from .cart import Cart
from .templatetags.money import money


# Create your tests here.
class StoreTestBase(TestCase):
    """Shared catalogue fixture and helpers for cart/checkout tests."""

    @classmethod
    def setUpTestData(cls):
        cls.category = Category.objects.create(name="Gear", slug="gear")

    def make_product(self, title, price="10.00", stock=10, is_active=True):
        """Create a product; Product.save() fills in the slug."""
        return Product.objects.create(
            title=title,
            category=self.category,
            price=Decimal(price),
            stock_quantity=stock,
            is_active=is_active,
            description="Test item",
        )

    def fill_cart(self, client, *lines):
        """Write quantity-only cart entries, as the cart itself does."""
        session = client.session
        session["cart"] = {
            str(product.pk): {"quantity": quantity}
            for product, quantity in lines
        }
        session.save()

    def post_checkout(self, client, key=None, **overrides):
        """POST a valid checkout form; a fresh key unless one is given.

        The checkout page writes the same token into the session, so the
        helper does too: a key this session never minted is rejected.
        """
        token = str(uuid.uuid4()) if key is None else str(key)
        session = client.session
        session["checkout_token"] = token
        session.save()
        data = {
            "email": "buyer@example.com",
            "shipping_address": "1 Test St",
            "payment_method": Order.PaymentMethod.COD,
            "idempotency_key": token,
        }
        data.update(overrides)
        return client.post(reverse("store:checkout"), data)


class PurchaseRulesTests(StoreTestBase):
    """The money path: what gets charged, what gets refused, what gets written."""

    @patch("store.views.send_mail")
    def test_purchase_creates_order_from_catalogue(self, send_mail):
        product = self.make_product("Mug", price="9.99", stock=10)
        self.fill_cart(self.client, (product, 3))

        # TestCase never commits, so on_commit callbacks need executing by hand.
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post_checkout(self.client)

        order = Order.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("store:order_confirmation", kwargs={"token": order.token}),
        )
        self.assertEqual(order.total, Decimal("29.97"))
        self.assertEqual(order.email, "buyer@example.com")
        self.assertEqual(order.payment_method, Order.PaymentMethod.COD)
        self.assertIsNone(order.user)

        line = OrderItem.objects.get(order=order)
        self.assertEqual(line.product, product)
        self.assertEqual(line.product_title, "Mug")
        self.assertEqual(line.quantity, 3)
        self.assertEqual(line.unit_price, Decimal("9.99"))

        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 7)
        self.assertFalse(self.client.session.get("cart"))

        send_mail.assert_called_once()
        self.assertEqual(
            send_mail.call_args.kwargs["recipient_list"], ["buyer@example.com"])
        self.assertIsNone(send_mail.call_args.kwargs["from_email"])

    @patch("store.views.send_mail")
    def test_stale_session_price_is_ignored(self, send_mail):
        product = self.make_product("Stale Price", price="20.00")
        session = self.client.session
        # Legacy cart entry that still carries a price from before 7.6.
        session["cart"] = {str(product.pk): {"quantity": 1, "price": "0.01"}}
        session.save()

        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client)

        self.assertEqual(Order.objects.get().total, Decimal("20.00"))

    def test_inactive_product_is_refused(self):
        product = self.make_product("Retired")
        self.fill_cart(self.client, (product, 2))
        product.is_active = False
        product.save(update_fields=["is_active"])

        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))

    def test_deleted_product_is_refused(self):
        product = self.make_product("Ghost")
        self.fill_cart(self.client, (product, 2))
        pk = product.pk  # delete() clears the instance's pk
        product.delete()

        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertNotIn(str(pk), self.client.session.get("cart", {}))

    def test_insufficient_stock_is_refused(self):
        product = self.make_product("Scarce", stock=2)
        self.fill_cart(self.client, (product, 5))

        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 2)
        # The cart is kept so the customer can fix the quantity.
        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 5)

    def test_empty_cart_is_refused(self):
        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_payment_method_returns_field_error(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client, payment_method="bitcoin")

        self.assertEqual(response.status_code, 200)
        self.assertIn("payment_method", response.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)

    def test_blank_email_returns_field_error(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client, email="")

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_email_returns_field_error(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client, email="not-an-email")

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)
        self.assertIn(str(product.pk), self.client.session["cart"])

    def test_blank_shipping_address_returns_field_error(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client, shipping_address="   ")

        self.assertEqual(response.status_code, 200)
        self.assertIn("shipping_address", response.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)

    def test_non_positive_price_is_refused(self):
        product = self.make_product("Neg Item", price="-5.00")
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 10)


class CatalogueTests(StoreTestBase):

    """The catalogue renders, and every product has a link that resolves."""

    def test_non_latin_title_still_gets_a_slug(self):
        product = self.make_product("چائے کا کپ")
        self.assertEqual(product.slug, "product")
        self.assertTrue(product.get_absolute_url().endswith("/product/"))

    def test_symbol_only_title_still_gets_a_slug(self):
        product = self.make_product("!!!")
        self.assertEqual(product.slug, "product")

    def test_second_slugless_title_gets_a_numbered_slug(self):
        self.make_product("چائے کا کپ")
        second = self.make_product("اردو")
        self.assertEqual(second.slug, "product-2")

    def test_catalogue_renders_a_non_latin_title(self):
        self.make_product("چائے کا کپ")
        response = self.client.get(reverse("store:product_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "چائے کا کپ")

    def test_product_named_like_a_store_page_still_opens_the_product(self):
        product = self.make_product("Cart")
        response = self.client.get(product.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["product"], product)

    def test_inactive_product_is_hidden_from_the_catalogue(self):
        self.make_product("Hidden Door")
        self.make_product("Closed Shop", is_active=False)
        response = self.client.get(reverse("store:product_list"))
        self.assertContains(response, "Hidden Door")
        self.assertNotContains(response, "Closed Shop")

    def test_inactive_product_page_404s(self):
        product = self.make_product("Closed Shop", is_active=False)
        response = self.client.get(product.get_absolute_url())
        self.assertEqual(response.status_code, 404)

    def test_description_newlines_become_line_breaks(self):
        product = self.make_product("Mug")
        product.description = "First line\nSecond line"
        product.save(update_fields=["description"])

        response = self.client.get(product.get_absolute_url())

        self.assertContains(response, "First line<br>Second line")

    def test_description_html_is_escaped(self):
        product = self.make_product("Mug")
        product.description = "<b>bold</b>\nsecond"
        product.save(update_fields=["description"])

        response = self.client.get(product.get_absolute_url())

        self.assertContains(response, "&lt;b&gt;bold&lt;/b&gt;<br>second")
        self.assertNotContains(response, "<b>bold</b>")


class ProductImageTests(StoreTestBase):
    """primary_image() prefers the flagged image, else falls back."""

    def test_primary_image_prefers_the_flagged_image(self):
        product = self.make_product("Mug")
        ProductImage.objects.create(
            product=product, image="products/first.jpg", is_primary=False)
        flagged = ProductImage.objects.create(
            product=product, image="products/second.jpg", is_primary=True)
        self.assertEqual(product.primary_image(), flagged)

    def test_primary_image_falls_back_to_the_only_image(self):
        product = self.make_product("Mug")
        only = ProductImage.objects.create(
            product=product, image="products/only.jpg", is_primary=False)
        self.assertEqual(product.primary_image(), only)


class CartTests(StoreTestBase):
    """The cart object: quantities only, catalogue data resolved on read."""

    def setUp(self):
        # Client.session returns a new SessionStore on every access in this
        # Django; Cart.save() only marks it modified, so we must hold one.
        self.session = self.client.session

    def make_cart(self):
        return Cart(SimpleNamespace(session=self.session))

    def test_add_increments_and_caps_at_stock(self):
        product = self.make_product("Mug", stock=3)
        cart = self.make_cart()

        self.assertEqual(cart.add(product, 2), 2)
        self.assertEqual(cart.add(product, 2), 3)  # capped, not 4
        self.assertEqual(
            self.session["cart"][str(product.pk)], {"quantity": 3})

    def test_add_below_zero_removes_the_line(self):
        product = self.make_product("Mug", stock=5)
        cart = self.make_cart()
        cart.add(product, 2)

        self.assertLessEqual(cart.add(product, -5), 0)
        self.assertNotIn(str(product.pk), self.session["cart"])

    def test_set_quantity_zero_removes_the_line(self):
        product = self.make_product("Mug")
        cart = self.make_cart()
        cart.add(product, 2)

        self.assertTrue(cart.set_quantity(product.pk, 0))
        self.assertNotIn(str(product.pk), self.session["cart"])

    def test_set_quantity_unknown_key_is_a_no_op(self):
        cart = self.make_cart()

        self.assertFalse(cart.set_quantity(9999, 2))
        self.assertNotIn("cart", self.session)

    def test_snapshot_resolves_products_in_pk_order(self):
        first = self.make_product("First", price="2.50")
        second = self.make_product("Second", price="4.00")
        self.session["cart"] = {
            str(second.pk): {"quantity": 2},
            str(first.pk): {"quantity": 3},
        }

        items, invalid = self.make_cart().snapshot()

        self.assertEqual(invalid, [])
        self.assertEqual([i["product"] for i in items], [first, second])
        self.assertEqual([i["quantity"] for i in items], [3, 2])
        self.assertEqual(
            [i["total"] for i in items],
            [Decimal("7.50"), Decimal("8.00")],
        )

    def test_snapshot_flags_bad_keys_without_writing(self):
        gone = self.make_product("Gone")
        gone_pk = gone.pk
        inactive = self.make_product("Inactive")
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        good = self.make_product("Good")
        gone.delete()

        self.session["cart"] = {
            str(gone_pk): {"quantity": 1},      # deleted product
            str(inactive.pk): {"quantity": 1},  # no longer for sale
            str(good.pk): {"quantity": 0},      # not a real quantity
            "abc": {"quantity": 1},             # not a product key at all
        }
        before = {key: dict(entry)
                  for key, entry in self.session["cart"].items()}

        items, invalid = self.make_cart().snapshot()

        self.assertEqual(items, [])
        self.assertEqual(
            sorted(invalid),
            sorted([str(gone_pk), str(inactive.pk), str(good.pk), "abc"]),
        )
        # Read-only on purpose: pruning is a separate, explicit call.
        self.assertEqual(self.session["cart"], before)

    def test_prune_removes_only_the_given_keys(self):
        keep = self.make_product("Keep")
        drop = self.make_product("Drop")
        self.session["cart"] = {
            str(keep.pk): {"quantity": 1},
            str(drop.pk): {"quantity": 1},
        }

        self.make_cart().prune([str(drop.pk)])

        self.assertEqual(
            self.session["cart"], {str(keep.pk): {"quantity": 1}})

    def test_item_count_counts_units_not_rows(self):
        mugs = self.make_product("Mug")
        pens = self.make_product("Pen")
        self.session["cart"] = {
            str(mugs.pk): {"quantity": 3},
            str(pens.pk): {"quantity": 2},
        }

        self.assertEqual(self.make_cart().get_item_count(), 5)

    def test_reading_the_cart_does_not_write_to_the_session(self):
        self.make_cart()
        self.assertNotIn("cart", self.session)

    def test_item_count_ignores_lines_that_are_not_for_sale(self):
        live = self.make_product("Live")
        hidden = self.make_product("Hidden", is_active=False)
        gone = self.make_product("Gone")
        gone_pk = gone.pk
        gone.delete()
        self.session["cart"] = {
            str(live.pk): {"quantity": 2},
            str(hidden.pk): {"quantity": 3},
            str(gone_pk): {"quantity": 4},
        }

        self.assertEqual(self.make_cart().get_item_count(), 2)

    def test_total_price_ignores_invalid_lines(self):
        good = self.make_product("Good", price="3.00")
        gone = self.make_product("Gone")
        gone_pk = gone.pk
        gone.delete()
        self.session["cart"] = {
            str(good.pk): {"quantity": 2},
            str(gone_pk): {"quantity": 9},
        }

        self.assertEqual(
            self.make_cart().get_total_price(), Decimal("6.00"))

    def test_clear_empties_the_cart(self):
        product = self.make_product("Mug")
        self.session["cart"] = {str(product.pk): {"quantity": 2}}

        self.make_cart().clear()

        self.assertNotIn("cart", self.session)


class CartViewTests(StoreTestBase):
    """Add / save / remove through the view — the paths a customer hits."""

    def messages_for(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def test_add_puts_product_in_the_cart(self):
        product = self.make_product("Mug", stock=5)

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk, "quantity": 2})

        self.assertRedirects(
            response, product.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(
            self.client.session["cart"][str(product.pk)], {"quantity": 2})

    def test_add_is_capped_at_stock(self):
        product = self.make_product("Mug", stock=3)
        url = reverse("store:cart_detail")

        self.client.post(url, {"action": "add", "product_id": product.pk,
                               "quantity": 2})
        response = self.client.post(url, {"action": "add", "product_id": product.pk,
                                          "quantity": 2})

        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 3)
        self.assertTrue(
            any("Only 3 × Mug" in m for m in self.messages_for(response)))

    def test_add_rejects_out_of_stock_product(self):
        product = self.make_product("Empty", stock=0)

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk, "quantity": 1})

        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))
        self.assertTrue(
            any("out of stock" in m for m in self.messages_for(response)))

    def test_add_rejects_inactive_product(self):
        product = self.make_product("Retired", is_active=False)

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk, "quantity": 1})

        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))
        self.assertRedirects(
            response, reverse("store:product_list"),
            fetch_redirect_response=False)

    def test_add_rejects_non_numeric_quantity_without_a_500(self):
        product = self.make_product("Mug")

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk, "quantity": "abc"})

        self.assertEqual(response.status_code, 302)
        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))
        self.assertTrue(
            any("whole number" in m for m in self.messages_for(response)))

    def test_add_rejects_quantity_below_one(self):
        product = self.make_product("Mug")

        for quantity in ("0", "-3"):
            with self.subTest(quantity=quantity):
                self.client.post(reverse("store:cart_detail"), {
                    "action": "add", "product_id": product.pk,
                    "quantity": quantity})
                self.assertNotIn(
                    str(product.pk), self.client.session.get("cart", {}))

    def test_add_without_a_quantity_is_refused(self):
        product = self.make_product("Mug")

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk})

        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))
        self.assertTrue(
            any("at least 1" in m for m in self.messages_for(response)))

    def test_add_rejects_malformed_product_id(self):
        response = self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": "abc", "quantity": 1})

        self.assertRedirects(
            response, reverse("store:product_list"),
            fetch_redirect_response=False)

    def test_save_updates_quantities(self):
        product = self.make_product("Mug", stock=5)
        self.fill_cart(self.client, (product, 1))

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{product.pk}": "3"})

        self.assertRedirects(
            response, reverse("store:cart_detail"),
            fetch_redirect_response=False)
        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 3)

    def test_save_caps_quantity_at_stock(self):
        product = self.make_product("Mug", stock=2)
        self.fill_cart(self.client, (product, 1))

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{product.pk}": "9"})

        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 2)
        self.assertTrue(
            any("Only 2 × Mug available" in m
                for m in self.messages_for(response)))

    def test_save_zero_removes_the_line(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 2))

        self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{product.pk}": "0"})

        self.assertNotIn(str(product.pk), self.client.session.get("cart", {}))

    def test_save_ignores_a_malformed_quantity(self):
        product = self.make_product("Mug", stock=5)
        self.fill_cart(self.client, (product, 2))

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{product.pk}": "abc"})

        self.assertRedirects(
            response, reverse("store:cart_detail"),
            fetch_redirect_response=False)
        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 2)
        self.assertTrue(
            any("Mug: Enter a whole number." in m
                for m in self.messages_for(response)))

    def test_save_ignores_a_blank_quantity(self):
        product = self.make_product("Mug", stock=5)
        self.fill_cart(self.client, (product, 2))

        self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{product.pk}": ""})

        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 2)

    def test_save_skips_a_deleted_product(self):
        keep = self.make_product("Keep", stock=5)
        gone = self.make_product("Gone")
        self.fill_cart(self.client, (keep, 1), (gone, 1))
        gone_pk = gone.pk
        gone.delete()

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "save", f"qty_{keep.pk}": "2", f"qty_{gone_pk}": "2"})

        self.assertRedirects(
            response, reverse("store:cart_detail"),
            fetch_redirect_response=False)
        self.assertEqual(
            self.client.session["cart"], {str(keep.pk): {"quantity": 2}})

    def test_remove_of_a_deleted_product_does_not_404(self):
        product = self.make_product("Gone")
        pk = product.pk
        self.fill_cart(self.client, (product, 1))
        product.delete()

        response = self.client.post(
            reverse("store:cart_detail"), {"remove": str(pk)})

        self.assertRedirects(
            response, reverse("store:cart_detail"),
            fetch_redirect_response=False)
        self.assertNotIn(str(pk), self.client.session.get("cart", {}))

    def test_cart_page_prunes_unavailable_items(self):
        gone = self.make_product("Gone")
        keep = self.make_product("Keep")
        gone_pk = gone.pk
        self.fill_cart(self.client, (gone, 2), (keep, 1))
        gone.delete()

        response = self.client.get(reverse("store:cart_detail"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["product"] for item in response.context["cart_items"]],
            [keep])
        self.assertNotIn(str(gone_pk), self.client.session.get("cart", {}))
        self.assertTrue(
            any("no longer available" in m
                for m in self.messages_for(response)))

    def test_purchase_carries_edited_quantities_to_checkout(self):
        product = self.make_product("Mug", stock=9)
        self.fill_cart(self.client, (product, 1))

        response = self.client.post(reverse("store:cart_detail"), {
            "action": "purchase", f"qty_{product.pk}": "5"})

        self.assertRedirects(
            response, reverse("store:checkout"), fetch_redirect_response=False)
        self.assertEqual(
            self.client.session["cart"][str(product.pk)]["quantity"], 5)


class CheckoutIdempotencyTests(StoreTestBase):
    """One key, one order — refresh, double click and retry are all safe."""

    def open_checkout(self, product, quantity=1):
        """Fill the cart, load the checkout page, return the key it minted."""
        self.fill_cart(self.client, (product, quantity))
        response = self.client.get(reverse("store:checkout"))
        self.assertEqual(response.status_code, 200)
        return self.client.session["checkout_token"]

    def order_url(self, order):
        return reverse(
            "store:order_confirmation", kwargs={"token": order.token})

    def test_checkout_page_carries_the_key(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.client.get(reverse("store:checkout"))

        key = self.client.session["checkout_token"]
        self.assertEqual(response.context["checkout_token"], key)
        self.assertContains(
            response, f'name="idempotency_key" value="{key}"')

    def test_each_checkout_page_mints_a_new_key(self):
        product = self.make_product("Mug")

        first = self.open_checkout(product, 1)
        second = self.open_checkout(product, 1)

        # Minting only "when absent" would reuse the key and make the next
        # purchase collide with the previous order.
        self.assertNotEqual(first, second)

    @patch("store.views.send_mail")
    def test_duplicate_submit_creates_one_order(self, send_mail):
        product = self.make_product("Mug", stock=10)
        key = self.open_checkout(product, 2)

        with self.captureOnCommitCallbacks(execute=True):
            first = self.post_checkout(self.client, key=key)
        second = self.post_checkout(self.client, key=key)

        order = Order.objects.get()
        self.assertEqual(second.status_code, 302)
        self.assertEqual(second["Location"], first["Location"])
        self.assertEqual(second["Location"], self.order_url(order))
        self.assertEqual(order.idempotency_key, uuid.UUID(key))
        self.assertEqual(Order.objects.count(), 1)

        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 8)  # decremented once
        self.assertEqual(OrderItem.objects.get().quantity, 2)
        send_mail.assert_called_once()  # one email, not two

    @patch("store.views.send_mail")
    def test_used_key_does_not_touch_a_refilled_cart(self, send_mail):
        first_product = self.make_product("First")
        key = self.open_checkout(first_product, 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client, key=key)
        original = Order.objects.get()

        second_product = self.make_product("Second")
        self.fill_cart(self.client, (second_product, 2))
        response = self.post_checkout(self.client, key=key)

        self.assertEqual(response["Location"], self.order_url(original))
        self.assertEqual(Order.objects.count(), 1)
        # The repeat path writes nothing, so the new cart survives.
        self.assertEqual(
            self.client.session["cart"],
            {str(second_product.pk): {"quantity": 2}},
        )

    def test_missing_key_is_rejected(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        response = self.client.post(reverse("store:checkout"), {
            "email": "buyer@example.com",
            "shipping_address": "1 Test St",
            "payment_method": "cod",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:checkout"))
        self.assertEqual(Order.objects.count(), 0)

    def test_malformed_key_is_rejected(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))

        for bad_key in ("not-a-uuid", ""):
            with self.subTest(key=bad_key):
                response = self.post_checkout(self.client, key=bad_key)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response["Location"], reverse("store:checkout"))
                self.assertEqual(Order.objects.count(), 0)

    @patch("store.views.send_mail")
    def test_rolled_back_attempt_does_not_burn_the_key(self, send_mail):
        product = self.make_product("Race", stock=5)
        key = self.open_checkout(product, 1)
        sabotage = {"armed": True}

        def zero_stock(sender, instance, created, **kwargs):
            # Make the conditional stock update match zero rows mid-transaction.
            if created and sabotage["armed"] and instance.product_id == product.pk:
                Product.objects.filter(pk=product.pk).update(stock_quantity=0)

        post_save.connect(zero_stock, sender=OrderItem,
                          dispatch_uid="tests_race")
        try:
            response = self.post_checkout(self.client, key=key)
        finally:
            sabotage["armed"] = False
            post_save.disconnect(sender=OrderItem, dispatch_uid="tests_race")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertFalse(
            Order.objects.filter(idempotency_key=uuid.UUID(key)).exists())
        product.refresh_from_db()
        # rollback undid the zeroing
        self.assertEqual(product.stock_quantity, 5)

        # The key must still be usable: the failed attempt wrote nothing.
        with self.captureOnCommitCallbacks(execute=True):
            retry = self.post_checkout(self.client, key=key)
        self.assertEqual(retry.status_code, 302)
        self.assertEqual(Order.objects.count(), 1)

    @patch("store.views.send_mail")
    def test_second_purchase_gets_a_fresh_key(self, send_mail):
        first_product = self.make_product("First")
        first_key = self.open_checkout(first_product, 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client, key=first_key)

        second_product = self.make_product("Second")
        second_key = self.open_checkout(second_product, 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client, key=second_key)

        self.assertNotEqual(first_key, second_key)
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(
            Order.objects.filter(idempotency_key__in=[
                uuid.UUID(first_key), uuid.UUID(second_key)]).count(),
            2,
        )

    def test_orders_without_a_key_do_not_collide(self):
        first = Order.objects.create(
            email="a@example.com", shipping_address="x", total=Decimal("1.00"))
        second = Order.objects.create(
            email="b@example.com", shipping_address="x", total=Decimal("2.00"))

        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(Order.objects.filter(idempotency_key=None).count(), 2)

    def test_duplicate_token_is_rejected_by_the_database(self):
        first = Order.objects.create(
            email="a@example.com", shipping_address="x", total=Decimal("1.00"))
        second = Order.objects.create(
            email="b@example.com", shipping_address="x", total=Decimal("2.00"))

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Order.objects.filter(pk=second.pk).update(token=first.token)

    def test_key_not_from_this_session_is_rejected(self):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))
        # mints this session's token
        self.client.get(reverse("store:checkout"))

        response = self.client.post(reverse("store:checkout"), {
            "email": "buyer@example.com",
            "shipping_address": "1 Test St",
            "payment_method": "cod",
            "idempotency_key": str(uuid.uuid4()),
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:checkout"))
        self.assertEqual(Order.objects.count(), 0)

    @patch("store.views.send_mail")
    def test_someone_elses_used_key_does_not_leak_the_receipt(self, send_mail):
        product = self.make_product("Mug")
        my_key = self.open_checkout(product, 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client, key=my_key)
        order = Order.objects.get()

        stranger = Client()
        session = stranger.session
        session["cart"] = {str(product.pk): {"quantity": 1}}
        session.save()
        response = stranger.post(reverse("store:checkout"), {
            "email": "stranger@example.com",
            "shipping_address": "9 Other St",
            "payment_method": "cod",
            "idempotency_key": my_key,
        })

        self.assertEqual(response["Location"], reverse("store:checkout"))
        self.assertNotEqual(response["Location"], self.order_url(order))
        self.assertEqual(Order.objects.count(), 1)

    def test_stale_tab_is_rejected_and_keeps_the_cart(self):
        product = self.make_product("Mug")
        first_key = self.open_checkout(product, 1)
        # a second tab overwrites the session token
        self.open_checkout(product, 1)

        response = self.client.post(reverse("store:checkout"), {
            "email": "buyer@example.com",
            "shipping_address": "1 Test St",
            "payment_method": "cod",
            "idempotency_key": first_key,
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:checkout"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(
            self.client.session["cart"],
            {str(product.pk): {"quantity": 1}},
        )


class CheckoutAtomicityTests(StoreTestBase):
    """All or nothing: order, lines and stock move together."""

    @patch("store.views.logger")
    @patch("store.views.send_mail", side_effect=Exception("SMTP down"))
    def test_mail_failure_does_not_undo_the_order(self, send_mail, logger):
        product = self.make_product("Mug", stock=5)
        self.fill_cart(self.client, (product, 2))

        with self.captureOnCommitCallbacks(execute=True):
            response = self.post_checkout(self.client)

        order = Order.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("store:order_confirmation",
                    kwargs={"token": order.token}),
        )
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 3)
        self.assertFalse(self.client.session.get("cart"))
        logger.exception.assert_called_once()
        self.assertIn(
            "Order confirmation email failed",
            logger.exception.call_args.args[0],
        )

    @patch("store.views.send_mail")
    def test_stock_race_rolls_back_every_write(self, send_mail):
        first = self.make_product("First", stock=5)
        second = self.make_product("Second", stock=5)
        self.fill_cart(self.client, (first, 1), (second, 1))
        sabotage = {"armed": True}

        def zero_stock(sender, instance, created, **kwargs):
            # Second line: make its conditional update match zero rows.
            if created and sabotage["armed"] and instance.product_id == second.pk:
                Product.objects.filter(pk=second.pk).update(stock_quantity=0)

        post_save.connect(
            zero_stock, sender=OrderItem, dispatch_uid="tests_atomic_race")
        try:
            response = self.post_checkout(self.client)
        finally:
            sabotage["armed"] = False
            post_save.disconnect(
                sender=OrderItem, dispatch_uid="tests_atomic_race")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("store:cart_detail"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)
        first.refresh_from_db()
        second.refresh_from_db()
        # The first line's decrement was undone by the second line's failure.
        self.assertEqual((first.stock_quantity, second.stock_quantity), (5, 5))
        self.assertEqual(
            self.client.session["cart"],
            {str(first.pk): {"quantity": 1}, str(second.pk): {"quantity": 1}},
        )
        send_mail.assert_not_called()

    @patch("store.views.send_mail")
    def test_unexpected_error_rolls_back_and_surfaces(self, send_mail):
        first = self.make_product("First", stock=5)
        second = self.make_product("Second", stock=5)
        self.fill_cart(self.client, (first, 1), (second, 1))
        sabotage = {"armed": True}

        def explode(sender, instance, created, **kwargs):
            if created and sabotage["armed"] and instance.product_id == second.pk:
                raise RuntimeError("boom")

        self.client.raise_request_exception = False
        post_save.connect(
            explode, sender=OrderItem, dispatch_uid="tests_atomic_boom")
        try:
            with self.assertLogs("django.request", level="ERROR"):
                response = self.post_checkout(self.client)
        finally:
            sabotage["armed"] = False
            post_save.disconnect(
                sender=OrderItem, dispatch_uid="tests_atomic_boom")

        # A programming error must not be swallowed as a redirect.
        self.assertEqual(response.status_code, 500)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)
        first.refresh_from_db()
        self.assertEqual(first.stock_quantity, 5)
        send_mail.assert_not_called()

    @patch("store.views.send_mail")
    def test_stock_update_bumps_updated_at(self, send_mail):
        product = self.make_product("Mug", stock=5)
        before = product.updated_at
        self.fill_cart(self.client, (product, 1))

        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client)

        product.refresh_from_db()
        self.assertGreater(product.updated_at, before)

    @patch("store.views.send_mail")
    def test_confirmation_email_waits_for_the_commit(self, send_mail):
        product = self.make_product("Mug", stock=5)
        self.fill_cart(self.client, (product, 1))

        response = self.post_checkout(self.client)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.count(), 1)
        send_mail.assert_not_called()


class OrderHistoryTests(StoreTestBase):
    """Who may see an order, and what survives a product deletion."""

    def place_order(self, user=None):
        product = self.make_product("History Item", stock=5)
        if user is not None:
            self.client.force_login(user)
        self.fill_cart(self.client, (product, 1))
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client)
        return Order.objects.latest("pk"), product

    @patch("store.views.send_mail")
    def test_order_is_linked_to_the_logged_in_user(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")

        order, _ = self.place_order(alice)

        self.assertEqual(order.user, alice)

    @patch("store.views.send_mail")
    def test_other_user_cannot_open_the_order(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        bob = User.objects.create_user("bob", password="pw12345!")
        order, _ = self.place_order(alice)

        self.client.force_login(bob)
        response = self.client.get(
            reverse("accounts:order_detail", kwargs={"pk": order.pk}))

        self.assertEqual(response.status_code, 404)

    @patch("store.views.send_mail")
    def test_owner_can_open_the_order(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        order, _ = self.place_order(alice)

        response = self.client.get(
            reverse("accounts:order_detail", kwargs={"pk": order.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["order"].pk, order.pk)

    @patch("store.views.send_mail")
    def test_order_list_shows_only_own_orders(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        bob = User.objects.create_user("bob", password="pw12345!")
        alice_order, _ = self.place_order(alice)
        bob_order, _ = self.place_order(bob)

        self.client.force_login(alice)
        response = self.client.get(reverse("accounts:order_list"))

        self.assertEqual(list(response.context["orders"]), [alice_order])
        self.assertNotIn(bob_order, list(response.context["orders"]))

    @patch("store.views.send_mail")
    def test_confirmation_needs_no_login(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        order, _ = self.place_order(alice)

        self.client.logout()
        response = self.client.get(reverse(
            "store:order_confirmation", kwargs={"token": order.token}))

        self.assertEqual(response.status_code, 200)

    @patch("store.views.send_mail")
    def test_confirmation_by_integer_pk_404s(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        order, _ = self.place_order(alice)

        response = self.client.get(f"/order/{order.pk}/confirmation/")

        self.assertEqual(response.status_code, 404)

    @patch("store.views.send_mail")
    def test_order_history_survives_product_deletion(self, send_mail):
        alice = User.objects.create_user("alice", password="pw12345!")
        order, product = self.place_order(alice)

        product.delete()
        response = self.client.get(
            reverse("accounts:order_detail", kwargs={"pk": order.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "History Item")
        line = OrderItem.objects.get(order=order)
        self.assertIsNone(line.product)
        self.assertEqual(line.product_title, "History Item")


class ValidatorTests(StoreTestBase):
    """Model-layer validators: full_clean() refuses what the views refuse."""

    def test_price_must_be_at_least_one_cent(self):
        product = Product(
            title="Neg", category=self.category,
            price=Decimal("-5.00"), stock_quantity=1, description="x")

        with self.assertRaises(ValidationError) as ctx:
            product.full_clean()

        self.assertIn("price", ctx.exception.error_dict)

    def test_order_item_quantity_must_be_at_least_one(self):
        product = self.make_product("Mug")
        order = Order.objects.create(
            email="buyer@example.com", shipping_address="1 Test St",
            total=Decimal("10.00"))
        item = OrderItem(
            order=order, product=product, product_title="Mug",
            quantity=0, unit_price=Decimal("10.00"))

        with self.assertRaises(ValidationError) as ctx:
            item.full_clean()

        self.assertIn("quantity", ctx.exception.error_dict)


class MoneyFilterTests(TestCase):
    """The money filter renders dollars with a thousands separator."""

    def test_money_filter_keeps_the_thousands_separator(self):
        self.assertEqual(money("1234.5"), "$1,234.50")

    def test_money_filter_leaves_unparsable_values_alone(self):
        self.assertEqual(money("abc"), "abc")


class ConfirmationEmailTests(StoreTestBase):
    """The confirmation email is a readable receipt, not indented code."""

    @patch("store.views.send_mail")
    def test_confirmation_email_is_a_readable_receipt(self, send_mail):
        product = self.make_product("Mug", price="1234.50", stock=10)
        self.fill_cart(self.client, (product, 1))

        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client)

        order = Order.objects.get()
        body = send_mail.call_args.kwargs["message"]
        self.assertTrue(body.startswith("Thank you for your order!"))
        self.assertTrue(all(line == line.lstrip()
                        for line in body.splitlines()))
        self.assertIn("Order Total: $1,234.50", body)
        self.assertIn("- Mug x 1 @ $1,234.50", body)
        self.assertIn(reverse("store:order_confirmation",
                      kwargs={"token": order.token}), body)


class OrderStatusTests(StoreTestBase):
    """Status codes are words, not single letters that differ by case."""

    def test_status_values_are_lowercase_words(self):
        self.assertEqual(
            [value for value, _ in Order.Status.choices],
            ["pending", "paid", "shipped", "cancelled"])

    @patch("store.views.send_mail")
    def test_new_order_defaults_to_pending(self, send_mail):
        product = self.make_product("Mug")
        self.fill_cart(self.client, (product, 1))
        with self.captureOnCommitCallbacks(execute=True):
            self.post_checkout(self.client)
        self.assertEqual(Order.objects.get().state, "pending")


class SessionHygieneTests(StoreTestBase):
    """browsing must not create a session for a visitor with no cart."""

    def test_browsing_creates_no_session(self):
        product = self.make_product("Mug")
        paths = (
            reverse("store:product_list"),
            product.get_absolute_url(),
            reverse("store:category_products",
                    kwargs={"slug": self.category.slug}),
        )

        for path in paths:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("sessionid", response.cookies)

        self.assertEqual(Session.objects.count(), 0)

    def test_adding_to_the_cart_creates_the_session(self):
        product = self.make_product("Mug")

        self.client.post(reverse("store:cart_detail"), {
            "action": "add", "product_id": product.pk, "quantity": 1})

        self.assertEqual(Session.objects.count(), 1)

    def test_badge_ignores_lines_that_became_unavailable(self):
        live = self.make_product("Live", stock=5)
        hidden = self.make_product("Hidden", stock=5)
        self.fill_cart(self.client, (live, 2), (hidden, 3))
        hidden.is_active = False
        hidden.save(update_fields=["is_active"])

        response = self.client.get(reverse("store:product_list"))

        self.assertContains(
            response, '<span class="cart-count">2</span>', html=True)
