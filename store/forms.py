from django import forms

from .models import Order


class CheckoutForm(forms.Form):
    """
    Server-side checkout validation.

    The HTML uses ``novalidate``: browser bubbles would hide these errors,
    and the browser is not the authority anyway.
    """

    email = forms.EmailField(
        max_length=254,
        widget=forms.EmailInput(
            attrs={"class": "form-control", "autocomplete": "email"}),
    )

    shipping_address = forms.CharField(
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 3}),
    )

    payment_method = forms.ChoiceField(
        choices=Order.PaymentMethod.choices,
        initial=Order.PaymentMethod.COD,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )


class AddToCartForm(forms.Form):
    """
    The quantity box on the product detail page.
    """

    quantity = forms.IntegerField(
        min_value=1,
        initial=1,
        error_messages={"required": "Enter a quantity of at least 1."},
    )


class CartQuantityForm(forms.Form):
    """
    One integer field per cart line, named ``qty_<product_pk>``.

    Built per request because each line's maximum is that product's stock,
    and the view caps above-stock values with a warning instead of rejecting.
    """

    def __init__(self, data, products):
        super().__init__(data)
        for product in products:
            self.fields[f"qty_{product.pk}"] = forms.IntegerField(
                min_value=0,
                required=False,
                label=product.title,
            )
