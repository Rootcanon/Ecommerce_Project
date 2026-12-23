import logging
import uuid

from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import ListView, DetailView
from django.views import View
from django.views.decorators.http import require_http_methods
from django.core.mail import send_mail
from django.contrib import messages
from decimal import Decimal
from django.db import transaction, IntegrityError
from django.db.models import F
from django.utils import timezone

from .cart import Cart
from .forms import CheckoutForm, AddToCartForm, CartQuantityForm
from .models import Category, Product, Order, OrderItem

logger = logging.getLogger()


# Create your views here.
class InsufficientStock(Exception):
    """The conditional stock update matched zero rows."""


class ProductListView(ListView):
    # Show all active products — the homepage of the store.
    model = Product
    template_name = "store/product_list.html"
    context_object_name = "products"
    paginate_by = 12

    def get_queryset(self):
        # Only show active products
        return Product.objects.filter(is_active=True).select_related("category")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["categories"] = Category.objects.all()
        return context


class CategoryProductListView(ProductListView):
    # ProductListView but with added category filter
    def get_queryset(self):
        # Find the category by slug from the URL, 404 if not found
        self.category = get_object_or_404(Category, slug=self.kwargs["slug"])
        return super().get_queryset().filter(category=self.category)

    def get_context_data(self, **kwargs):
        # Pass the category to the template
        context = super().get_context_data(**kwargs)
        context["category"] = self.category
        return context


class ProductDetailView(DetailView):
    # Show a single product with its images and description.
    model = Product
    template_name = "store/product_detail.html"
    context_object_name = "product"

    def get_queryset(self):
        # Only active products visible via URL
        return Product.objects.filter(is_active=True).select_related("category").prefetch_related("images")


class CartView(View):
    def get(self, request):
        cart = Cart(request)
        items, invalid = cart.snapshot()
        if invalid:
            cart.prune(invalid)
            messages.warning(
                request, "Some items are no longer available and were removed.")

        return render(request, "store/cart_detail.html", {
            "cart_items": items,
            "total_price": sum((item["total"] for item in items), Decimal("0.00")),
            "item_count": cart.get_item_count(),
        })

    def post(self, request):
        cart = Cart(request)

        if "remove" in request.POST:
            cart.remove(request.POST["remove"])
            messages.success(request, "Item removed.")
            return redirect("store:cart_detail")

        action = request.POST.get("action")

        if not action:
            return redirect("store:cart_detail")

        if action == "add":
            product_id = request.POST.get("product_id", "")
            if not product_id.isdigit():
                messages.error(request, "That product is not available.")
                return redirect("store:product_list")

            product = Product.objects.filter(
                pk=product_id, is_active=True).first()
            if product is None:
                messages.error(request, "That product is not available.")
                return redirect("store:product_list")

            if product.stock_quantity <= 0:
                messages.error(request, f"{product.title} is out of stock.")
                return redirect("store:product_detail", slug=product.slug)

            form = AddToCartForm(request.POST)
            if not form.is_valid():
                for error in form.errors["quantity"]:
                    messages.error(request, error)
                return redirect("store:product_detail", slug=product.slug)

            quantity = form.cleaned_data["quantity"]
            old_qty = cart.cart.get(str(product.pk), {}).get("quantity", 0)
            new_qty = cart.add(product, quantity)

            if new_qty < old_qty + quantity:
                messages.warning(
                    request,
                    f"Only {new_qty} × {product.title} in your cart — "
                    f"{product.stock_quantity} in stock.")
            else:
                messages.success(request, f"{product.title} added to cart.")

            return redirect("store:product_detail", slug=product.slug)

        if action in ("save", "purchase"):
            posted_keys = [
                key for key in request.POST if key.startswith("qty_")]
            product_ids = [
                key[len("qty_"):] for key in posted_keys
                if key[len("qty_"):].isdigit()
            ]
            products = list(Product.objects.filter(
                pk__in=product_ids, is_active=True, stock_quantity__gt=0))
            form = CartQuantityForm(request.POST, products)
            form.is_valid()

            dropped = False
            for key in posted_keys:
                if key in form.fields:
                    continue
                product_id = key[len("qty_"):]
                if not product_id.isdigit():
                    continue
                # Deleted, inactive or out of stock: drop the line.
                cart.remove(product_id)
                dropped = True

            for field, errors in form.errors.items():
                for error in errors:
                    messages.warning(
                        request, f"{form.fields[field].label}: {error}")

            updated = False
            for product in products:
                quantity = form.cleaned_data.get(f"qty_{product.pk}")
                if quantity is None:
                    continue
                if quantity == 0:
                    cart.remove(product.pk)
                    updated = True
                    continue
                if quantity > product.stock_quantity:
                    messages.warning(
                        request,
                        f"Only {product.stock_quantity} × {product.title} available.")
                    quantity = product.stock_quantity
                cart.set_quantity(product.pk, quantity)
                updated = True

            if dropped:
                messages.warning(request, "Unavailable items were removed.")

            if action == "purchase":
                return redirect("store:checkout")

            if updated:
                messages.success(request, "Cart updated.")
            return redirect("store:cart_detail")

    # Redirect the url:"store:cart_detail"
        return redirect("store:cart_detail")


