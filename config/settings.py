import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = os.environ.get(
    "ALLOWED_HOSTS", "localhost,127.0.0.1,web,testserver"
).split(",")
CSRF_TRUSTED_ORIGINS = [
    s for s in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if s
]
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "documents",
    "workflows",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "documents.maintenance_lock.WorkspaceMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "workflows.governance.navigation",
            ]
        },
    }
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "data/db.sqlite3",
        # Serialize writers before reading a job to avoid SQLite lock upgrades
        # racing with the independent deployment monitor.
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
    }
}
if os.getenv("POSTGRES_HOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "folio"),
            "USER": "folio",
            "PASSWORD": os.environ["POSTGRES_PASSWORD"],
            "HOST": os.environ["POSTGRES_HOST"],
        }
    }
if os.environ.get("DB_VENDOR") == "oracle":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.oracle",
            "NAME": os.environ.get("ORACLE_DSN", "oracle:1521/FREEPDB1"),
            "USER": os.environ.get("ORACLE_USER", "folio"),
            "PASSWORD": os.environ["ORACLE_APP_PASSWORD"],
            "TEST": {
                "USER": os.environ.get("ORACLE_TEST_USER", "test_folio"),
                "PASSWORD": os.environ.get(
                    "ORACLE_TEST_PASSWORD", "test-only-Oracle-123"
                ),
            },
        }
    }
if os.environ.get("TRUST_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
LANGUAGE_CODE = "zh-hant"
TIME_ZONE = "Asia/Taipei"
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "data/files"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
DATA_UPLOAD_MAX_MEMORY_SIZE = 30 * 1024 * 1024
OFFICE_SECRET = os.environ.get("ONLYOFFICE_JWT_SECRET", "")
OFFICE_PUBLIC = os.environ.get("ONLYOFFICE_PUBLIC_URL", "http://localhost:8082")
OFFICE_INTERNAL = os.environ.get("ONLYOFFICE_INTERNAL_URL", "http://onlyoffice")
INTERNAL_URL = os.environ.get("APP_INTERNAL_URL", "http://web:8000")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434")
AI_MODEL = os.environ.get("AI_MODEL", "qwen2.5:1.5b")
MAINTENANCE_ROOT = BASE_DIR / "data/maintenance"
BACKUP_ROOT = Path(os.environ.get("BACKUP_ROOT", str(BASE_DIR / "data/backups")))
PREVIEW_ROOT = MEDIA_ROOT / "form_attachments"
