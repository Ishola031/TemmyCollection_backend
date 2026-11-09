from django.contrib import admin
from .models import PageRoute


@admin.register(PageRoute)
class PageRouteAdmin(admin.ModelAdmin):
    list_display = ("slug", "page_type", "object_id", "is_active")
    list_filter = ("page_type", "is_active")
    search_fields = ("slug",)
    prepopulated_fields = {"slug": ("slug",)}