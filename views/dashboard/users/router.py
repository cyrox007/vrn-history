from flask import Flask
from views.dashboard.users import views

from setting import config

def install(app: Flask):
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/users',
        view_func=views.DashboardUserList.as_view('admin.users_list')
    )
    
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/users/create',
        view_func=views.DashboardUserCreate.as_view('admin.user_create'),
        methods=['GET', 'POST']
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/user/<int:user_id>/account',
        view_func=views.DashboardUserAccount.as_view('admin.user_account'),
        methods=['POST']
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/user/<int:user_id>/edit',
        view_func=views.DashboardUserEdit.as_view('admin.user_edit')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/user/<int:user_id>/change-password',
        view_func=views.DashboardUserChangePassword.as_view('admin.user_change_password'),
        methods=['POST']
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/user/<int:user_id>/delete',
        view_func=views.DashboardUserDelete.as_view('admin.user_delete'),
        methods=['POST']
    )