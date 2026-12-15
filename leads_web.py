"""Run the local lead viewer: uv run python leads_web.py"""
import argparse
import logging
from pathlib import Path

from nonprofit_leadgen.web import create_app


def main():
    parser = argparse.ArgumentParser(description="Local nonprofit lead viewer and outreach draft editor")
    parser.add_argument("--db", default="data/nonprofits.db", help="Path to the local SQLite database")
    parser.add_argument("--port", type=int, default=5055, help="Local port (default: 5055)")
    parser.add_argument("--review-directory", help="Prepared isolated M7 workspace; uses its review.db")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    database = Path(args.review_directory) / "review.db" if args.review_directory else args.db
    app = create_app(database, review_directory=args.review_directory)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
