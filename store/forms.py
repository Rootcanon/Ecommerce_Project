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
