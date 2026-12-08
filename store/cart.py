from decimal import Decimal
from .models import Product


class Cart:
    """Session-backed shopping cart.

    The session stores quantities only:
        {"<product_pk>": {"quantity": N}, ...}

    Titles and prices come from the database on every read, so the cart can
    never show or charge a stale price, and a deleted/inactive product is
    detected instead of silently ordered.
    """

    SESSION_KEY = "cart"

    def __init__(self, request):
        self.session = request.session
        cart = self.session.get(self.SESSION_KEY)
        if not cart:
            cart = self.session[self.SESSION_KEY] = {}
        self.cart = cart

    def add(self, product, quantity=1):
        """Add/increment, capped at stock. Returns the resulting quantity."""
        key = str(product.pk)
        current = self.cart.get(key, {}).get("quantity", 0)
        new_qty = min(current + quantity, product.stock_quantity)
        if new_qty <= 0:
            self.cart.pop(key, None)
        else:
            self.cart[key] = {"quantity": new_qty}
        self.save()
        return new_qty

    def set_quantity(self, product_id, quantity):
        """Set one line's quantity; 0 or less removes the line."""
        key = str(product_id)
        if key not in self.cart:
            return False
        if quantity <= 0:
            self.cart.pop(key, None)
        else:
            self.cart[key] = {"quantity": quantity}
        self.save()
        return True

    def remove(self, product_id):
        self.cart.pop(str(product_id), None)
        self.save()

    def snapshot(self):
        """Resolve session keys against active products.

        Returns (items, invalid_keys). Items are dicts of
        {product, quantity, price, total}. Invalid keys are products that are
        missing, inactive, or carry a non-positive quantity. Read-only.
        """
        keys = {str(k): v for k, v in self.cart.items()}
        product_ids = [int(k) for k in keys if k.isdigit()]
        products = {
            str(p.pk): p
            for p in Product.objects.filter(
                pk__in=product_ids, is_active=True).select_related("category")
        }

        items, invalid = [], []
        for key, entry in keys.items():
            product = products.get(key)
            if product is None:
                invalid.append(key)
                continue
            try:
                quantity = int(entry.get("quantity", 0))
            except (TypeError, ValueError):
                invalid.append(key)
                continue
            if quantity <= 0:
                invalid.append(key)
                continue
            items.append({
                "product": product,
                "quantity": quantity,
                "price": product.price,
                "total": product.price * quantity,
            })

        items.sort(key=lambda item: item["product"].pk)
        return items, invalid

    def prune(self, keys):
        """Drop known-bad keys from the session."""
        for key in keys:
            self.cart.pop(key, None)
        if keys:
            self.save()

    def get_total_price(self):
        items, _ = self.snapshot()
        return sum((item["total"] for item in items), Decimal("0.00"))

    def get_item_count(self):
        """Total units (three mugs = 3), not distinct rows."""
        return sum(int(entry.get("quantity", 0)) for entry in self.cart.values())

    def save(self):
        self.session.modified = True

    def clear(self):
        self.session.pop(self.SESSION_KEY, None)
        self.session.modified = True
