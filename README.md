# Simple E-Commerce Store

A small storefront built with Django: a product catalog with categories and image
galleries, a session-based cart that works without an account, user accounts with
order history, and a checkout that creates an order and emails a confirmation.

I built this to learn how Django fits together end to end — sessions, forms,
class-based views, the admin, custom template tags — rather than to ship a
production shop. The "Known limitations" section at the bottom is honest about
what is still missing.

## Features

- **Catalog** — products with categories, a primary image plus a gallery, and
  detail pages. Only active products are visible, and the list paginates.
- **Cart without login** — items live in the session, so guests can shop before
  signing up. Quantities can be changed or removed, and are capped at the
  available stock.
- **Accounts** — register with a username, email and password, log in, log out,
  and a "My Orders" page that only ever shows the signed-in user's orders.
- **Checkout** — a Django form collects an email, shipping address and payment
  method (cash on delivery or a card stub); an invalid field comes back with the
  error under it and nothing is written, and a product whose price is not
  positive is refused. The order and its line items are created in one
  transaction, stock is decremented, and the cart is cleared. Submitting the
  same checkout page twice returns the first order instead of creating a second.
- **Confirmation** — an email is sent, and the receipt lives at an unguessable
  `/order/<uuid>/confirmation/` URL. Guests can open it without logging in, and
  nobody can enumerate other people's orders by counting IDs.
- **Admin inventory** — edit stock and prices straight from the product list,
  bulk actions to activate/deactivate products or add stock, and a stock-status
  column that flags items about to run out.

## Stack

- Django 6.1 on Python 3.15 (any recent Python works)
- SQLite — no database server to install
- Bootstrap 5 via CDN, plus one small stylesheet of my own
- Pillow for image uploads

## Getting started

```powershell
git clone https://github.com/Rootcanon/Ecommerce_Project.git
cd Ecommerce_Project

python -m venv .venv
.\.venv\Scripts\Activate.ps1        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# Django will not start without a secret key. Generate one and set it for this
# shell — every new terminal needs this line (or store it as a user env var):
$env:SECRET_KEY = python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

- Storefront: http://127.0.0.1:8000/
- Admin: http://127.0.0.1:8000/admin/ — add a category, then products with images

Three things worth knowing before the first run:

- `db.sqlite3` and `media/` are gitignored, so a fresh clone starts with an empty
  database. Create the superuser, then add products through the admin.
- Email defaults to Django's console backend, so order confirmations print to the
  terminal instead of being delivered. To send real mail, set the environment
  variables below before starting the server — setting `EMAIL_HOST` alone switches
  `MAILERS` to SMTP; unset, the console backend is kept:

  ```
  EMAIL_HOST=smtp.example.com
  EMAIL_PORT=587                 # default 587; STARTTLS only, 465 is not supported
  EMAIL_HOST_USER=apikey
  EMAIL_HOST_PASSWORD=secret
  EMAIL_USE_TLS=1                # "0" disables STARTTLS
  DEFAULT_FROM_EMAIL=orders@yourstore.com
  ```

  There is no `.env` loader: export these in your shell, or set them as user
  environment variables so every new shell has them. `SECRET_KEY` is required
  the same way — Django refuses to start without it. `DEFAULT_FROM_EMAIL`
  defaults to `orders@store.com`.
- `DEBUG` is on by default; only the value `1`, or the variable being unset,
  means on. To turn it off for the current shell, and back on again:

  ```powershell
  $env:DEBUG = "0"          # off — redirects to https, secure-only cookies
  Remove-Item Env:DEBUG     # back to the default (on)
  ```

  `ALLOWED_HOSTS` defaults to `localhost,127.0.0.1`. With `DEBUG=0` Django also
  stops serving `media/` and the admin's static files under `runserver`, and a
  request whose `Host` header is not listed gets `400` — so set both for a real
  deployment, as user environment variables rather than in one shell:

  ```
  DEBUG=0
  ALLOWED_HOSTS=shop.example.com,www.shop.example.com
  ```

  Do not run the test suite with `DEBUG=0` exported: the HTTPS redirect turns
  every test request into a `301`.

## How a purchase flows

1. `ProductListView` and `CategoryProductListView` show the catalog, filtered to
   active products.
2. Add to cart POSTs to `CartView`, which stores the item in `request.session`
   through `store/cart.py`.
3. The cart page lets the customer change quantities. Save re-checks each
   quantity against current stock before writing it back.
4. Purchase goes to `CheckoutView`: the bound `CheckoutForm` validates the
   fields (errors re-render the page and keep what was typed), then the `Order`
   and `OrderItem` rows and the stock decrement run in one `transaction.atomic()`.
   Each line stores the unit price and the product title at purchase time. The
   email is sent after the commit, the cart is cleared, and a repeated submit
   with the same key redirects to the existing order.
5. If the customer was logged in, the order is attached to their account and
   appears under `/accounts/orders/`.

## Project layout

```
ecommerce_project/      settings, root URLs, WSGI
store/
  models.py             Category, Product, ProductImage, Order, OrderItem
  cart.py               session-backed Cart (no model)
  forms.py              CheckoutForm, AddToCartForm, CartQuantityForm
  views.py              catalog, cart, checkout, confirmation
  tests.py              tests for the cart, checkout and order history
  admin.py              inventory admin
  context_processors.py cart item count for the navbar badge
  templatetags/money.py {% money %} filter
  templates/store/      base template and storefront pages
  static/css/main.css   small overrides on top of Bootstrap
