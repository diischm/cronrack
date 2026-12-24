from django.urls import path

from rules import views

urlpatterns = [
    path("hosts/<int:host_id>/hide/", views.host_hide, name="host-hide"),
    path("clusters/<int:cluster_id>/hide/", views.cluster_hide, name="cluster-hide"),
    path("hidden/<int:suppression_id>/show/", views.suppression_show, name="suppression-show"),
]
