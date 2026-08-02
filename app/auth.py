from flask_login import LoginManager

from app.db import AdminUser, get_session

login_manager = LoginManager()
login_manager.login_view = "main.login"
login_manager.login_message = "Please log in to access the admin dashboard."
login_manager.login_message_category = "error"


@login_manager.user_loader
def load_user(user_id):
    session = get_session()
    user = session.get(AdminUser, int(user_id))
    session.close()
    return user
