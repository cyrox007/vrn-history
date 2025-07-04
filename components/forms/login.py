from flask_wtf import FlaskForm
from wtforms import BooleanField, FileField, SelectField, StringField, PasswordField, SubmitField
from wtforms.validators import DataRequired, EqualTo, Length, Email

class LoginForm(FlaskForm):
    username_or_email = StringField('Логин или Email', validators=[DataRequired()])
    password = PasswordField('Пароль', validators=[DataRequired()])
    submit = SubmitField('Войти')

CHURCH_RANK_NON_MONK = [
    ('', 'Выберите сан если он есть'),
    ('reader', 'Чтец'),
    ('subdeacon', 'Иподьякон'),
    ('deacon', 'Диакон'),
    ('protodeacon', 'Протодиакон'),
    ('priest', 'Иерей'),
    ('protopriest', 'Протоиерей'),
]

CHURCH_RANK_MONK = [
    ('monk', 'Монах'),
    ('hierodeacon', 'Иеродиакон'),
    ('archideacon', 'Архидиакон'),
    ('hieromonk', 'Иеромонах'),
    ('abbot', 'Игумен'),
    ('archimandrite', 'Архимандрит'),
    ('bishop', 'Епископ'),
    ('archbishop', 'Архиепископ'),
    ('metropolitan', 'Митрополит')
]

class RegistrationForm(FlaskForm):
    username = StringField('Логин', validators=[
        DataRequired(message='Это поле обязательное'),
        Length(min=4, max=50, message='Длина логина от 4 до 50 символов')
    ])

    email = StringField('Email', validators=[
        DataRequired(message='Введите email'),
        Email(message='Неверный формат email')
    ])

    password = PasswordField('Пароль', validators=[
        DataRequired(message='Введите пароль'),
        Length(min=8, message='Пароль должен быть не короче 8 символов')
    ])

    confirm_password = PasswordField('Подтвердите пароль', validators=[
        DataRequired(message='Подтвердите пароль'),
        EqualTo('password', message='Пароли должны совпадать')
    ])

    firstname = StringField('Имя', validators=[DataRequired()])
    middlename = StringField('Отчество')
    surname = StringField('Фамилия', validators=[DataRequired()])

    is_monk = BooleanField('Монах')

    church_rank = SelectField('Церковный сан', choices=[], default='')

    avatar = FileField('Аватар')

    submit = SubmitField('Зарегистрироваться')