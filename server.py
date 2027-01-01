from flask import Flask, render_template, request, redirect, url_for, session, Response, abort
from flask_sock import Sock
from flask_sqlalchemy import SQLAlchemy
import json
import re
import secrets
from sqlalchemy.exc import SQLAlchemyError
from simple_websocket import ConnectionClosed
import threading
import os
from storage import database_for_startup
from datetime import datetime

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY') or secrets.token_hex(32)
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD')
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SOCK_SERVER_OPTIONS'] = {'ping_interval': 25, 'max_message_size': 3_000_000}
database, temporary = database_for_startup(
    os.getenv('DATABASE_URL'), os.getenv('RENDER') == 'true')
app.config['TEMPORARY_STORAGE'] = temporary
if temporary:
    app.logger.warning('Temporary SQLite storage on Render. Check PostgreSQL before restarting.')
app.config['SQLALCHEMY_DATABASE_URI'] = database
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True}
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
sock = Sock(app)

# username -> websocket
clients = {}
clients_lock = threading.Lock()


# --- МОДЕЛИ ---

class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), nullable=False)
    message = db.Column(db.Text, nullable=True)
    image = db.Column(db.Text, nullable=True)
    time = db.Column(db.String(10), nullable=False)

class BannedUser(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    reason = db.Column(db.String(200), nullable=True)
    banned_at = db.Column(db.String(20), nullable=False)

with app.app_context():
    db.create_all()

# --- УТИЛИТЫ ---

def is_banned(username):
    return BannedUser.query.filter_by(username=username).first() is not None

def broadcast(data, exclude=None):
    payload = json.dumps(data, ensure_ascii=False)
    with clients_lock:
        recipients = list(clients.items())
    for name, ws in recipients:
        if name != exclude:
            try:
                ws.send(payload)
            except (ConnectionClosed, OSError):
                continue  # the receive loop owns removal


def online_list():
    with clients_lock:
        return list(clients)


def disconnect(username, reason):
    with clients_lock:
        ws = clients.pop(username, None)
    if ws is None:
        return False
    try:
        ws.send(json.dumps({'exit': reason}))
        ws.close()
    except (ConnectionClosed, OSError):
        pass
    broadcast({'online': online_list()})
    return True


def packet(raw):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def message_data(msg):
    return dict(id=msg.id, username=msg.username, message=msg.message,
                image=msg.image, time=msg.time)


@sock.route('/ws')
def chat(ws):
    name = packet(ws.receive(timeout=15)).get('username')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 20 or not name.isprintable():
        ws.send(json.dumps({'exit': 'Введи имя длиной от 1 до 20 символов.'}))
        return
    name = name.strip()
    try:
        banned = is_banned(name)
    finally:
        db.session.remove()
    if banned:
        ws.send(json.dumps({'exit': 'Это имя заблокировано.'}))
        return
    with clients_lock:
        taken = name in clients
        if not taken:
            clients[name] = ws
    if taken:
        ws.send(json.dumps({'exit': 'Это имя уже занято. Выбери другое.'}))
        return
    try:
        # Release the database connection before waiting for a WebSocket.
        try:
            rows = Message.query.order_by(Message.id.desc()).limit(50).all()
            history = [message_data(row) for row in reversed(rows)]
        finally:
            db.session.remove()
        for row in history:
            ws.send(json.dumps(dict(row, history=True), ensure_ascii=False))
        ws.send(json.dumps({'ready': True}))
        broadcast({'system': f'👤 {name} вошёл в чат'}, exclude=name)
        broadcast({'online': online_list()})
        while True:
            raw = ws.receive()
            if raw is None:
                break
            with clients_lock:
                if clients.get(name) is not ws:
                    break
            data = packet(raw)
            text, image = data.get('message', ''), data.get('image')
            if (not isinstance(text, str) or len(text) > 4000
                    or (not text.strip() and not image)
                    or (image is not None and (not isinstance(image, str)
                        or len(image) > 2_796_240 or not re.fullmatch(
                            r'data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+=*', image)))):
                ws.send(json.dumps({'system': 'Проверь текст или формат изображения.'}))
                continue
            try:
                if is_banned(name):
                    ws.send(json.dumps({'exit': 'Это имя заблокировано.'}))
                    break
                msg = Message(username=name, message=text.strip(), image=image,
                              time=datetime.now().strftime('%H:%M'))
                db.session.add(msg)
                db.session.flush()
                outgoing = message_data(msg)
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                ws.send(json.dumps({'system': 'Сообщение не сохранено. Повтори отправку.'}))
                continue
            finally:
                db.session.remove()
            broadcast(outgoing)
    finally:
        with clients_lock:
            leaving = clients.get(name) is ws
            if leaving:
                del clients[name]
        if leaving:
            broadcast({'system': f'👤 {name} покинул чат'})
            broadcast({'online': online_list()})


# --- ОСНОВНЫЕ МАРШРУТЫ ---

@app.route('/')
def index():
    return render_template('index.html', temporary=app.config['TEMPORARY_STORAGE'])


@app.get('/healthz')
def health():
    try:
        db.session.execute(db.select(Message.id).limit(1))
        db.session.execute(db.select(BannedUser.id).limit(1))
    except SQLAlchemyError:
        return {'status': 'unavailable'}, 503
    return {'status': 'ok', 'temporary': app.config['TEMPORARY_STORAGE']}

@app.route('/sitemap.xml')
def sitemap():
    xml = '''<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://my-flask-chat-wxxd.onrender.com/</loc>
  <changefreq>daily</changefreq><priority>1.0</priority></url>
</urlset>'''
    return Response(xml, mimetype='application/xml')

@app.route('/robots.txt')
def robots():
    return Response('User-agent: *\nAllow: /\nSitemap: https://my-flask-chat-wxxd.onrender.com/sitemap.xml', mimetype='text/plain')

# --- АДМИНКА ---

@app.before_request
def admin_forms():
    if request.path.startswith('/admin'):
        if not ADMIN_PASSWORD:
            abort(503, 'Вход отключён. Задайте ADMIN_PASSWORD на сервере.')
        if request.method == 'POST':
            if not session.get('csrf') or request.form.get('csrf') != session['csrf']:
                abort(400, 'Обновите страницу и повторите действие.')
        elif 'csrf' not in session:
            session['csrf'] = secrets.token_hex(32)


@app.route('/admin', methods=['GET', 'POST'])
def admin():
    if request.method == 'POST':
        if secrets.compare_digest(request.form.get('password', '').encode(), ADMIN_PASSWORD.encode()):
            session.clear()
            session['csrf'] = secrets.token_hex(32)
            session['admin'] = True
            return redirect(url_for('admin'))
        return render_template('admin_login.html', error='Неверный пароль')
    if not session.get('admin'):
        return render_template('admin_login.html', error=None)
    page = db.paginate(db.select(Message).options(db.defer(Message.image)).order_by(
        Message.id.desc()), per_page=50, error_out=False)
    messages_list = page.items
    banned_list = BannedUser.query.all()
    return render_template('admin.html',
        messages=messages_list, page=page,
        banned=banned_list,
        online=online_list(),
        online_count=len(online_list())
    )

@app.route('/admin/delete/<int:idx>', methods=['POST'])
def admin_delete(idx):
    if not session.get('admin'): return redirect(url_for('admin'))
    msg = db.session.get(Message, idx)
    if msg:
        db.session.delete(msg)
        db.session.commit()
        broadcast({'deleted': idx})
    return redirect(url_for('admin'))

@app.route('/admin/clear', methods=['POST'])
def admin_clear():
    if not session.get('admin'): return redirect(url_for('admin'))
    db.session.query(Message).delete()
    db.session.commit()
    broadcast({'clear': True, 'system': '🗑 Чат очищен администратором'})
    return redirect(url_for('admin'))

@app.route('/admin/ban', methods=['POST'])
def admin_ban():
    username = request.form['username']
    if not session.get('admin'): return redirect(url_for('admin'))
    reason = request.form.get('reason', 'Нарушение правил')
    if not is_banned(username):
        db.session.add(BannedUser(
            username=username,
            reason=reason,
            banned_at=datetime.now().strftime('%d.%m.%Y %H:%M')
        ))
        db.session.commit()
    disconnect(username, f'Вы заблокированы. Причина — {reason}')
    broadcast({'system': f'🚫 {username} заблокирован администратором'})
    return redirect(url_for('admin'))

@app.route('/admin/unban', methods=['POST'])
def admin_unban():
    username = request.form['username']
    if not session.get('admin'): return redirect(url_for('admin'))
    BannedUser.query.filter_by(username=username).delete()
    db.session.commit()
    return redirect(url_for('admin'))

@app.route('/admin/kick', methods=['POST'])
def admin_kick():
    username = request.form['username']
    if not session.get('admin'): return redirect(url_for('admin'))
    if disconnect(username, 'Администратор отключил вас от чата.'):
        broadcast({'system': f'⚠️ {username} отключён администратором'})
    return redirect(url_for('admin'))

@app.route('/admin/announce', methods=['POST'])
def admin_announce():
    if not session.get('admin'): return redirect(url_for('admin'))
    text = request.form.get('text', '').strip()
    if text:
        broadcast({'system': f'📢 {text}'})
    return redirect(url_for('admin'))

@app.post('/admin/logout')
def admin_logout():
    session.clear()
    return redirect(url_for('admin'))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '5000')), debug=False)
