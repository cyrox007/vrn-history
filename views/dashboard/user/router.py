from flask import Flask
from views.dashboard.user import views

def install(app: Flask):
    app.add_url_rule(
        '/dashboard/users',
        view_func=views.DashboardUserList.as_view('admin.users_list')
    )