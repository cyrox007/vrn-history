from flask import Flask
from views.dashboard.home import views

from setting import config

def install(app: Flask): 
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}',
        view_func=views.DashboardPage.as_view('admin.dashboard')
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/logout',
        view_func=views.LogoutPage.as_view('auth.logout'),
        methods=['POST']
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/login',
        view_func=views.LoginPage.as_view('auth.login')
    )
    
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/register',
        view_func=views.RegisterPage.as_view('auth.register')
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/password',
        view_func=views.OwnPasswordPage.as_view('auth.change_password'),
        methods=['GET', 'POST']
    )
