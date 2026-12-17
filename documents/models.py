import uuid
from django.db import models
from django.conf import settings
from django.utils import timezone


def retention_date():
    today = timezone.localdate()
    try:
        return today.replace(year=today.year + 20)
    except ValueError:
        return today.replace(year=today.year + 20, day=28)


class Document(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=180)
    department = models.ForeignKey("auth.Group", on_delete=models.PROTECT)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    classification = models.CharField(max_length=20, default="內部")
    expires_at = models.DateTimeField(null=True, blank=True)
    archived = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    office_key = models.UUIDField(default=uuid.uuid4)
    office_users = models.JSONField(default=list, blank=True)
    office_editors = models.JSONField(default=list, blank=True)
    office_busy = models.BooleanField(default=False)
    office_opened_at = models.DateTimeField(null=True, blank=True)
    office_saved_at = models.DateTimeField(null=True, blank=True)
    office_error = models.CharField(max_length=240, blank=True)
    retention_until = models.DateField(default=retention_date, null=True, blank=True)
    legal_hold = models.BooleanField(default=False)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title


class Version(models.Model):
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="versions"
    )
    number = models.PositiveIntegerField()
    file = models.FileField(upload_to="versions/%Y/%m/")
    filename = models.CharField(max_length=255)
    text = models.TextField(blank=True)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "number"], name="unique_document_version"
            )
        ]


class Grant(models.Model):
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="grants"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    edit = models.BooleanField(default=False)
    download = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["document", "user"], name="unique_document_grant"
            )
        ]


class Audit(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True
    )
    document = models.ForeignKey(Document, on_delete=models.SET_NULL, null=True)
    action = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Review(models.Model):
    active_key = models.CharField(max_length=36, unique=True, null=True, editable=False)
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="reviews"
    )
    version = models.ForeignKey(Version, on_delete=models.PROTECT)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="submitted_reviews",
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assigned_reviews",
    )
    status = models.CharField(
        max_length=12,
        default="pending",
        choices=[
            (s, label)
            for s, label in [
                ("pending", "待審核"),
                ("approved", "已核准"),
                ("rejected", "已退回"),
                ("cancelled", "已撤回"),
            ]
        ],
    )
    note = models.TextField(blank=True)
    decision_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        self.active_key = str(self.document_id) if self.status == "pending" else None
        super().save(*args, **kwargs)


class Draft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=180)
    filename = models.CharField(max_length=255)
    file = models.FileField(upload_to="drafts/%Y/%m/")
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]


class FileDeletion(models.Model):
    name = models.CharField(max_length=500, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class MaintenancePolicy(models.Model):
    # A singleton; operational settings are intentionally not restored from backups.
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    backup_enabled = models.BooleanField(default=True)
    backup_hours = models.PositiveIntegerField(default=24)
    backup_keep = models.PositiveIntegerField(default=7)
    cleanup_enabled = models.BooleanField(default=True)
    draft_days = models.PositiveIntegerField(default=7)
    next_backup_at = models.DateTimeField(default=timezone.now)
    next_cleanup_at = models.DateTimeField(default=timezone.now)


class MaintenanceJob(models.Model):
    kind = models.CharField(
        max_length=12,
        choices=[("backup", "備份"), ("cleanup", "清理草稿"), ("restore", "還原備份")],
    )
    status = models.CharField(max_length=12, default="pending")
    requested_by = models.CharField(max_length=150, default="scheduler")
    backup_name = models.CharField(max_length=150, blank=True)
    result = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-created_at"]


class BackupArchive(models.Model):
    backup_name = models.CharField(max_length=150, unique=True)
    sha256 = models.CharField(max_length=64)
    keep_until = models.DateField(null=True)
    reason = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
