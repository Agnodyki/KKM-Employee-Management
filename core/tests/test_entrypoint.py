from django.test import TestCase


class EntryPointTests(TestCase):
    def test_root_redirects_to_admin(self):
        response = self.client.get('/')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/admin/')
