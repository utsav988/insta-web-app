# Ugram

An Instagram-like app with a Telegram-like chat built with Flask, SQLAlchemy, and Socket.IO.

## Quickstart

1. Create a virtual environment and install dependencies:

```
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

2. Initialize the database and run the server:

```
flask --app app.py init-db
python app.py
```

Open http://localhost:5000 and sign up.

## Features
- Posts with image/video uploads, captions
- Likes and comments
- Profiles
- Real-time 1:1 chat via Socket.IO