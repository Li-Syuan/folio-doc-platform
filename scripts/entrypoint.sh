#!/bin/sh
set -eu
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py seed_demo
exec waitress-serve --listen=0.0.0.0:8000 --threads=8 config.wsgi:application
