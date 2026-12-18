import os

import uvicorn

from .examples import install_examples
from .settings import DATA_DIR, HOST, KEY_NAME, load_settings
from .store import Store
from .web import create_app


def main():
    config = load_settings()
    first_run = not (DATA_DIR / "library.sqlite3").exists()
    store = Store(DATA_DIR)
    if first_run:
        install_examples(store)
    token = os.environ.get(KEY_NAME)
    app = create_app(config, store, token, None)
    uvicorn.run(app, host=HOST, port=config.port, proxy_headers=False, access_log=False)
