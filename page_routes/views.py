
from django.shortcuts import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from product.models import Product, Collection, Category
from .models import PageRoute


class ResolvePageRouteView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, slug):
        route = get_object_or_404(
            PageRoute,
            slug=slug,
            is_active=True,
        )

        return Response({
            "slug": route.slug,
            "page_type": route.page_type,
            "object_id": route.object_id,
            "content": route.content,
        })


class RouteCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, slug):
        if Product.objects.filter(slug=slug).first():
            return Response({'route': 'product'}, status=200)
        if Category.objects.filter(slug=slug).first():
            return Response({'route': 'category'}, status=200)
        if Collection.objects.filter(slug=slug).first():
            return Response({'route': 'collection'}, status=200)
        return Response({'route': 'No route'}, status=200)
