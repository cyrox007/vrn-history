import secrets

def generate_csrf_token():
    return secrets.token_hex(32)

def validate_csrf_token(form_token, session_token):
    if not form_token or not session_token:
        return False
    return secrets.compare_digest(form_token, session_token)