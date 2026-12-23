from flask_wtf import FlaskForm
from wtforms import PasswordField, StringField, BooleanField, SelectField, FileField, SubmitField
from wtforms.validators import DataRequired, Email, Length, EqualTo

class ProfileForm(FlaskForm):
    """ username = StringField('Логин', validators=[
        DataRequired(message='Это поле обязательное'),
        Length(min=4, max=50, message='Длина логина от 4 до 50 символов')
    ])
    email = StringField('Email', validators=[
        DataRequired(message='Введите email'),
        Email(message='Неверный формат email')
    ]) """
    firstname = StringField('Имя', validators=[DataRequired()])
    middlename = StringField('Отчество')
    surname = StringField('Фамилия', validators=[DataRequired()])
    is_monk = BooleanField('Монах')
    church_rank = SelectField('Церковный сан', choices=[], default='')
    avatar = FileField('Аватар')
    submit = SubmitField('Сохранить')


class PasswordForm(FlaskForm):
    password = PasswordField('Новый пароль', validators=[
        DataRequired(message='Введите пароль'),
        Length(min=8, message='Пароль должен быть не короче 8 символов')
    ])
    confirm_password = PasswordField('Подтвердите пароль', validators=[
        DataRequired(message='Подтвердите пароль'),
        EqualTo('password', message='Пароли должны совпадать')
    ])
    submit = SubmitField('Сменить пароль')

class OwnPasswordForm(PasswordForm):
    current_password = PasswordField('Текущий пароль', validators=[
        DataRequired(message='Введите текущий пароль')
    ])
