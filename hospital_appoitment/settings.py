"""Django settings for the eye clinic management system."""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load local development settings when present. Values already exported by the
# shell or deployment platform take precedence over the .env file.
_HOST_ENVIRONMENT = dict(os.environ)
load_dotenv(BASE_DIR / ".env")


def _environment_alias(primary, legacy, *, default=""):
    for environment in (_HOST_ENVIRONMENT, os.environ):
        for name in (primary, legacy):
            value = environment.get(name)
            if value:
                return value
    return default

DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() in {"1", "true", "yes"}
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG:
        from django.core.management.utils import get_random_secret_key

        SECRET_KEY = get_random_secret_key()
    else:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be configured when DEBUG is disabled.")
ALLOWED_HOSTS = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if host.strip()]
TRUSTED_PROXY_IPS = tuple(
    ip.strip() for ip in os.environ.get("DJANGO_TRUSTED_PROXY_IPS", "").split(",") if ip.strip()
)

# The corrected spelling takes precedence; keep the older project spelling as
# a fallback for deployments that already exported it.
ARKESEL_API_KEY = _environment_alias("ARKESEL_API_KEY", "ARKESSEL_API_KEY")
ARKESEL_SENDER_ID = _environment_alias("ARKESEL_SENDER_ID", "ARKESSEL_SENDER_ID", default="EyeClinic")
ARKESSEL_API_KEY = ARKESEL_API_KEY
ARKESSEL_SENDER_ID = ARKESEL_SENDER_ID
ARKESEL_WEBHOOK_SECRET = os.environ.get("ARKESEL_WEBHOOK_SECRET", "")
ARKESEL_DELIVERY_CALLBACK_URL = os.environ.get("ARKESEL_DELIVERY_CALLBACK_URL", "")
SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "arkesel")

TAILWIND_APP_NAME = "theme"
AUTH_USER_MODEL = "accounts.CustomUser"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "dashboard:home"
LOGOUT_URL = "/accounts/logout/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "tailwind",
    "theme",
    "public_site",
    "clinic",
    "patients",
    "dashboard",
    "appointment",
    "visits",
    "clinical",
    "optical",
    "accounts",
]
if DEBUG:
    INSTALLED_APPS += ["django_browser_reload"]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
if DEBUG:
    MIDDLEWARE += ["django_browser_reload.middleware.BrowserReloadMiddleware"]

ROOT_URLCONF = "hospital_appoitment.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [
        BASE_DIR / "accounts" / "templates",
        BASE_DIR / "dashboard" / "templates",
        BASE_DIR / "appointment" / "templates",
        BASE_DIR / "templates",
    ],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "clinic.context_processors.clinic_configuration",
    ]},
}]
WSGI_APPLICATION = "hospital_appoitment.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": os.environ.get("DB_ENGINE", "django.db.backends.sqlite3"),
        "NAME": os.environ.get("DB_NAME", str(BASE_DIR / "db.sqlite3")),
        "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", ""),
        "PORT": os.environ.get("DB_PORT", ""),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Accra"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", str(not DEBUG)).lower() in {"1", "true", "yes"}
SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "31536000" if not DEBUG else "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", "False").lower() in {"1", "true", "yes"}
SECURE_HSTS_PRELOAD = os.environ.get("DJANGO_SECURE_HSTS_PRELOAD", "False").lower() in {"1", "true", "yes"}
X_FRAME_OPTIONS = "DENY"
