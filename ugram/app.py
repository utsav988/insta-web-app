import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from flask import Flask, render_template, request, redirect, url_for, flash, session, send_from_directory
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, login_user, login_required, logout_user, current_user, UserMixin
from flask_bcrypt import Bcrypt
from flask_socketio import SocketIO, join_room, leave_room, emit

# ----------------------------------------------------------------------------
# App configuration
# ----------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / 'static' / 'uploads'
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(BASE_DIR / 'static'), template_folder=str(BASE_DIR / 'templates'))
app.config['SECRET_KEY'] = os.environ.get('UGRAM_SECRET_KEY', 'dev-secret-change-me')
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', f"sqlite:///{BASE_DIR / 'ugram.db'}")
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = str(UPLOAD_DIR)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB

socketio = SocketIO(app, async_mode='threading')
db = SQLAlchemy(app)
bcrypt = Bcrypt(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'


# ----------------------------------------------------------------------------
# Database models
# ----------------------------------------------------------------------------
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(32), unique=True, nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    bio = db.Column(db.String(280), default='')
    avatar_path = db.Column(db.String(512))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    posts = db.relationship('Post', backref='author', lazy=True)

    def set_password(self, raw_password: str) -> None:
        self.password_hash = bcrypt.generate_password_hash(raw_password).decode('utf-8')

    def check_password(self, raw_password: str) -> bool:
        return bcrypt.check_password_hash(self.password_hash, raw_password)


class Post(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    media_path = db.Column(db.String(512), nullable=False)
    caption = db.Column(db.String(2200), default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    comments = db.relationship('Comment', backref='post', cascade='all, delete-orphan', lazy=True)
    likes = db.relationship('Like', backref='post', cascade='all, delete-orphan', lazy=True)


class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.String(1000), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    author = db.relationship('User', lazy=True)


class Like(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# Chat models (Telegram-like)
class Conversation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120))  # optional for group chats
    is_group = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    members = db.relationship('ConversationMember', backref='conversation', cascade='all, delete-orphan', lazy=True)
    messages = db.relationship('Message', backref='conversation', cascade='all, delete-orphan', lazy=True)


class ConversationMember(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversation.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', lazy=True)


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversation.id'), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.String(5000), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    sender = db.relationship('User', lazy=True)


# ----------------------------------------------------------------------------
# Login loader
# ----------------------------------------------------------------------------
@login_manager.user_loader
def load_user(user_id: str) -> Optional[User]:
    return db.session.get(User, int(user_id))


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.mp4', '.mov', '.avi'}


def is_allowed_file(filename: str) -> bool:
    ext = Path(filename).suffix.lower()
    return ext in ALLOWED_EXTENSIONS


def save_upload(file_storage) -> str:
    ext = Path(file_storage.filename).suffix.lower()
    unique_name = f"{uuid.uuid4().hex}{ext}"
    dst = UPLOAD_DIR / unique_name
    file_storage.save(dst)
    return f"uploads/{unique_name}"


# ----------------------------------------------------------------------------
# Routes: Auth
# ----------------------------------------------------------------------------
@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        if not username or not email or not password:
            flash('Please fill all fields', 'error')
            return redirect(url_for('signup'))
        if User.query.filter((User.username == username) | (User.email == email)).first():
            flash('Username or email already taken', 'error')
            return redirect(url_for('signup'))
        user = User(username=username, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        return redirect(url_for('feed'))
    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username_or_email = request.form.get('username_or_email', '').strip().lower()
        password = request.form.get('password', '')
        user = User.query.filter((User.username == username_or_email) | (User.email == username_or_email)).first()
        if not user or not user.check_password(password):
            flash('Invalid credentials', 'error')
            return redirect(url_for('login'))
        login_user(user)
        return redirect(url_for('feed'))
    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


# ----------------------------------------------------------------------------
# Routes: Feed and posts
# ----------------------------------------------------------------------------
@app.route('/')
@login_required
def feed():
    posts = Post.query.order_by(Post.created_at.desc()).all()
    # Preload likes count and whether current user liked each
    liked_post_ids = {like.post_id for like in Like.query.filter_by(user_id=current_user.id).all()}
    return render_template('feed.html', posts=posts, liked_post_ids=liked_post_ids)


@app.route('/post', methods=['POST'])
@login_required
def create_post():
    file = request.files.get('media')
    caption = request.form.get('caption', '')
    if not file or not is_allowed_file(file.filename):
        flash('Please upload a valid image or video', 'error')
        return redirect(url_for('feed'))
    rel_path = save_upload(file)
    post = Post(user_id=current_user.id, media_path=rel_path, caption=caption)
    db.session.add(post)
    db.session.commit()
    return redirect(url_for('feed'))


@app.route('/like/<int:post_id>', methods=['POST'])
@login_required
def toggle_like(post_id: int):
    post = db.session.get(Post, post_id)
    if not post:
        flash('Post not found', 'error')
        return redirect(url_for('feed'))
    existing = Like.query.filter_by(post_id=post_id, user_id=current_user.id).first()
    if existing:
        db.session.delete(existing)
    else:
        db.session.add(Like(post_id=post_id, user_id=current_user.id))
    db.session.commit()
    return redirect(url_for('feed'))


@app.route('/comment/<int:post_id>', methods=['POST'])
@login_required
def add_comment(post_id: int):
    post = db.session.get(Post, post_id)
    if not post:
        flash('Post not found', 'error')
        return redirect(url_for('feed'))
    content = request.form.get('content', '').strip()
    if not content:
        return redirect(url_for('feed'))
    comment = Comment(post_id=post_id, user_id=current_user.id, content=content)
    db.session.add(comment)
    db.session.commit()
    return redirect(url_for('feed'))


@app.route('/u/<username>')
@login_required
def profile(username: str):
    user = User.query.filter_by(username=username.lower()).first_or_404()
    posts = Post.query.filter_by(user_id=user.id).order_by(Post.created_at.desc()).all()
    return render_template('profile.html', profile_user=user, posts=posts)


@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)


# ----------------------------------------------------------------------------
# Routes: Chat (Telegram-like)
# ----------------------------------------------------------------------------
@app.route('/chat')
@login_required
def chat_home():
    # List conversations for the sidebar
    conv_ids = [m.conversation_id for m in ConversationMember.query.filter_by(user_id=current_user.id).all()]
    conversations = Conversation.query.filter(Conversation.id.in_(conv_ids)).order_by(Conversation.created_at.desc()).all()

    active_id = request.args.get('id', type=int)
    active_conv = None
    messages = []
    members = []
    if active_id:
        active_conv = db.session.get(Conversation, active_id)
        if active_conv:
            messages = Message.query.filter_by(conversation_id=active_id).order_by(Message.created_at.asc()).all()
            members = [m.user for m in ConversationMember.query.filter_by(conversation_id=active_id).all()]
    return render_template('chat.html', conversations=conversations, active_conv=active_conv, messages=messages, members=members)


@app.route('/chat/start', methods=['POST'])
@login_required
def start_chat():
    username = request.form.get('username', '').strip().lower()
    if not username:
        return redirect(url_for('chat_home'))
    target = User.query.filter_by(username=username).first()
    if not target:
        flash('User not found', 'error')
        return redirect(url_for('chat_home'))

    # Find existing 1-1 conversation
    conv = (
        db.session.query(Conversation)
        .join(ConversationMember)
        .filter(Conversation.is_group == False)  # noqa: E712
        .filter(ConversationMember.user_id.in_([current_user.id, target.id]))
        .group_by(Conversation.id)
        .having(db.func.count(ConversationMember.id) == 2)
        .first()
    )
    if not conv:
        conv = Conversation(is_group=False)
        db.session.add(conv)
        db.session.flush()
        db.session.add(ConversationMember(conversation_id=conv.id, user_id=current_user.id))
        db.session.add(ConversationMember(conversation_id=conv.id, user_id=target.id))
        db.session.commit()
    return redirect(url_for('chat_home', id=conv.id))


# ----------------------------------------------------------------------------
# Socket.IO events
# ----------------------------------------------------------------------------
@socketio.on('join')
@login_required
def handle_join(data):
    conversation_id = int(data.get('conversation_id'))
    join_room(f"conv:{conversation_id}")


@socketio.on('leave')
@login_required
def handle_leave(data):
    conversation_id = int(data.get('conversation_id'))
    leave_room(f"conv:{conversation_id}")


@socketio.on('message')
@login_required
def handle_message(data):
    conversation_id = int(data.get('conversation_id'))
    content = (data.get('content') or '').strip()
    if not content:
        return

    # Ensure the user is a member
    is_member = ConversationMember.query.filter_by(conversation_id=conversation_id, user_id=current_user.id).first()
    if not is_member:
        return

    msg = Message(conversation_id=conversation_id, sender_id=current_user.id, content=content)
    db.session.add(msg)
    db.session.commit()

    emit('message', {
        'id': msg.id,
        'conversation_id': conversation_id,
        'sender': current_user.username,
        'content': msg.content,
        'created_at': msg.created_at.isoformat(),
    }, room=f"conv:{conversation_id}")


# ----------------------------------------------------------------------------
# CLI/setup helpers
# ----------------------------------------------------------------------------
@app.cli.command('init-db')
def init_db():
    db.create_all()
    print('Database initialized')


# ----------------------------------------------------------------------------
# App entry
# ----------------------------------------------------------------------------
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)