"""Development entry point:  python run.py

For production use gunicorn (see Dockerfile):
    gunicorn --bind 0.0.0.0:8000 "run:app"
"""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=True)
