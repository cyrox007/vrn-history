from flask import Flask
from views.dashboard.users import views

def install(app: Flask):
    app.add_url_rule(
        '/dashboard/users',
        view_func=views.DashboardUserList.as_view('admin.users_list')
    )
    
    app.add_url_rule(
        '/dashboard/user/<int:user_id>/edit',
        view_func=views.DashboardUserEdit.as_view('admin.user_edit')
    )
    app.add_url_rule(
        '/dashboard/user/<int:user_id>/change-password',
        view_func=views.DashboardUserChangePassword.as_view('admin.user_change_password'),
        methods=['POST']
    )
    app.add_url_rule(
        '/dashboard/user/<int:user_id>/delete',
        view_func=views.DashboardUserDelete.as_view('admin.user_delete'),
        methods=['POST']
    )