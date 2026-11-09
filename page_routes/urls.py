from django.urls import path
from .views import ResolvePageRouteView, RouteCheckView

urlpatterns = [
    path("<slug:slug>/", RouteCheckView.as_view()),
]