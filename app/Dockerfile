# The app. bin/elevator-reconcile builds it here, and rebuilds it from scratch
# daily for the newest Python and Django; see docs/app.md.
FROM docker.io/library/python:3-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt && useradd --uid 1002 --create-home app
WORKDIR /app
COPY . .
RUN DJANGO_SECRET_KEY=build python manage.py collectstatic --noinput -v0
USER app
EXPOSE 8000
# Migrations run on every start, so a new version brings its own changes.
CMD ["sh", "-c", "python manage.py migrate --noinput -v0 && exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 2 --access-logfile -"]