accounts/
  forms.py              RegisterForm, LoginForm
  views.py              RegisterView, MyOrdersView, OrderDetailView
  templates/accounts/   register, login, order list, order detail
```

## What I learned

- **Session state for a cart** — `store/cart.py` keeps only
  `{product_pk: {"quantity": n}}` in `request.session`; titles and prices are
  read from the database on every render, which is why the cart survives across
  pages without a logged-in user and can never charge a stale price.
- **Django forms for validation** — `CheckoutForm` replaces hand-written
  `request.POST` checks: an `EmailField`, a required address, and a
  `ChoiceField` whose choices come from `Order.PaymentMethod.choices`. Invalid
  input re-renders the page with the error under the field instead of
  redirecting with a generic message. The cart uses the same idea:
  `AddToCartForm` for the add box, and `CartQuantityForm`, which builds one
  `qty_<pk>` integer field per product in the cart at request time.
- **The messages framework** — used for "added to cart", "cart updated", login
  and registration notices, and checkout errors. The base template renders them
  once, and they are gone on the next request.
- **FileField / ImageField with Pillow** — `ProductImage` uploads go to
  `media/products/<year>/<month>/<day>/`, thumbnails are rendered in the admin
  with `format_html`, and media is served by Django only while `DEBUG = True`.
- **ModelAdmin customization** — `list_display`, `list_editable`, `list_filter`,
  `search_fields`, inline editing of product images, and bulk actions written
  with `@admin.action` plus `queryset.update(stock_quantity=F("stock_quantity") + 10)`.
- **Email** — `send_mail` from the checkout view, with `MAILERS["default"]`
  switching between the console and SMTP backends based on `EMAIL_HOST`, and
  `DEFAULT_FROM_EMAIL` supplying the sender.
- **Template inheritance and custom tags** — one `base.html` with blocks for the
  title, content and page scripts, and a `{% money %}` filter that formats
  `Decimal` values as `$1,234.50` in one place instead of in every template.

## Known limitations

I stopped at the point where the app does what it set out to do. What is left,
roughly in priority order:

- **Guest orders cannot be claimed** — an order placed before signing up stays
  unattached; there is no "attach this order to my account" flow.
- **Payment is a stub** — cash on delivery and a card option are both recorded on
  the order, but no gateway is contacted. Every order is created `Pending` and
  moved along by hand in the admin.
- **Not deployment-ready** — `SECRET_KEY`, `DEBUG` and `ALLOWED_HOSTS` now come
  from the environment, but there is no HTTPS/cookie hardening yet and no
  static file pipeline.

## Next

- Product variants (size, colour, SKU with per-variant stock)
- HTTPS redirect and secure cookies when `DEBUG` is off, SMTP credentials for a
  real provider, static files served by the web server
