"""Imports jobs.toml (the machine's old list of jobs and grants) into the
app, once. Reads it from standard input:

    sudo cat /srv/elevator/jobs.toml | sudo docker exec -i app python manage.py import_jobs
"""
import sys
import tomllib

from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import Grant, Job, LogEntry


class Command(BaseCommand):
    help = "Import jobs.toml from standard input."
    stealth_options = ("stdin",)

    def handle(self, *args, **options):
        jobs = tomllib.loads((options.get("stdin") or sys.stdin).read())
        with transaction.atomic():
            for name, spec in jobs.items():
                job, made = Job.objects.get_or_create(name=name, defaults={"actor": "import"})
                for target in spec.get("network", []):
                    if target == "gitea" or job.grants.filter(action="reach", target=target).exists():
                        continue
                    Grant.objects.create(job=job, action="reach", target=target, actor="import")
                LogEntry.objects.create(event="job.imported", actor="import",
                                        details={"job": name, "network": spec.get("network", [])})
                self.stdout.write(f"{'added' if made else 'kept'} {name}: {', '.join(spec.get('network', [])) or 'gitea only'}")
