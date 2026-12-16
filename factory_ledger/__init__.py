"""factory-ledger: order-to-audit prototype for a small snack factory."""
import os
import secrets

from flask import Flask, g

from .db import connect
from .money import rs, fmt_bp
from .units import fmt_qty


def create_app(db_path: str | None = None, seed_if_missing: bool = True) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    os.makedirs(app.instance_path, exist_ok=True)
    path = db_path or os.environ.get("DB_PATH") or os.path.join(app.instance_path, "factory.db")
    app.config["DB_PATH"] = path

    key_file = os.path.join(app.instance_path, "secret_key")
    if os.environ.get("SECRET_KEY"):
        app.secret_key = os.environ["SECRET_KEY"]
    else:
        if not os.path.exists(key_file):
            with open(key_file, "w") as fh:
                fh.write(secrets.token_hex(32))
        with open(key_file) as fh:
            app.secret_key = fh.read().strip()

    if seed_if_missing and (path == ":memory:" or not os.path.exists(path)):
        from .seed import seed
        con = connect(path)
        seed(con)
        if path == ":memory:":
            app.config["MEMORY_DB"] = con
        else:
            con.close()

    from .export import cell_text
    app.jinja_env.filters.update(rs=rs, bp=fmt_bp, qty=fmt_qty, cell=cell_text)

    @app.teardown_appcontext
    def _close(exc):
        db = g.pop("db", None)
        if db is not None and not app.config.get("MEMORY_DB"):
            db.close()

    from .web import bp
    app.register_blueprint(bp)
    return app


def get_db():
    from flask import current_app
    if "db" not in g:
        g.db = current_app.config.get("MEMORY_DB") or connect(current_app.config["DB_PATH"])
    return g.db
