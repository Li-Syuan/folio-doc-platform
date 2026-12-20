#!/bin/sh
set -eu
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py seed_demo
python manage.py seed_forms
exec python -m scripts.serve_release web
