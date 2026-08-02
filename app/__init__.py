import os

from flask import Flask
from flask_login import current_user
from flask_wtf import CSRFProtect

from app.db import init_db
from app.auth import login_manager

csrf = CSRFProtect()


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "dev-only-not-secret")

    init_db()

    login_manager.init_app(app)
    csrf.init_app(app)

    from app.routes import bp
    app.register_blueprint(bp)

    @app.context_processor
    def inject_sidebar_badges():
        # Runs on every render for a logged-in admin — cheap COUNT queries,
        # so the main sidebar can show live counts next to each module
        # (Data Quality, Lapsed Donors, Needs Thank-You) without every route
        # having to compute and pass them individually.
        if not current_user.is_authenticated:
            return {}
        from app.db import get_session
        from app.insights import get_sidebar_badges
        session = get_session()
        badges = get_sidebar_badges(session)
        session.close()
        return {"sidebar_badges": badges}

    return app
