"""Sign-up and log-in forms (account rules in docs/CONTRACT.md section 8).

Error messages go through t() when a form is validated, never at import.
"""

import re

from email_validator import EmailNotValidError, validate_email
from flask import request
from flask_wtf import FlaskForm
from sqlalchemy import func, or_, select
from werkzeug.security import check_password_hash, generate_password_hash
from wtforms import BooleanField, PasswordField, StringField, ValidationError

from . import db
from .i18n import t
from .models import User
from .services.moderation import is_blocked

USERNAME_RE = re.compile(r"[A-Za-z0-9_]{3,20}")
# Checked when no account matches, so a wrong username takes as long as a wrong password.
DUMMY_HASH = generate_password_hash("tapfire-no-such-user", method="scrypt")


def strip(value):
    # PostgreSQL refuses a NUL character, even in a search.
    return value.replace("\0", "").strip() if value else value


class AccountForm(FlaskForm):
    class Meta(FlaskForm.Meta):
        def wrap_formdata(self, form, formdata):
            """Read form fields only. Flask-WTF would also take JSON, where a field can be a
            number or a list."""
            return request.form or None


class SignupForm(AccountForm):
    username = StringField(filters=[strip])
    email = StringField(filters=[strip])
    password = PasswordField()

    def validate_username(self, field):
        name = field.data or ""
        if not USERNAME_RE.fullmatch(name):
            raise ValidationError(t("auth.error.username_format"))
        if is_blocked(name):
            raise ValidationError(t("auth.error.username_blocked"))
        if db.session.scalar(select(User.id).where(func.lower(User.username) == name.lower())):
            raise ValidationError(t("auth.error.username_taken"))

    def validate_email(self, field):
        try:
            field.data = validate_email(field.data or "", check_deliverability=False).normalized
        except EmailNotValidError:
            raise ValidationError(t("auth.error.email_invalid")) from None
        field.data = field.data.lower()
        if db.session.scalar(select(User.id).where(User.email == field.data)):
            raise ValidationError(t("auth.error.email_taken"))

    def validate_password(self, field):
        password = field.data or ""
        if not 8 <= len(password) <= 128:
            raise ValidationError(t("auth.error.password_length"))
        others = {(self.username.data or "").casefold(), (self.email.data or "").casefold()}
        if password.casefold() in others:
            raise ValidationError(t("auth.error.password_same"))


class LoginForm(AccountForm):
    login = StringField(filters=[strip])  # username or email
    password = PasswordField()
    remember = BooleanField()

    user = None  # set by a successful validate()

    def validate(self, extra_validators=None):
        if not super().validate(extra_validators):
            return False
        login = (self.login.data or "").lower()
        user = db.session.scalar(
            select(User).where(or_(func.lower(User.username) == login, User.email == login))
        )
        if user is None:
            check_password_hash(DUMMY_HASH, self.password.data or "")
        if user is None or not user.check_password(self.password.data or ""):
            self.form_errors.append(t("auth.error.login_failed"))
            return False
        self.user = user
        return True
