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
- **Accounts** — register, log in, log out, and a "My Orders" page that only ever
  shows the signed-in user's orders.
- **Checkout** — collects an email, shipping address and payment method (cash on
  delivery or a card stub), re-checks stock, creates the order and its line
  items, decrements stock, and clears the cart.
- **Confirmation** — an email is sent, and the receipt lives at an unguessable
  `/order/<uuid>/confirmation/` URL. Guests can open it without logging in, and
  nobody can enumerate other people's orders by counting IDs.
- **Admin inventory** — edit stock and prices straight from the product list,
  bulk actions to activate/deactivate products or add stock, and a stock-status
  column that flags items about to run out.

## Stack

- Django 6.1 on Python 3.14 (any recent Python works)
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

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

- Storefront: http://127.0.0.1:8000/
- Admin: http://127.0.0.1:8000/admin/ — add a category, then products with images

Two things worth knowing before the first run:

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

  Nothing loads a `.env` file, so export these in your shell (or wire up
  `django-environ` later). `DEFAULT_FROM_EMAIL` defaults to `orders@store.com`.

## How a purchase flows

1. `ProductListView` and `CategoryProductListView` show the catalog, filtered to
   active products.
2. Add to cart POSTs to `CartView`, which stores the item in `request.session`
   through `store/cart.py`.
3. The cart page lets the customer change quantities. Save re-checks each
   quantity against current stock before writing it back.
4. Purchase goes to `CheckoutView`: it validates the form, checks stock again,
   creates `Order` and `OrderItem` rows (each line stores the unit price at
   purchase time), decrements stock, sends the email, clears the cart, and
   redirects to the receipt.
5. If the customer was logged in, the order is attached to their account and
   appears under `/accounts/orders/`.

## Project layout

```
ecommerce_project/      settings, root URLs, WSGI
store/
  models.py             Category, Product, ProductImage, Order, OrderItem
  cart.py               session-backed Cart (no model)
  views.py              catalog, cart, checkout, confirmation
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

- **Session state for a cart** — `store/cart.py` keeps a dict of
  `{product_pk: {title, quantity, price}}` in `request.session`, which is why the
  cart survives across pages without a logged-in user.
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

- **Cart money is `float`** — `Cart.get_total_price()` sums floats while
  `Order.total` is a `DecimalField`. It displays correctly, but the types should
  match; this is the next thing I would fix.
- **Checkout is not atomic** — order creation, stock decrement and email are not
  wrapped in a transaction, so a failure midway can leave partial state.
- **No tests** — the flows were verified by hand. Tests for the cart, checkout
  and stock rules are the highest-value next step.
- **Guest orders cannot be claimed** — an order placed before signing up stays
  unattached; there is no "attach this order to my account" flow.
- **Payment is a stub** — cash on delivery and a card option are both recorded on
  the order, but no gateway is contacted. Every order is created `Pending` and
  moved along by hand in the admin.
- **Not deployment-ready** — `SECRET_KEY` is in settings, `DEBUG = True`, no
  `ALLOWED_HOSTS`, no static file pipeline. That is the production-hardening
  milestone I have not done yet.

## Next

- Product variants (size, colour, SKU with per-variant stock)
- Decimal money end to end, atomic checkout, tests
- Production settings: secrets from the environment, `DEBUG = False`, SMTP
  credentials for a real provider, static files served by the web server
