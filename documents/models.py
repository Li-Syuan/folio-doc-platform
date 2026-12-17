import uuid
from django.db import models
from django.conf import settings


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
