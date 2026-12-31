"""Rewrite jobs.json whenever a job or grant changes, so the machine applies
it at once (bin/elevator-grants, run by a systemd path unit)."""
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .grants import write_export
from .models import Grant, Job


@receiver([post_save, post_delete], sender=Job)
@receiver([post_save, post_delete], sender=Grant)
def export_grants(sender, **kwargs):
    write_export()
