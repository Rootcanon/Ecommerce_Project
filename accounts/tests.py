from django.test import TestCase
from django.urls import reverse
from django.contrib.auth.models import User


# Create your tests here.
class RegistrationTests(TestCase):
    """Signup requires an email — checkout prefills it for logged-in users."""

    def register(self, **overrides):
        data = {
            "username": "buyer",
            "email": "buyer@example.com",
            "password1": "ComplexPass!234",
            "password2": "ComplexPass!234",
        }
        data.update(overrides)
        return self.client.post(reverse("accounts:register"), data)

    def test_blank_email_is_refused(self):
        response = self.register(email="")

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        self.assertFalse(User.objects.filter(username="buyer").exists())

    def test_valid_signup_creates_the_user(self):
        response = self.register()

        self.assertRedirects(
            response, reverse("accounts:login"), fetch_redirect_response=False)
        user = User.objects.get(username="buyer")
        self.assertEqual(user.email, "buyer@example.com")

    def test_email_is_stored_lowercase(self):
        self.register(email="Buyer@Example.COM")

        self.assertEqual(
            User.objects.get(username="buyer").email, "buyer@example.com")

    def test_duplicate_email_is_refused(self):
        User.objects.create_user(
            username="first", email="buyer@example.com",
            password="ComplexPass!234")

        response = self.register(email="BUYER@example.com")

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        self.assertEqual(User.objects.count(), 1)
