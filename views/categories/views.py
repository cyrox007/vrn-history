from flask.views import MethodView

from components.decorators.auth import login_required

class DashboardCategoriesList(MethodView):
    @login_required
    def get(self):
        return