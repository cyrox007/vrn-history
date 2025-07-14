from flask_wtf import FlaskForm
from wtforms import FileField, StringField, SubmitField, TextAreaField, SelectField
from wtforms.validators import DataRequired, Optional

def coerce_empty_string_to_none(value):
    return None if value == "" else int(value)

class CategoryForm(FlaskForm):
    name = StringField(
        'Название категории',
        validators=[DataRequired(message="Поле обязательно для заполнения")],
        description="Введите название категории"
    )
    slug = StringField(
        'Слаг (URL)',
        validators=[Optional()],
        description="Необязательное поле. Если не указано — будет сгенерирован автоматически"
    )
    parent_id = SelectField(
        'Родительская категория',
        coerce=coerce_empty_string_to_none,
        choices=[],  # Заполним позже
        validators=[Optional()]
    )
    description = TextAreaField(
        'Описание',
        validators=[Optional()],
        description="Необязательное описание категории"
    )
    submit = SubmitField('Сохранить')