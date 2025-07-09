from flask_wtf import FlaskForm
from wtforms import FileField, StringField, TextAreaField, SelectField
from wtforms.validators import DataRequired, Optional

def coerce_category(value):
    if value is None or value == '':
        return None
    return int(value)

class ArticleForm(FlaskForm):
    title = StringField('Заголовок', validators=[DataRequired()])
    content = TextAreaField('Текст статьи', validators=[DataRequired()])
    slug = StringField('Slug (URL)', validators=[DataRequired()])
    preview = FileField('Превью статьи')
    category = SelectField('Категория', coerce=lambda v: None if v is None or v == '' else int(v))
    tags = StringField('Теги', validators=[Optional()])