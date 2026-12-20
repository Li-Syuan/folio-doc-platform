import os

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth
from django.http import HttpResponse
from django.urls import path
from django.views.static import serve

from documents import lifecycle as life
from documents import views as v
from workflows import control, operations
from workflows import views as forms

urlpatterns = [
    path("forms/", forms.index, name="forms"),
    path("forms/delegations/", forms.delegations, name="form-delegations"),
    path("forms/tasks/", forms.tasks, name="form-tasks"),
    path("forms/simulate/", forms.simulate, name="form-simulate"),
    path("forms/templates/new/", forms.template_new, name="form-template"),
    path("forms/templates/<uuid:template_id>/", forms.template_new, name="form-design"),
    path("forms/new/<uuid:template_id>/", forms.create, name="form-create"),
    path("forms/import/", forms.import_dxl, name="dxl-import"),
    path("forms/<uuid:pk>/", forms.detail, name="form-detail"),
    path("forms/<uuid:pk>/state/", forms.state, name="form-state"),
    path("forms/<uuid:pk>/cells/<str:key>/", forms.cell, name="form-cell"),
    path("forms/<uuid:pk>/transition/", forms.transition, name="form-transition"),
    path("forms/<uuid:pk>/drop/", forms.drop, name="form-drop"),
    path("forms/<uuid:pk>/assign/", forms.assign, name="form-assign"),
    path("forms/<uuid:pk>/participants/", forms.participants, name="form-participants"),
    path(
        "forms/<uuid:pk>/attachments/", forms.upload_attachment, name="form-attachment"
    ),
    path("attachments/<uuid:pk>/", forms.attachment, name="attachment-view"),
    path(
        "attachments/<uuid:pk>/pages/<int:number>/", forms.page, name="attachment-page"
    ),
    path("attachments/<uuid:pk>/original/", forms.original_denied),
    path(
        "health/",
        lambda request: HttpResponse(
            "ok",
            headers={"X-Folio-Release": os.environ.get("FOLIO_RELEASE_TOKEN", "base")},
        ),
    ),
    path("admin/control/", control.center, name="control"),
    path("admin/control/patch/<int:pk>/", control.download, name="agent-patch"),
    path("admin/operations/", operations.dashboard, name="operations"),
    path("admin/operations/<uuid:pk>/", operations.intervene, name="ops-action"),
    path("admin/", admin.site.urls),
    path("login/", auth.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("", v.home, name="home"),
    path("upload/", v.upload, name="upload"),
    path("reviews/", life.reviews, name="reviews"),
    path("documents/<uuid:pk>/review/", life.submit_review, name="submit-review"),
    path(
        "documents/<uuid:pk>/review/<int:review_id>/",
        life.decide_review,
        name="decide-review",
    ),
    path("documents/<uuid:pk>/compare/", life.compare, name="compare"),
    path("drafts/", life.drafts, name="drafts"),
    path("drafts/create/", life.create_draft, name="create-draft"),
    path("drafts/<uuid:pk>/", life.draft_detail, name="draft-detail"),
    path("drafts/<uuid:pk>/save/", life.save_draft, name="save-draft"),
    path("drafts/<uuid:pk>/publish/", life.publish_draft, name="publish-draft"),
    path("maintenance/", life.maintenance_page, name="maintenance"),
    path("maintenance/policy/", life.maintenance_policy, name="maintenance-policy"),
    path("maintenance/queue/", life.maintenance_enqueue, name="maintenance-enqueue"),
    path(
        "maintenance/backups/<str:name>/", life.backup_download, name="backup-download"
    ),
    path("documents/<uuid:pk>/", v.detail, name="detail"),
    path("documents/<uuid:pk>/update/", v.update, name="update"),
    path("documents/<uuid:pk>/grant/", v.grant, name="grant"),
    path("documents/<uuid:pk>/download/<int:number>/", v.download, name="download"),
    path("documents/<uuid:pk>/editor/", v.editor, name="editor"),
    path("documents/<uuid:pk>/office/status/", v.office_status, name="office-status"),
    path("documents/<uuid:pk>/office/save/", v.office_save, name="office-save"),
    path("documents/<uuid:pk>/office/drop/", v.office_drop, name="office-drop"),
    path("documents/<uuid:pk>/restore/<int:number>/", v.restore, name="restore"),
    path("audit/", v.audit, name="audit"),
    path("ai/", v.ai, name="ai"),
    path("office/file/<str:ticket>/", v.office_file),
    path("office/callback/<str:ticket>/", v.office_callback),
    path("static/<path:path>", serve, {"document_root": settings.STATIC_ROOT}),
]
