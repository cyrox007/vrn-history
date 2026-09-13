from flask import jsonify
from flask.views import MethodView


class ArticleAutosaveView(MethodView):
    def post(self):
        return jsonify({"saved": False}), 501
