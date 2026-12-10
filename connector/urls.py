from django.urls import path

from connector import api

app_name = "connector"

urlpatterns = [
    path("jobs/claim", api.claim, name="claim"),
    path("jobs/<str:job_id>/begin", api.begin, name="begin"),
    path("jobs/<str:job_id>/result", api.result, name="result"),
    path("snapshot/<str:sheet>", api.snapshot, name="snapshot"),
]
