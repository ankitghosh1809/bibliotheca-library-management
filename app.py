"""Entry point. Run locally with `python app.py`; Vercel finds `app` here by itself."""

import os

from dotenv import load_dotenv

load_dotenv()  # settings from a local .env file, if there is one

from library import create_app  # noqa: E402

app = create_app()

if __name__ == "__main__":
    # The interactive debugger can run code on your machine: opt in only while developing.
    app.run(port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("FLASK_DEBUG") == "1")
