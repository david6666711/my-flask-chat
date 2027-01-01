import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, DATABASE_URL="sqlite://", ADMIN_PASSWORD="test-only"):
    import server


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        self.ctx = server.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        server.db.drop_all()
        server.db.create_all()

    def post(self, url, **data):
        with self.client.session_transaction() as state:
            data['csrf'] = state['csrf']
        return self.client.post(url, data=data)

    def test_admin(self):
        self.assertEqual(self.client.get('/admin').status_code, 200)
        self.assertEqual(self.client.post('/admin').status_code, 400)
        self.assertEqual(self.post('/admin', password='test-only').status_code, 302)
        name = 'Лена / 2'
        self.post('/admin/ban', username=name)
        self.assertTrue(server.is_banned(name))
        self.assertIn(name, self.client.get('/admin').text)
        self.post('/admin/unban', username=name)
        self.assertFalse(server.is_banned(name))
        self.post('/admin/logout')
        self.client.get('/admin')
        self.post('/admin/ban', username=name)
        self.assertFalse(server.is_banned(name))

    def test_disabled_admin(self):
        with patch.object(server, 'ADMIN_PASSWORD', None):
            self.assertEqual(self.client.get('/admin').status_code, 503)

    def test_history(self):
        self.client.get('/admin')
        self.post('/admin', password='test-only')
        for n in range(52):
            server.db.session.add(server.Message(username='A', message=f'row-{n}', time='12:31'))
        server.db.session.commit()
        self.assertIn('row-51', self.client.get('/admin').text)
        self.assertIn('row-0', self.client.get('/admin?page=2').text)
        self.post('/admin/delete/1')
        self.assertEqual(server.Message.query.count(), 51)
        self.post('/admin/clear')
        self.assertEqual(server.Message.query.count(), 0)
