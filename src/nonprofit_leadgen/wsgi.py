"""Gunicorn factory, created in one worker without preloading or migration."""
import os
from pathlib import Path

from .config import load_project_env
from .web import create_app


def application():
    load_project_env()
    os.environ.setdefault('LEAD_GENERATOR_OLLAMA_ENABLED', 'false')
    review = os.environ.get('LEAD_GENERATOR_REVIEW_DIRECTORY') or None
    database = Path(review) / 'review.db' if review else os.environ.get('LEAD_GENERATOR_DB', '/app/data/nonprofits.db')
    return create_app(database, review_directory=review)
