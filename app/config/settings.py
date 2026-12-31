"""Settings for the app. Everything private comes from the environment, which
compose fills from /opt/elevator/.env."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG") == "1"
# elevator.lan for the home network, the workers' gateway for the API, and
# app for Gitea's webhooks inside Docker's network.
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "elevator.lan,10.77.0.1,app,localhost,127.0.0.1").split(",")
CSRF_TRUSTED_ORIGINS = [f"http://{host}" for host in ALLOWED_HOSTS]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DJANGO_DB", BASE_DIR / "db.sqlite3"),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
# The machine's time zone, which bin/elevator-reconcile keeps in .env as TZ.
TIME_ZONE = os.environ.get("TZ", "UTC")
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "static"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "/admin/login/"

# SHA-256 hashes of each job's token, written by bin/elevator-grants. A job
# signs in to the API with its token as a bearer token.
JOB_TOKENS = os.environ.get("DJANGO_JOB_TOKENS", "/data/job-tokens.json")
# The most a report may hold.
MAX_REPORT_BYTES = 1_000_000

# Grants, shared with bin/elevator-grants on the machine (core/grants.py): the
# app writes jobs.json, and reads the network grant names.
JOBS_EXPORT = os.environ.get("DJANGO_JOBS_EXPORT", "/data/jobs.json")
NETWORK_NAMES = os.environ.get("DJANGO_NETWORK_NAMES", "/data/network-names.json")

# The job whose runner runs tasks (core/tasks.py).
TASK_WORKER = os.environ.get("DJANGO_TASK_WORKER", "worker")

# The app's own Gitea account, which merges (core/giteaapi.py).
GITEA_URL = os.environ.get("GITEA_URL", "http://gitea:3000")
GITEA_APP_TOKEN = os.environ.get("GITEA_APP_TOKEN", "")

# Gitea signs its webhooks with this; see core/gitea.py.
GITEA_WEBHOOK_SECRET = os.environ.get("GITEA_WEBHOOK_SECRET", "")
MAX_WEBHOOK_BYTES = 5_000_000
