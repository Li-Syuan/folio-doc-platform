import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class ControlRevision(models.Model):
    scope = models.CharField(max_length=20)
    number = models.PositiveIntegerField()
    payload = models.JSONField(default=dict)
    actor = models.CharField(max_length=150)
    reason = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["scope", "number"], name="control_revision_no"
            ),
        )


class Departure(models.Model):
    former = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    successor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="successions"
    )
    actor = models.CharField(max_length=150)
    report = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class AgentRequest(models.Model):
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    path = models.CharField(max_length=140)
    summary = models.CharField(max_length=200)
    suite = models.CharField(max_length=25)
    baseline = models.CharField(max_length=64)
    patch = models.TextField(blank=True)
    change = models.JSONField(default=dict)
    tested = models.CharField(max_length=64, blank=True)
    run_id = models.CharField(max_length=32, blank=True)
    state = models.CharField(max_length=20, default="queued", db_index=True)
    result = models.CharField(max_length=200, blank=True)
    reviewer = models.CharField(max_length=150, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ReleaseState(models.Model):
    # Local execution state. Never activate executable code from a restored backup.
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    active = models.JSONField(default=dict)
    previous = models.JSONField(default=dict)
    fallback = models.JSONField(default=dict)
    phase = models.CharField(max_length=20, default="stable")
    token = models.CharField(max_length=32, default="base")
    deadline = models.DateTimeField(null=True)
    web_ack = models.CharField(max_length=32, blank=True)
    scheduler_ack = models.CharField(max_length=32, blank=True)
    message = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class FormTemplate(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=180)
    version = models.PositiveIntegerField(default=1)
    definition = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class DxlImport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.FileField(upload_to="dxl/%Y/%m/")
    sha256 = models.CharField(max_length=64, unique=True)
    report = models.JSONField(default=dict)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class FormRecord(models.Model):
    document = models.OneToOneField(
        "documents.Document",
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="form_record",
    )
    template = models.ForeignKey(FormTemplate, on_delete=models.PROTECT)
    definition = models.JSONField(default=dict)
    status = models.CharField(max_length=12, default="draft")
    source_import = models.ForeignKey(DxlImport, null=True, on_delete=models.PROTECT)
    source_unid = models.CharField(max_length=32, blank=True, null=True, unique=True)
    source_items = models.JSONField(default=dict)


class FormCell(models.Model):
    record = models.ForeignKey(
        FormRecord, on_delete=models.CASCADE, related_name="cells"
    )
    key = models.CharField(max_length=64)
    value = models.TextField(blank=True)
    revision = models.PositiveIntegerField(default=0)
    editors = models.JSONField(default=list)
    lock_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    lock_session = models.CharField(max_length=40, blank=True)
    lock_client = models.CharField(max_length=36, blank=True)
    lock_token = models.UUIDField(null=True)
    lock_until = models.DateTimeField(null=True)
    last_activity = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["record", "key"], name="one_cell_per_record"
            )
        ]


class FormApproval(models.Model):
    record = models.ForeignKey(
        FormRecord, on_delete=models.CASCADE, related_name="approvals"
    )
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    position = models.PositiveIntegerField()
    status = models.CharField(max_length=12, default="pending")
    revision = models.PositiveIntegerField(null=True)
    decided_at = models.DateTimeField(null=True)
    stage = models.PositiveIntegerField(default=0)
    stage_name = models.CharField(max_length=80, blank=True)
    acted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, related_name="+", on_delete=models.PROTECT
    )
    due_at = models.DateTimeField(null=True)
    remind_at = models.DateTimeField(null=True, db_index=True)
    reminders = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["record", "position"], name="one_approval_position"
            )
        ]


class Delegation(models.Model):
    principal = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT
    )
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT
    )
    starts = models.DateTimeField()
    ends = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    template_name = models.CharField(max_length=180, blank=True)


class FormEvent(models.Model):
    record = models.ForeignKey(
        FormRecord, on_delete=models.CASCADE, related_name="events"
    )
    actor = models.CharField(max_length=150)
    action = models.CharField(max_length=40)
    revision = models.PositiveIntegerField()
    detail = models.JSONField(default=dict)
    previous_hash = models.CharField(max_length=64, blank=True)
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class Attachment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(
        FormRecord, on_delete=models.CASCADE, related_name="attachments"
    )
    original = models.FileField(upload_to="form_attachments/originals/")
    filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
