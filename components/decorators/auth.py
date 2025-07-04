import functools
from flask import redirect, url_for, session

def login_required(view):
    @functools.wraps(view)
    def wrapped_view(*args, **kwargs):
        
        if session.get('user_id') is None:
            return redirect(url_for('auth.login'))
        
        return view(*args, **kwargs)

    return wrapped_view