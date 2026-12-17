from django.contrib import admin
from django.contrib.auth import views as auth
from django.urls import path
from django.views.static import serve
from django.conf import settings
from documents import views as v

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", auth.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("", v.home, name="home"),
    path("upload/", v.upload, name="upload"),
    path("documents/<uuid:pk>/", v.detail, name="detail"),
    path("documents/<uuid:pk>/update/", v.update, name="update"),
    path("documents/<uuid:pk>/grant/", v.grant, name="grant"),
    path("documents/<uuid:pk>/download/<int:number>/", v.download, name="download"),
    path("documents/<uuid:pk>/editor/", v.editor, name="editor"),
    path("audit/", v.audit, name="audit"),
    path("ai/", v.ai, name="ai"),
    path("office/file/<str:ticket>/", v.office_file),
    path("office/callback/<str:ticket>/", v.office_callback),
    path("static/<path:path>", serve, {"document_root": settings.STATIC_ROOT}),
]
