from flask import Flask
from views.dashboard.home import views

def install(app: Flask): 
    app.add_url_rule(
        '/dashboard',
        view_func=views.DashboardPage.as_view('admin.dashboard')
    )
    
    app.add_url_rule(
        '/dashboard/settings',
        view_func=views.DashboardPage.as_view('admin.settings')
    )

    app.add_url_rule(
        '/dashboard/logout',
        view_func=views.LogoutPage.as_view('auth.logout')
    )

    app.add_url_rule(
        '/dashboard/login',
        view_func=views.LoginPage.as_view('auth.login')
    )
    
    app.add_url_rule(
        '/dashboard/register',
        view_func=views.RegisterPage.as_view('auth.register')
    )