class CheckoutView(View):

    def _render_checkout(self, request, form):
        cart = Cart(request)
        items, invalid = cart.snapshot()
        if invalid:
            cart.prune(invalid)
            messages.warning(
                request, "Some items are no longer available and were removed.")
        if not items:
            return redirect("store:product_list")

        request.session["checkout_token"] = str(uuid.uuid4())
        return render(request, "store/checkout.html", {
            "form": form,
            "cart_items": items,
            "total_price": sum((item["total"] for item in items), Decimal("0.00")),
            "item_count": cart.get_item_count(),
            "checkout_token": request.session["checkout_token"],
        })

    def get(self, request):
        form = CheckoutForm(
            initial={"email": getattr(request.user, "email", "")})
        return self._render_checkout(request, form)

    def post(self, request):
        form = CheckoutForm(request.POST)
        if not form.is_valid():
            # 200 with field errors, not a redirect: the customer must see
            # *which* field is wrong, and nothing has been written yet.
            return self._render_checkout(request, form)

        cart = Cart(request)
        email = form.cleaned_data["email"]
        shipping_address = form.cleaned_data["shipping_address"]
        payment_method = form.cleaned_data["payment_method"]

        posted_key = request.POST.get("idempotency_key", "")
        try:
            idempotency_key = uuid.UUID(posted_key)
        except (AttributeError, TypeError, ValueError):
            idempotency_key = None

        if (idempotency_key is None or posted_key != request.session.get("checkout_token")):
            messages.error(
                request, "Your checkout session expired. Review your cart and try again.")
            return redirect("store:checkout")

        existing = Order.objects.filter(
            idempotency_key=idempotency_key).first()
        if existing:
            return redirect("store:order_confirmation", token=existing.token)

        items, invalid = cart.snapshot()
        if invalid:
            cart.prune(invalid)
            messages.error(
                request,
                "Some items are no longer available and were removed. Review your cart.")
            return redirect("store:cart_detail")

        if not items:
            messages.error(request, "Your cart is empty.")
            return redirect("store:cart_detail")

        for item in items:
            product = item["product"]
            if product.price <= 0:
                messages.error(
                    request, f"{product.title} is not available right now.")
                return redirect("store:cart_detail")
            if item["quantity"] > product.stock_quantity:
                messages.error(
                    request,
                    f"Not enough stock for {product.title}. "
                    f"Available: {product.stock_quantity}.")
                return redirect("store:cart_detail")

        total = sum((item["total"] for item in items), Decimal("0.00"))

        order_lines = []

        try:
            with transaction.atomic():
                order = Order.objects.create(
                    email=email,
                    shipping_address=shipping_address,
                    payment_method=payment_method,
                    total=total,
                    user=request.user if request.user.is_authenticated else None,
                    idempotency_key=idempotency_key,
                )

                for item in items:
                    product = item["product"]
                    quantity = item["quantity"]

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        product_title=product.title,
                        quantity=quantity,
                        unit_price=product.price,
                    )

                    rows = Product.objects.filter(pk=product.pk, stock_quantity__gte=quantity,).update(
                        stock_quantity=F("stock_quantity") - quantity, updated_at=timezone.now(),)
                    if rows != 1:
                        raise InsufficientStock(product.title)

                    order_lines.append(
                        f"- {product.title} x {quantity} @ {product.price}$")

                def send_confirmation():
                    items_text = "\n".join(order_lines)
                    message = f"""
                        Thank you for your order!

                        Order Number: {order.pk}
                        Order Total: {order.total}$

                        Items Purchased:
                            {items_text}

                        Shipping Address:
                            {order.shipping_address}

                        We appreciate your business and hope you enjoy your purchase!
                        """
                    try:
                        send_mail(
                            subject="Your order confirmation from My Store",
                            message=message,
                            from_email=None,
                            recipient_list=[email])
                    except Exception:
                        logger.exception(
                            "Order confirmation email failed for order %s", order.pk)

                transaction.on_commit(send_confirmation)

        except InsufficientStock as error:
            messages.error(
                request, f"{error} sold out while you were checking out. "
                "Review your cart and try again.")
            return redirect("store:cart_detail")
        except IntegrityError:
            existing = Order.objects.filter(
                idempotency_key=idempotency_key).first()
            if existing:
                return redirect("store:order_confirmation", token=existing.token)
            raise

        cart.clear()

        return redirect("store:order_confirmation", token=order.token)


class OrderConfirmationView(DetailView):
    model = Order
    template_name = "store/order_confirmation.html"
    context_object_name = "order"
    slug_field = "token"
    slug_url_kwarg = "token"
