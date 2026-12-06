from django.contrib.auth import get_user_model
from django.test import TestCase


class EntryPointTests(TestCase):
    def test_root_redirects_to_first_officer_setup_when_no_officer_exists(self):
        response = self.client.get('/')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/setup/')

    def test_first_officer_can_be_created_from_setup_page(self):
        response = self.client.post(
            '/setup/',
            {
                'username': 'first-officer',
                'password1': 'A-strong-first-password-123!',
                'password2': 'A-strong-first-password-123!',
            },
        )

        self.assertRedirects(response, '/admin/login/')
        user = get_user_model().objects.get(username='first-officer')
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    def test_setup_is_unavailable_after_officer_exists(self):
        get_user_model().objects.create_superuser(
            username='existing-officer',
            password='A-strong-first-password-123!',
        )

        response = self.client.get('/setup/')

        self.assertEqual(response.status_code, 404)
