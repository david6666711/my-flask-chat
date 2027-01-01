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


class StorageTests(unittest.TestCase):
    @patch('storage.time.sleep')
    def test_missing_host_on_render(self, sleep):
        import socket
        from storage import TEMPORARY, database_for_startup
        url = 'postgresql://db.invalid/chat'
        with patch('storage.socket.getaddrinfo', side_effect=socket.gaierror(socket.EAI_NONAME, 'not found')):
            self.assertEqual(database_for_startup(url, True), (TEMPORARY, True))
            self.assertFalse(database_for_startup(url, False)[1])
        with patch('storage.socket.getaddrinfo', side_effect=socket.gaierror(socket.EAI_AGAIN, 'retry')):
            self.assertEqual(database_for_startup(url, True), (TEMPORARY, True))
        with patch('storage.socket.getaddrinfo', side_effect=[socket.gaierror(socket.EAI_AGAIN, 'retry'), []]):
            self.assertFalse(database_for_startup(url, True)[1])

    def test_normal_postgres(self):
        from storage import database_for_startup
        with patch('storage.socket.getaddrinfo', return_value=[]):
            url, temporary = database_for_startup('postgres://db.example/chat', True)
            self.assertEqual(url, 'postgresql+psycopg2://db.example/chat')
            self.assertFalse(temporary)

    def test_warning_and_health(self):
        client = server.app.test_client()
        for value in (True, False):
            with patch.dict(server.app.config, TEMPORARY_STORAGE=value):
                self.assertEqual('Временный чат' in client.get('/').text, value)
                self.assertEqual(client.get('/healthz').json, {'status': 'ok', 'temporary': value})
