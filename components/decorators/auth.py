import functools
from flask import redirect, url_for, session, request

from database import db_session
from components.models.user import User

def login_required(view):
    @functools.wraps(view)
    def wrapped_view(*args, **kwargs):
        user_id = session.get('user_id', None)
        
        if user_id is None:
            return redirect(url_for('auth.login', next=url_for(request.endpoint)))
        
        kwargs['current_user'] = db_session.query(User).get(int(user_id))
        
        return view(*args, **kwargs)

    return wrapped_view