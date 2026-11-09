
from django.db import models
from django.core.exceptions import ValidationError
from django.utils.text import slugify


class PageRoute(models.Model):
    class PageType(models.TextChoices):
        CATEGORY = "category", "Category"
        PRODUCT = "product", "Product"
        COLLECTION = "collection", "Collection"
        CAMPAIGN = "campaign", "Campaign"

    slug = models.SlugField(
        max_length=200,
        unique=True,
        db_index=True,
    )

    page_type = models.CharField(
        max_length=20,
        choices=PageType.choices,
    )

    # ID of the related category/product/collection/campaign.
    # We use a generic ID because these types may belong to
    # different Django models.
    object_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    # Campaign title, banner, product IDs, layout settings, etc.
    content = models.JSONField(default=dict, blank=True)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["slug"]

    def clean(self):
        self.slug = slugify(self.slug)

        if not self.slug:
            raise ValidationError({
                "slug": "A valid slug is required."
            })

    def __str__(self):
        return f"{self.slug} ({self.page_type})"
