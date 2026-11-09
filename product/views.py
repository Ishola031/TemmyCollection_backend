from django.shortcuts import render
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from .models import Category, Collection, SearchKeyword,UserSearch,ProductKeyword,UserProductView,Product, Brand,CategoryAttribute, AttributeOption,Color, Size, ProductLike, Variation, ProductReview, ProductAttributeValue,ProductCollection, ProductSpecification, ProductImage
from .serializers import (CategorySerializer, CollectionSerializer, ProductSerializer, BrandSerializer, ColorSerializers,SizeSerializer, RepulsiveCategoryMiniSerializer,
                          ProductReviewSerializer, UserProductViewSerializer, CategoryMiniSerializer)
from order.models import OrderItem, Cart
from decimal import Decimal, InvalidOperation
from order.serializers import CartItemSerializer
from .paginations import ProductPagination
from django.db.models import Prefetch, Exists, OuterRef, Value , BooleanField,Avg, Q, When,Case,IntegerField, Count, FloatField,Sum,Subquery,Min,Max
from django.db.models.functions import Coalesce
from rest_framework import status
from mptt.utils import get_cached_trees
from django.utils import timezone
from rest_framework.decorators import APIView
from datetime import datetime
from Account.models import Account




# Create your views here.
@api_view(['GET'])
@permission_classes([AllowAny])
def HomePageViewApi(request):
    user = None
    product_viewed = None
    basedOnResearch = None
    keywords =None
    refresh_token = request.COOKIES.get("refresh_token")

    if request.user.is_authenticated:
        user = request.user
        # user = Account.objects.filter(email='sanniishola031@gmail.com').first()
        product_viewed = UserProductView.objects.select_related('user').filter(user=user).order_by('-created_at')[:7]
        keywords = UserSearch.objects.filter(user=user).first()

        condition = Q()
        if keywords:
            condition |= Q(name__icontains=keywords.keyword) | Q(description__icontains=keywords.keyword) | Q(brand__name__icontains=keywords.keyword) | Q(category__name__icontains=keywords.keyword)       
            basedOnResearch = Product.objects.prefetch_related('orderitems').filter(
                condition
            ).distinct()[:7]

    elif refresh_token:
        return Response(
            {"message": "unauthorized"},
            status=401
        )
    

    lovedByCustomers = Product.objects.prefetch_related('productLikes', 'reviews').annotate(
        ratings=Avg("reviews__rating", filter=Q(reviews__is_approved=True) & Q(reviews__rating__gte=4))
    ).order_by('-ratings')[:12]
    
    

    if request.user.is_authenticated:
        if keywords:
            return Response({
                'recently_viewed': {
                    'slug': '/dashboard',
                    'data': UserProductViewSerializer(product_viewed, many=True, context={'request':request}).data,
                },
                'basedOnResearch': {
                    'slug': f'catelog/?q={keywords.keyword}',
                    'data': ProductSerializer(basedOnResearch, many=True, context={'request':request}).data,
                },
                'lovedByCustomers': {
                    'data': ProductSerializer(lovedByCustomers, many=True, context={'request':request}).data, 
                },

            },status=200)
        else:
            return Response({
                'recently_viewed': {
                    'slug': 'dashboard',
                    'data': UserProductViewSerializer(product_viewed, many=True, context={'request':request}).data,
                },
                'lovedByCustomers': {
                    'data': ProductSerializer(lovedByCustomers, many=True, context={'request':request}).data, 
                },

            },status=200)
    else:
        return Response({
            'lovedByCustomers': {
                'data': ProductSerializer(lovedByCustomers, many=True, context={'request':request}).data, 
            },

        },status=200)


@api_view(['GET'])
@permission_classes([AllowAny])
def CategoryViewApi(request):
    # Subquery: Check if any product exists in this category or its descendants
    has_products_subquery = Product.objects.filter(
        category__tree_id=OuterRef('tree_id'),
        category__lft__gte=OuterRef('lft'),
        category__rght__lte=OuterRef('rght')
    )

    # 1 SINGLE SQL QUERY
    active_categories = Category.objects.annotate(
        has_products=Exists(has_products_subquery)
    ).filter(
        has_products=True
    ).order_by('tree_id', 'lft')

    # Build the tree in Python memory (0 SQL queries)
    category_tree = get_cached_trees(active_categories)

    # Serialize cached tree
    serializer = RepulsiveCategoryMiniSerializer(category_tree, many=True)
    return Response(serializer.data, status=status.HTTP_200_OK)

@api_view(['GET'])
@permission_classes([AllowAny])
def CollectionViewApi(request):
    # 1. Define reusable prefetched queryset for nested products
    if request.user.is_authenticated:
        user_likes= ProductLike.objects.filter(user=request.user, product=OuterRef('pk'))
        optimized_products_qs = Product.objects.select_related('category__parent').annotate(is_Liked=Exists(user_likes)).prefetch_related(
            Prefetch('variations',
                queryset=Variation.objects.select_related('color', 'size').filter(is_active=True)
            )
        )
    else:
        optimized_products_qs = Product.objects.select_related('category__parent').annotate(is_Liked= Value(False, output_field=BooleanField())).prefetch_related(
            Prefetch('variations',
                queryset=Variation.objects.select_related('color', 'size').filter(is_active=True)
            )
        )
    # 2. Reusable base queryset for Collection with optimized product chain
    base_queryset = Collection.objects.prefetch_related(
        Prefetch('product', queryset=optimized_products_qs)
    )
    slug = request.GET.get('slug')

    if slug:
        # Use .first() on the pre-optimized queryset
        collection = base_queryset.filter(slug=slug).first()
        if not collection:
            return Response({'detail': 'Collection not found'}, status=404)
        print(collection)
        serializer = CollectionSerializer(collection)
        return Response(serializer.data)

    else:
        # Filter collections that have products, order them, and paginate
        collections = (
            base_queryset.filter(product__isnull=False).distinct().order_by('-created_at')
        )

        paginator = ProductPagination()
        page = paginator.paginate_queryset(collections, request)
        serializer = CollectionSerializer(page, many=True, context={'request':request})
        return paginator.get_paginated_response(serializer.data)


@api_view(["GET"])
@permission_classes([AllowAny])
def ProductViewApi(request):
    slug = request.GET.get("slug")
    productPurchase = False
    refresh_token = request.COOKIES.get("refresh_token")

    if not slug:
        return Response(
            {"error": "No Slug"},
            status=400
        )

    # --------------------------------------------------
    # PRODUCT
    # --------------------------------------------------
    if request.user.is_authenticated:
        is_liked = ProductLike.objects.filter(
            user=request.user,
            product=OuterRef("pk")
        )

        product = (
            Product.objects
            .select_related("brand", "category")
            .annotate(
                is_Liked=Exists(is_liked)
            )
            .filter(slug=slug)
            .first()
        )

    elif refresh_token:
        return Response(
            {"message": "unauthorized"},
            status=401
        )

    else:
        product = (
            Product.objects
            .select_related("brand", "category")
            .annotate(
                is_Liked=Value(
                    False,
                    output_field=BooleanField()
                )
            )
            .filter(slug=slug)
            .first()
        )

    if not product:
        return Response(
            {"error": "Product not found"},
            status=404
        )

    serializer = ProductSerializer(product ,context={'request':request})

    # --------------------------------------------------
    # CHECK IF USER PURCHASED PRODUCT
    # --------------------------------------------------

    if request.user.is_authenticated:
        order_item = (
            OrderItem.objects
            .select_related(
                "order__user",
                "order__shipping_address",
                "order__payment",
                "product",
                "variation",
            )
            .filter(
                order__user=request.user,
                product=product.id
            )
            .first()
        )

        if order_item:
            payment_status = order_item.order.payment.status

            if payment_status == "successful":
                productPurchase = True

    # --------------------------------------------------
    # RELATED PRODUCTS
    # --------------------------------------------------

    related_products = (
        Product.objects
        .select_related("brand", "category")
        .filter(category=product.category)
        .exclude(id=product.id)[:15]
    )

    related_products_serializer = ProductSerializer(
        related_products,
        many=True,
        context={'request':request}
    )

    # --------------------------------------------------
    # RECENT PRODUCTS VIEWED
    # --------------------------------------------------
    if request.user.is_authenticated:
        user_has_review = ProductReview.objects.filter(product_id=product.id, user=request.user).exists()
        recent_product_viewed = (
            UserProductView.objects
            .filter(user=request.user)
            .exclude(product=product)
            .select_related("product")
            .order_by("-created_at")[:15]
        )

        recent_product_viewed_serializer = UserProductViewSerializer(
            recent_product_viewed,
            many=True,
            context={'request':request}
        )

        return Response({
            "product": serializer.data,
            'user_has_review': user_has_review,
            "productPurchase": productPurchase,
            "relatedProduct": related_products_serializer.data,
            "recentProductViewed": recent_product_viewed_serializer.data,
        })

    return Response({
        "product": serializer.data,
        "productPurchase": productPurchase,
        "relatedProduct": related_products_serializer.data,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def ProductLikeApi(request):
    user=request.user
    productSlug = request.data.get('params',{}).get('productSlug')
    print(request.data)
    print(productSlug)
    product = Product.objects.filter(slug=productSlug).first()
    if not product:
        return Response({'error': 'Product not found'}, status=404)
    
    productLike = ProductLike.objects.filter(user=user, product=product).first()
    
    if productLike:
        productLike.delete()
        liked='delete'
    else:
        like = ProductLike.objects.create(
            product=product, user=user
        )
        liked=True

    return Response({'Liked': liked}, status=200)

from django.db.models import Avg
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework import status



@api_view(['POST'])
@permission_classes([IsAuthenticated])
def AddUserReviewAPi(request):
    data = request.data.get('params', request.data)
    user = request.user
    print(data)

    order_item = (
        OrderItem.objects
        .select_related('order__payment', 'product')
        .filter(
            order__user=user,
            product_id=data.get('product')
        )
        .first()
    )

    if not order_item:
        return Response(
            {'error': 'No product purchase found'},
            status=status.HTTP_404_NOT_FOUND
        )

    payment = getattr(order_item.order, 'payment', None)

    if not payment or payment.status != 'successful':
        return Response(
            {'error': 'Product has not been purchased successfully'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # One review is allowed per order item.
    if ProductReview.objects.filter(orderItem=order_item).exists():
        return Response(
            {'error': 'You have already reviewed this purchase. Edit your existing review.'},
            status=status.HTTP_409_CONFLICT
        )

    review_data = {
        'rating': data.get('rating'),
        'comment': data.get('comment'),
    }

    serializer = ProductReviewSerializer(data=review_data, partial=True)

    if serializer.is_valid():
        serializer.save(
            user=user,
            orderItem=order_item,
            product=order_item.product,
            is_verified_purchase=True
        )

        return Response(serializer.data, status=status.HTTP_201_CREATED)

    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET'])
@permission_classes([AllowAny])
def ProductReviewAPi(request):
    product_id = request.GET.get('p')

    if not product_id:
        return Response(
            {'error': 'Product ID is required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    reviews = (
        ProductReview.objects.select_related('product', 'user', 'orderItem')
        .filter(product_id=product_id, is_approved=True)
        .annotate(
            is_mine=Case(
                When(user=request.user, then=Value(0)),
                default=(1),
                output_field=IntegerField()
            )
        )
        .order_by('is_mine','-updated_at')
    )

    star_counts = {
        rating: reviews.filter(rating=rating).count()
        for rating in range(1, 6)
    }

    star = [
        {'star': star_counts[rating], 'id': rating}
        for rating in range(5, 0, -1)
    ]

    overall = reviews.aggregate(overAll=Avg('rating'))['overAll']
    serializer = ProductReviewSerializer(reviews, many=True)

    return Response({
        'data': serializer.data,
        'total_reviews': reviews.count(),
        'star': star,
        'overAll': overall,
    }, status=status.HTTP_200_OK)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def ProductReviewDetailApi(request, pk):
    review = ProductReview.objects.filter(pk=pk).first()
    print(review)
    if not review:
        return Response(
            {'error': 'Review not found'},
            status=status.HTTP_404_NOT_FOUND
        )
    print(review)
    # Only the review owner can edit or delete it.
    if review.user_id != request.user.id:
        return Response(
            {'error': 'You are not allowed to modify this review'},
            status=status.HTTP_403_FORBIDDEN
        )

    if request.method == 'DELETE':
        review.delete()

        return Response(
            {'message': 'Review deleted successfully'},
            status=status.HTTP_200_OK
        )

    data = request.data.get('params', request.data)

    serializer = ProductReviewSerializer(
        review,
        data={
            'rating': data.get('rating', review.rating),
            'comment': data.get('comment', review.comment),
        },
        partial=True
    )

    if serializer.is_valid():
        serializer.save()

        return Response(serializer.data, status=status.HTTP_200_OK)

    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)





@api_view(['GET'])
@permission_classes([IsAuthenticated])
def UserProductViewAPi(request):
    user = request.user
    products = UserProductView.objects.filter(user=user).order_by('-created_at')
    serializer = UserProductViewSerializer(products, many=True, context={'request':request})
    return Response(serializer.data, status=200)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def AddUserProductViewAPi(request):
    user = request.user
    data = request.data.get('params', {})
    print(request.data)
    product =Product.objects.filter(id=data.get('product')).first()
    if not product:
        return Response({'error': 'Product Not Found'}, status=404)

    productviewed = UserProductView.objects.filter(user=user, product=product).first()
    if productviewed:
        serializer = UserProductViewSerializer(productviewed,data={},partial=True)
    else:
        serializer = UserProductViewSerializer(data={},partial=True)
        
    if serializer.is_valid():
        serializer.save(user=user, product=product, created_at=timezone.now())
        return Response(serializer.data)
    return serializer(serializer.errors, status=400)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def RecentViewedAPi(request):
    user= request.user
    product_viewed = UserProductView.objects.select_related('user').filter(user=user).order_by('-created_at')
    serializer = UserProductViewSerializer(product_viewed, many=True, context={'request':request})
    return Response(serializer.data, status=200)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def WishListAPi(request):
    products = Product.objects.select_related('brand', 'category').prefetch_related('variations__color','variations__size').order_by('-created_at')
    is_liked_subquery = ProductLike.objects.filter(
        user=request.user, 
        product=OuterRef('pk')
    )
    products = products.annotate(is_Liked=Exists(is_liked_subquery)).filter(is_Liked=True)
    serializer = ProductSerializer(products, many=True, context={'request':request})
    return Response(serializer.data, status=200)


@api_view(['GET'])
@permission_classes([AllowAny])
def ProductFilterViewApi(request):
    # 1. Parse parameters
    category_slug = request.GET.get('category', None)
    brands = request.GET.getlist('brands')  # getlist defaults to []
    colors = request.GET.getlist('colors')
    sizes = request.GET.getlist('sizes')
    min_price = request.GET.get('minPrice', None)
    max_price = request.GET.get('maxPrice', None)
    refresh_token = request.COOKIES.get('refresh_token')

    # 2. Base QuerySet initialization with optimizations
    products = Product.objects.select_related('brand', 'category').prefetch_related('variations__color','variations__size').order_by('-created_at')

    # 3. Handle Annotation for 'is_Liked'
    if request.user.is_authenticated:
        is_liked_subquery = ProductLike.objects.filter(
            user=request.user, 
            product=OuterRef('pk')
        )
        products = products.annotate(is_Liked=Exists(is_liked_subquery))
    elif refresh_token:
        return Response(
            {"message": "unauthorized"},
            status=401
        )
    else:
        products = products.annotate(is_Liked=Value(False, output_field=BooleanField()))

    # 4. Filter by Category & MPTT Descendants
    if category_slug:
        category_obj = Category.objects.filter(slug=category_slug).first()
        if category_obj:
            category_objs = category_obj.get_descendants(include_self=True)
            products = products.filter(category__in=category_objs)
        else:
            # Category slug was provided but not found
            return Response([], status=status.HTTP_200_OK)

    # 5. Filter by Brands (No extra DB query needed)
    if brands:
        products = products.filter(brand__slug__in=brands)

    # 6. Filter by Colors
    if colors:
        products = products.filter(variations__color__slug__in=colors)

    # 7. Filter by Sizes
    if sizes:
        products = products.filter(variations__size__slug__in=sizes)

    # 8. Filter by Price Range
    if min_price:
        products = products.filter(price__gte=min_price)
    if max_price:
        products = products.filter(price__lte=max_price)

    # 9. Avoid duplicate rows caused by M2M/Reverse Foreign Key joins
    products = products.distinct()

    # 10. Serialize and return response
    serializer = ProductSerializer(products, many=True, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)



@api_view(['GET'])
@permission_classes([AllowAny])
def CategoryFilterViewApi(request):
    slug = request.GET.get('slug')

    if slug:
        category = Category.objects.select_related('parent').filter(
            slug=slug.lower()
        ).first()

        if not category:
            return Response({"error": "Category not found"}, status=404)
        
        fil_category = category.get_descendants(include_self=True)
        subcategories = Category.objects.select_related('parent').filter(
            parent__slug=slug.lower()
        ).order_by('created_at')

        results = []
        for subcategory in subcategories:
            subcategory_descendants = subcategory.get_descendants(include_self=True)
            if Product.objects.filter(category__in=subcategory_descendants).exists():
                results.append(subcategory)
    else:
        fil_category = []
        results = []
        categories = Category.objects.select_related('parent').filter(
            parent__isnull=True
        ).order_by('created_at')

        for category in categories:
            category_descendants = category.get_descendants(include_self=True)
            if Product.objects.filter(category__in= category_descendants).exists():
                results.append(category)
                fil_category.extend(category_descendants)

    brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__category__in=fil_category).distinct()
    sizes = Size.objects.prefetch_related('variations').filter(variations__product__category__in=fil_category).distinct()
    colors = Color.objects.prefetch_related('variations').filter(variations__product__category__in=fil_category).distinct()
    attributes = CategoryAttribute.objects.select_related('category').filter(category__in=fil_category).distinct()
    collections = Collection.objects.select_related('category').filter(category__in=fil_category)[:3]
    if slug:
        serializer = CategorySerializer(category)
        subcategories_serializer = CategorySerializer(
            results,
            many=True
        )
        filter_attributes = []
        for attribute in attributes:
            options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__category__in=fil_category).distinct()
            filter_attributes.append({
                "attribute": attribute.name,
                "options": [option.value for option in options]
            })
        return Response({
        "category": serializer.data,
        "subcategories": subcategories_serializer.data,
        "brands": BrandSerializer(brands, many=True).data,
        "colors": ColorSerializers(colors, many=True).data,
        "sizes": SizeSerializer(sizes, many=True).data,
        "topdeals":"",
        "collections": CollectionSerializer(collections, many=True).data,
        "attributes": filter_attributes,
    })
    else:
        serializer = CategorySerializer(results, many=True)
        return Response({
        "category": serializer.data,
        "brands": BrandSerializer(brands, many=True).data,
        "colors": ColorSerializers(colors, many=True).data,
        "sizes": SizeSerializer(sizes, many=True).data,
    })



class ProductSearchView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):
        print(request.GET)
        query = request.GET.get("q", "").strip()
        urlCategory = request.GET.get("category", None)
        brands = request.GET.getlist('brands')  # getlist defaults to []
        colors = request.GET.getlist('colors')
        sizes = request.GET.getlist('sizes')
        min_price = request.GET.get('minPrice', None)
        max_price = request.GET.get('maxPrice', None)
        sort = request.GET.get('sort', 'recommended')
        inStock = request.GET.get('instock', 'true')
        discount = request.GET.get('discount', 10)
        rating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")

        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        products = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )
        
        fil_category = []
        results = []
        
        if urlCategory:
            category = Category.objects.filter(slug=urlCategory).first()
            parent_category = category.parent
            category_childrens = Category.objects.filter(parent=category)
            for _category in category_childrens:
                category_descendants = _category.get_descendants(include_self=True)
                if products.filter(category__in=category_descendants).exists():
                    results.append(_category)
                    fil_category.extend(category_descendants)
            
            if len(results) > 0:
                fil_category = Category.objects.filter(slug__in=[cat.slug for cat in fil_category]).distinct()
                products = products.filter(category__in=fil_category)
            else:
                if parent_category:
                    parent_subcategories = Category.objects.filter(parent=parent_category)
                    for _category in parent_subcategories:
                        category_descendants = _category.get_descendants(include_self=True)
                        if products.filter(category__in=category_descendants).exists():
                            results.append(_category)
                    products = products.filter(category=category)
                    fil_category = category.get_descendants(include_self=True)
                    print('1--', products.count())
                    
        else:
            if query:
                categories = Category.objects.select_related('parent').filter(
                    name__icontains=query
                ).order_by('created_at')

                for category in categories:
                    category_descendants = category.get_descendants(include_self=True)
                    _category_parent = category.get_root()
                    if products.filter(category__in= category_descendants).exists():
                        results.append(_category_parent)
                        fil_category.extend(category_descendants)
                results = Category.objects.filter(slug__in=[cat.slug for cat in results]).distinct()
        
            else:
                _categories = Category.objects.filter(parent__isnull=True)
                for category in _categories:
                    category_descendants = category.get_descendants(include_self=True)
                    if products.filter(category__in= category_descendants).exists():
                        results.append(category)
                        fil_category.extend(category_descendants)

        
        products = products.prefetch_related('orderitems').filter(
            Q(name__icontains=query) |
            Q(description__icontains=query) |
            Q(brand__name__icontains=query) |
            Q(category__name__icontains=query) |
            Q(category__in=fil_category) |
            Q(tag__name__icontains=query) |
            Q(keywords__keyword__icontains=query),
            is_available=True
        ).distinct()

        print('2--',products.count())


        # Add average rating
        if request.user.is_authenticated:
            is_liked_subquery = ProductLike.objects.filter(
                user=request.user, 
                product=OuterRef('pk')
            )
            products = products.annotate(
                average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                sold=Count('orderitems__quantity'),
                topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                is_Liked=Exists(is_liked_subquery)
            )
        # elif refresh_token:
        #     return Response(
        #         {"message": "unauthorized"},
        #         status=401
        #     )
        else:
            products = products.annotate(
                average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                sold=Coalesce(
                    Sum(
                        "orderitems__quantity",
                        filter=Q(orderitems__order__status__in=[
                            "Successful",
                            "Processing",
                            "Shipped",
                            "At_Pickup_Station",
                            "Ready_for_Pickup",
                            "Collected",
                            "Delivered",
                        ]),
                    ),
                    0,
                ),
                topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                is_Liked=Value(False, output_field=BooleanField())
            )

        

        print('2--',products.count())

        # Calculate search relevance
        if query:
            products = products.annotate(
                search_score=Case(
                    # Exact product name
                    When(name__iexact=query, then=Value(100)),
                    # Product name starts with query
                    When(name__istartswith=query,then=Value(80)),
                    # Product name contains query
                    When(name__icontains=query,then=Value(60)),
                    # Brand matches
                    When(brand__name__icontains=query,then=Value(50)),
                    # Category matches
                    When(category__name__icontains=query,then=Value(40)),
                    # Tag matches
                    When(tag__name__icontains=query,then=Value(30)),
                    # Product keyword matches
                    When(keywords__keyword__icontains=query,then=Value(30)),
                    # Description matches
                    When(description__icontains=query,then=Value(10)),

                    default=Value(5),
                    output_field=IntegerField()
                )
            )

        # Order results
        if query:
            products = products.order_by(
                "-search_score",
                "-average_rating",
                "-review_count",
                "-created_at"
            )
        else:
            products = products.order_by(
                "-average_rating",
                "-review_count",
                "-created_at"
            )

        print('3--',products.count())


        # FILTERS
        if brands:
            products = products.filter(brand__slug__in=brands)
        # 6. Filter by Colors
        if colors:
            products = products.filter(variations__color__slug__in=colors)
        # 7. Filter by Sizes
        if sizes:
            products = products.filter(variations__size__slug__in=sizes)
        # 8. Filter by Price Range
        if min_price:
            products = products.filter(price__gte=min_price)
        if max_price:
            products = products.filter(price__lte=max_price)
        
        print('4--',products.count())
        
        if sort == 'popularity':
            products = products.order_by('-sold','-created_at')
        elif sort == 'newest':
            products = products.order_by('-created_at')
        elif sort == 'price_asc':
            products = products.order_by('price', '-created_at')
        elif sort == 'price_desc':
            products = products.order_by('-price', '-created_at')
        elif sort == 'top_rating':
            products = products.order_by('-topRated', '-created_at')
        elif sort == 'big_discount':
            products = products.order_by('-discount', '-created_at')
        
        print('5--',products.count())
        if inStock == 'true':
            products = products.filter(
                Q(variations__stock__gt=0) | Q(stock__gt=0)
            )
        else:
            products = products.filter(
                Q(variations__stock__lte=0) | Q(stock__lte=0)
            )
        
        print('6--',products.count())
        if discount == '50':
            products = products.filter(discount__gte=50)
        elif discount == '40':
            products = products.filter(discount__gte=40)
        elif discount == '30':
            products = products.filter(discount__gte=30)
        elif discount == '20':
            products = products.filter(discount__gte=20)
        elif discount == '10':
            products = products.filter(discount__gte=10)

        print('7--',products.count())
        if rating == '5':
            products = products.filter(topRated__gte=5.0).order_by('topRated')
        elif rating == '4':
            products = products.filter(topRated__gte=4.0).order_by('topRated')
        elif rating == '3':
            products = products.filter(topRated__gte=3.0).order_by('topRated')
        elif rating == '2':
            products = products.filter(topRated__gte=2.0).order_by('topRated')
        elif rating == '1':
            products = products.filter(topRated__gte=1.0).order_by('topRated')

        print('8--',products.count())
        # for attribute_slug, attribute_value in selected_attributes.items():
        #     attribute = CategoryAttribute.objects.filter(slug=attribute_slug).first()
        #     if attribute is None:
        #         raise

        #     valid_value = AttributeOption.objects.filter(value=attribute_value).first()
        #     if valid_value is None:
        #         raise
            
        #     matching_products_ids= list(
        #         ProductAttributeValue.objects.filter(attribute=attribute, option=valid_value).values_list('product_id', flat=True)
        #     )
        #     products = products.filter(id__in=matching_products_ids).distinct()
        for attribute_slug, attribute_value in selected_attributes.items():
            attribute = CategoryAttribute.objects.filter(
                slug=attribute_slug
            ).first()

            if attribute is None:
                return Response(
                    {"detail": f"Invalid attribute: {attribute_slug}"},
                    status=400,
                )

            valid_value = AttributeOption.objects.filter(
                attribute=attribute,
                value=attribute_value,
            ).first()

            if valid_value is None:
                return Response(
                    {"detail": f"Invalid option for {attribute_slug}"},
                    status=400,
                )

            matching_attribute = ProductAttributeValue.objects.filter(
                product_id=OuterRef("pk"),
                attribute=attribute,
                option=valid_value,
            )

            products = products.filter(
                Exists(matching_attribute)
            )
        
        MinMax = products.aggregate(
            minPrice = Min('price'),
            maxPrice = Max('price')
        )
        
        # categories = set()
        # for product in products:
        #     categories.add(product.category.get_root())

        brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
        sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()
        
        filter_attributes = []
        for attribute in attributes:
            options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__in=products).distinct().select_related('attribute')
            filter_attributes.append({
                "attribute": attribute.name,
                'slug': attribute.slug,
                "options": [{'id':option.id, 'value':option.value} for option in options]
            })
        
        # Save global search keyword
        keyword_obj, created = SearchKeyword.objects.get_or_create(
            keyword=query.lower()
        )

        SearchKeyword.objects.filter(
            id=keyword_obj.id
        ).update(
            search_count=keyword_obj.search_count + 1
        )

        # Save user's search history
        if request.user.is_authenticated:
            user_search = UserSearch.objects.filter(user=request.user,keyword=query).first()
            if user_search:
                user_search.created_at = datetime.now()
                user_search.save()
            else:
                UserSearch.objects.create(
                    user=request.user,
                    keyword=query
                )
        
        paginator = ProductPagination()
        page = paginator.paginate_queryset(products, request)
        current_page = paginator.page.number
        total_pages = paginator.page.paginator.num_pages
        total_count = paginator.page.paginator.count
        product_serializer = ProductSerializer(page, many=True, context={"request": request})
        
        if urlCategory:
            return Response({
                "filters":{
                    "q": query,
                    'urlCategory': True,
                    'category_parent': CategorySerializer(parent_category).data,
                    "category": CategoryMiniSerializer(category).data,
                    'subcategories': CategorySerializer(results, many=True).data,
                    "brands": BrandSerializer(brands, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data,
                    "attributes": filter_attributes,
                },
                "products": {
                    "count": total_count,
                    "next": paginator.get_next_link(),
                    "current_page": current_page,
                    "total_pages": total_pages,
                    "previous": paginator.get_previous_link(),
                    "results": product_serializer.data
                },
            })
        else:
            return Response({
                "filters":{
                    "q": query,
                    'urlCategory': False,
                    "category": CategoryMiniSerializer(results, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data
                },
                "products": {
                    "count": total_count,
                    "next": paginator.get_next_link(),
                    "current_page": current_page,
                    "total_pages": total_pages,
                    "previous": paginator.get_previous_link(),
                    "results": product_serializer.data
                },
            })


class MobileProductSearchView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):
        print(request.GET)
        query = request.GET.get("q", "").strip()
        urlCategory = request.GET.get("category", None)
        brands = request.GET.getlist('brands')  # getlist defaults to []
        colors = request.GET.getlist('colors')
        sizes = request.GET.getlist('sizes')
        min_price = request.GET.get('minPrice', None)
        max_price = request.GET.get('maxPrice', None)
        sort = request.GET.get('sort', 'recommended')
        inStock = request.GET.get('instock', 'true')
        discount = request.GET.get('discount', 10)
        rating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")

        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        products = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )
        
        fil_category = []
        results = []
        
        if urlCategory:
            category = Category.objects.filter(slug=urlCategory).first()
            parent_category = category.parent
            category_childrens = Category.objects.filter(parent=category)
            for _category in category_childrens:
                category_descendants = _category.get_descendants(include_self=True)
                if products.filter(category__in=category_descendants).exists():
                    results.append(_category)
                    fil_category.extend(category_descendants)
            
            if len(results) > 0:
                fil_category = Category.objects.filter(slug__in=[cat.slug for cat in fil_category]).distinct()
                products = products.filter(category__in=fil_category)
            else:
                if parent_category:
                    parent_subcategories = Category.objects.filter(parent=parent_category)
                    for _category in parent_subcategories:
                        category_descendants = _category.get_descendants(include_self=True)
                        if products.filter(category__in=category_descendants).exists():
                            results.append(_category)
                    products = products.filter(category=category)
                    fil_category = category.get_descendants(include_self=True)
                    print('1--', products.count())
                    
        else:
            if query:
                categories = Category.objects.select_related('parent').filter(
                    name__icontains=query
                ).order_by('created_at')

                for category in categories:
                    category_descendants = category.get_descendants(include_self=True)
                    _category_parent = category.get_root()
                    if products.filter(category__in= category_descendants).exists():
                        results.append(_category_parent)
                        fil_category.extend(category_descendants)
                results = Category.objects.filter(slug__in=[cat.slug for cat in results]).distinct()
        
            else:
                _categories = Category.objects.filter(parent__isnull=True)
                for category in _categories:
                    category_descendants = category.get_descendants(include_self=True)
                    if products.filter(category__in= category_descendants).exists():
                        results.append(category)
                        fil_category.extend(category_descendants)

        
        products = products.prefetch_related('orderitems').filter(
            Q(name__icontains=query) |
            Q(description__icontains=query) |
            Q(brand__name__icontains=query) |
            Q(category__name__icontains=query) |
            Q(category__in=fil_category) |
            Q(tag__name__icontains=query) |
            Q(keywords__keyword__icontains=query),
            is_available=True
        ).distinct()

        print('2--',products.count())


        # Add average rating
        if request.user.is_authenticated:
            is_liked_subquery = ProductLike.objects.filter(
                user=request.user, 
                product=OuterRef('pk')
            )
            products = products.annotate(
                average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                sold=Count('orderitems__quantity'),
                topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                is_Liked=Exists(is_liked_subquery)
            )
        # elif refresh_token:
        #     return Response(
        #         {"message": "unauthorized"},
        #         status=401
        #     )
        else:
            products = products.annotate(
                average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                sold=Coalesce(
                    Sum(
                        "orderitems__quantity",
                        filter=Q(orderitems__order__status__in=[
                            "Successful",
                            "Processing",
                            "Shipped",
                            "At_Pickup_Station",
                            "Ready_for_Pickup",
                            "Collected",
                            "Delivered",
                        ]),
                    ),
                    0,
                ),
                topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                is_Liked=Value(False, output_field=BooleanField())
            )

        

        print('2--',products.count())

        # Calculate search relevance
        if query:
            products = products.annotate(
                search_score=Case(
                    # Exact product name
                    When(name__iexact=query, then=Value(100)),
                    # Product name starts with query
                    When(name__istartswith=query,then=Value(80)),
                    # Product name contains query
                    When(name__icontains=query,then=Value(60)),
                    # Brand matches
                    When(brand__name__icontains=query,then=Value(50)),
                    # Category matches
                    When(category__name__icontains=query,then=Value(40)),
                    # Tag matches
                    When(tag__name__icontains=query,then=Value(30)),
                    # Product keyword matches
                    When(keywords__keyword__icontains=query,then=Value(30)),
                    # Description matches
                    When(description__icontains=query,then=Value(10)),

                    default=Value(5),
                    output_field=IntegerField()
                )
            )

        # Order results
        if query:
            products = products.order_by(
                "-search_score",
                "-average_rating",
                "-review_count",
                "-created_at"
            )
        else:
            products = products.order_by(
                "-average_rating",
                "-review_count",
                "-created_at"
            )

        print('3--',products.count())


        # FILTERS
        if brands:
            products = products.filter(brand__slug__in=brands)
        # 6. Filter by Colors
        if colors:
            products = products.filter(variations__color__slug__in=colors)
        # 7. Filter by Sizes
        if sizes:
            products = products.filter(variations__size__slug__in=sizes)
        # 8. Filter by Price Range
        if min_price:
            products = products.filter(price__gte=min_price)
        if max_price:
            products = products.filter(price__lte=max_price)
        
        print('4--',products.count())
        
        if sort == 'popularity':
            products = products.order_by('-sold','-created_at')
        elif sort == 'newest':
            products = products.order_by('-created_at')
        elif sort == 'price_asc':
            products = products.order_by('price', '-created_at')
        elif sort == 'price_desc':
            products = products.order_by('-price', '-created_at')
        elif sort == 'top_rating':
            products = products.order_by('-topRated', '-created_at')
        elif sort == 'big_discount':
            products = products.order_by('-discount', '-created_at')
        
        print('5--',products.count())
        if inStock == 'true':
            products = products.filter(
                Q(variations__stock__gt=0) | Q(stock__gt=0)
            )
        else:
            products = products.filter(
                Q(variations__stock__lte=0) | Q(stock__lte=0)
            )
        
        print('6--',products.count())
        if discount == '50':
            products = products.filter(discount__gte=50)
        elif discount == '40':
            products = products.filter(discount__gte=40)
        elif discount == '30':
            products = products.filter(discount__gte=30)
        elif discount == '20':
            products = products.filter(discount__gte=20)
        elif discount == '10':
            products = products.filter(discount__gte=10)

        print('7--',products.count())
        if rating == '5':
            products = products.filter(topRated__gte=5.0).order_by('topRated')
        elif rating == '4':
            products = products.filter(topRated__gte=4.0).order_by('topRated')
        elif rating == '3':
            products = products.filter(topRated__gte=3.0).order_by('topRated')
        elif rating == '2':
            products = products.filter(topRated__gte=2.0).order_by('topRated')
        elif rating == '1':
            products = products.filter(topRated__gte=1.0).order_by('topRated')

        print('8--',products.count())
        # for attribute_slug, attribute_value in selected_attributes.items():
        #     attribute = CategoryAttribute.objects.filter(slug=attribute_slug).first()
        #     if attribute is None:
        #         raise

        #     valid_value = AttributeOption.objects.filter(value=attribute_value).first()
        #     if valid_value is None:
        #         raise
            
        #     matching_products_ids= list(
        #         ProductAttributeValue.objects.filter(attribute=attribute, option=valid_value).values_list('product_id', flat=True)
        #     )
        #     products = products.filter(id__in=matching_products_ids).distinct()
        for attribute_slug, attribute_value in selected_attributes.items():
            attribute = CategoryAttribute.objects.filter(
                slug=attribute_slug
            ).first()

            if attribute is None:
                return Response(
                    {"detail": f"Invalid attribute: {attribute_slug}"},
                    status=400,
                )

            valid_value = AttributeOption.objects.filter(
                attribute=attribute,
                value=attribute_value,
            ).first()

            if valid_value is None:
                return Response(
                    {"detail": f"Invalid option for {attribute_slug}"},
                    status=400,
                )

            matching_attribute = ProductAttributeValue.objects.filter(
                product_id=OuterRef("pk"),
                attribute=attribute,
                option=valid_value,
            )

            products = products.filter(
                Exists(matching_attribute)
            )
        
        MinMax = products.aggregate(
            minPrice = Min('price'),
            maxPrice = Max('price')
        )
        
        # categories = set()
        # for product in products:
        #     categories.add(product.category.get_root())

        brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
        sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()
        
        filter_attributes = []
        for attribute in attributes:
            options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__in=products).distinct().select_related('attribute')
            filter_attributes.append({
                "attribute": attribute.name,
                'slug': attribute.slug,
                "options": [{'id':option.id, 'value':option.value} for option in options]
            })
        
        # Save global search keyword
        keyword_obj, created = SearchKeyword.objects.get_or_create(
            keyword=query.lower()
        )

        SearchKeyword.objects.filter(
            id=keyword_obj.id
        ).update(
            search_count=keyword_obj.search_count + 1
        )

        # Save user's search history
        if request.user.is_authenticated:
            user_search = UserSearch.objects.filter(user=request.user,keyword=query).first()
            if user_search:
                user_search.created_at = datetime.now()
                user_search.save()
            else:
                UserSearch.objects.create(
                    user=request.user,
                    keyword=query
                )
        
        paginator = ProductPagination()
        page = paginator.paginate_queryset(products, request)
        total_count = paginator.page.paginator.count
        
        if urlCategory:
            return Response({
                "filters":{
                    "q": query,
                    'urlCategory': True,
                    'category_parent': CategorySerializer(parent_category).data,
                    "category": CategoryMiniSerializer(category).data,
                    'subcategories': CategorySerializer(results, many=True).data,
                    "brands": BrandSerializer(brands, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data,
                    "attributes": filter_attributes,
                },
                "products": {
                    "count": total_count,
                },
            })
        else:
            return Response({
                "filters":{
                    "q": query,
                    'urlCategory': False,
                    "category": CategoryMiniSerializer(results, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data
                },
                "products": {
                    "count": total_count,
                },
            })


class CollectionFilterView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):
        # print(request.GET)
        slug = request.GET.get("q", "").strip()
        urlCategory = request.GET.get("category", None)
        urlBrands = request.GET.getlist('brands')  # getlist defaults to []
        urlColors = request.GET.getlist('colors')
        urlSizes = request.GET.getlist('sizes')
        urlMin_price = request.GET.get('minPrice', None)
        urlMax_price = request.GET.get('maxPrice', None)
        urlSort = request.GET.get('sort', 'recommended')
        urlInStock = request.GET.get('instock', 'true')
        urlDiscount = request.GET.get('discount', 10)
        urlRating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")

        # 
        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        product_queryset = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )

        if slug:
            collection = Collection.objects.select_related("category").filter(
                slug=slug.lower()
            ).first()


            if not collection:
                return Response(
                    {"detail": "Collection not found"},
                    status=404
                )

            products = product_queryset.filter(
                collectionproducts__collection=collection
            ).distinct()

            if len(products) <=0:
                return Response({"detail": "Collection has no product"}, status=200)

            categories = Category.objects.filter(
                products__in=products
            ).distinct()

            parents = []
            childrens = []
            subcategories = []
            parent_category= None
            all_category = []
        
            if urlCategory:
                category = Category.objects.filter(slug=urlCategory).first()
                parent_category = category.parent
                category_childrens = Category.objects.filter(parent=category)

                for _category in category_childrens:
                    category_descendants = _category.get_descendants(include_self=True)
                    if products.filter(category__in=category_descendants).exists():
                        subcategories.append(_category)
                        all_category.extend(category_descendants)
                if len(subcategories) > 0:
                    all_category = Category.objects.filter(slug__in=[cat.slug for cat in all_category]).distinct()
                    products = products.filter(category__in=all_category)
                else:
                    if parent_category:
                        parent_subcategories = Category.objects.filter(parent=parent_category)
                        for _category in parent_subcategories:
                            category_descendants = _category.get_descendants(include_self=True)
                            if products.filter(category__in=category_descendants).exists():
                                subcategories.append(_category)
                        products = products.filter(category=category)
                
            else:
                for category in categories:
                    # category_descendants = category.get_descendants(include_self=True)
                    category_descendants = Category.objects.filter(
                        tree_id=category.tree_id,
                        lft__gte=category.lft,
                        rght__lte=category.rght,
                    ).order_by("lft")
                    category_parent = category.get_root()
                    # category_parent = Category.objects.filter(
                    #     tree_id__in=categories.values_list("tree_id", flat=True),
                    #     parent__isnull=True,
                    # ).distinct()
                    if products.filter(category__in=category_descendants).exists():
                        parents.append(category_parent)
                        childrens.extend(category_descendants)

                
                parents = Category.objects.filter(slug__in=[cat.slug for cat in parents]).distinct()
                childrens = Category.objects.filter(slug__in=[cat.slug for cat in childrens]).distinct()
                # print('category', parents)
                # print('category_childrens', childrens)
                # print('products', products)


            if request.user.is_authenticated:
                is_liked_subquery = ProductLike.objects.filter(
                    user=request.user, 
                    product=OuterRef('pk')
                )
                review_stats = (
                    ProductReview.objects
                    .filter(
                        product_id=OuterRef("pk"),
                        is_approved=True,
                    )
                    .order_by()
                    .values("product_id")
                    .annotate(
                        avg_rating=Avg("rating"),
                        total_reviews=Count("pk"),
                    )
                )
                sales_stats = (
                    OrderItem.objects
                    .filter(product_id=OuterRef("pk"))
                    .order_by()
                    .values("product_id")
                    .annotate(
                        total=Sum("quantity")
                    )
                )

                products = products.annotate(
                    average_rating=Coalesce(
                        Subquery(
                            review_stats.values("avg_rating")[:1],
                            output_field=FloatField(),
                        ),
                        Value(0.0),
                        output_field=FloatField(),
                    ),
                    review_count=Coalesce(
                        Subquery(
                            review_stats.values("total_reviews")[:1],
                            output_field=IntegerField(),
                        ),
                        Value(0),
                        output_field=IntegerField(),
                    ),
                    sold=Coalesce(
                        Subquery(
                            sales_stats.values("total")[:1],
                            output_field=IntegerField(),
                        ),
                        Value(0),
                        output_field=IntegerField(),
                    ),
                    topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                    is_Liked=Exists(is_liked_subquery)
                )
            elif refresh_token:
                return Response(
                    {"message": "unauthorized"},
                    status=401
                )
            else:
                products = products.annotate(
                    average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                    review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                    # sold=Count('orderitems__quantity'),
                    sold=Coalesce(
                        Sum(
                            "orderitems__quantity",
                            filter=Q(orderitems__order__status__in=[
                                "Successful",
                                "Processing",
                                "Shipped",
                                "At_Pickup_Station",
                                "Ready_for_Pickup",
                                "Collected",
                                "Delivered",
                            ]),
                        ),
                        0,
                    ),
                    topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                    is_Liked=Value(False, output_field=BooleanField())
                )

            if urlBrands:
                products = products.filter(brand__slug__in=urlBrands)
            # 6. Filter by Colors
            if urlColors:
                matching_colors = Variation.objects.filter(
                    product=OuterRef('pk'),
                    color__slug__in=urlColors,
                    is_active=True,
                )

                products = products.filter(Exists(matching_colors))
            # 7. Filter by Sizes
            if urlSizes:
                matching_sizes = Variation.objects.filter(
                    product=OuterRef('pk'),
                    size__slug__in=urlSizes,
                    is_active=True,
                )

                products = products.filter(Exists(matching_sizes))
            # 8. Filter by Price Range
            if urlMin_price:
                products = products.filter(price__gte=urlMin_price)
            if urlMax_price:
                products = products.filter(price__lte=urlMax_price)

            if urlSort == 'popularity':
                products = products.order_by('-sold','-created_at')
            elif urlSort == 'newest':
                products = products.order_by('-created_at')
            elif urlSort == 'price_asc':
                products = products.order_by('price', '-created_at')
            elif urlSort == 'price_desc':
                products = products.order_by('-price', '-created_at')
            elif urlSort == 'top_rating':
                products = products.order_by('-topRated', '-created_at')
            elif urlSort == 'big_discount':
                products = products.order_by('-discount', '-created_at')

            available_variations = Variation.objects.filter(
                product=OuterRef('pk'),
                is_active=True,
                stock__gt=0,
            )

            products = products.annotate(
                has_stock=Exists(available_variations)
            )

            if urlInStock == 'true':
                products = products.filter(
                    Q(has_stock=True) | Q(stock__gt=0)
                )
            else:
                products = products.filter(
                    Q(has_stock=False) & Q(stock__lte=0)
                )

            if urlDiscount == '50':
                products = products.filter(discount__gte=50)
            elif urlDiscount == '40':
                products = products.filter(discount__gte=40)
            elif urlDiscount == '30':
                products = products.filter(discount__gte=30)
            elif urlDiscount == '20':
                products = products.filter(discount__gte=20)
            elif urlDiscount == '10':
                products = products.filter(discount__gte=10)


            if urlRating == '5':
                products = products.filter(topRated__gte=5.0).order_by('topRated')
            elif urlRating == '4':
                products = products.filter(topRated__gte=4.0).order_by('topRated')
            elif urlRating == '3':
                products = products.filter(topRated__gte=3.0).order_by('topRated')
            elif urlRating == '2':
                products = products.filter(topRated__gte=2.0).order_by('topRated')
            elif urlRating == '1':
                products = products.filter(topRated__gte=1.0).order_by('topRated')

            for attribute_slug, attribute_value in selected_attributes.items():
                attribute = CategoryAttribute.objects.filter(
                    slug=attribute_slug
                ).first()

                if attribute is None:
                    return Response(
                        {"detail": f"Invalid attribute: {attribute_slug}"},
                        status=400,
                    )

                valid_value = AttributeOption.objects.filter(
                    attribute=attribute,
                    value=attribute_value,
                ).first()

                if valid_value is None:
                    return Response(
                        {"detail": f"Invalid option for {attribute_slug}"},
                        status=400,
                    )

                matching_attribute = ProductAttributeValue.objects.filter(
                    product_id=OuterRef("pk"),
                    attribute=attribute,
                    option=valid_value,
                )

                products = products.filter(
                    Exists(matching_attribute)
                )


            MinMax = products.aggregate(
                minPrice = Min('price'),
                maxPrice = Max('price')
            )


            brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
            sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
            colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
            attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()

            filter_attributes = []
            for attribute in attributes:
                options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__in=products).distinct().select_related('attribute')
                filter_attributes.append({
                    "attribute": attribute.name,
                    'slug': attribute.slug,
                    "options": [{'id':option.id, 'value':option.value} for option in options]
                })

            paginator = ProductPagination()
            page = paginator.paginate_queryset(products, request)
            current_page = paginator.page.number
            total_pages = paginator.page.paginator.num_pages
            total_count = paginator.page.paginator.count
            product_serializer = ProductSerializer(page, many=True, context={"request": request})


            # print(products.explain(analyze=True, buffers=True))
            if urlCategory:
                return Response({
                    'categories': CategorySerializer(subcategories, many=True).data,
                    'filters': {
                        'urlCategory': True,
                        'category_parent': CategorySerializer(parent_category).data,
                        'categories': CategorySerializer(category).data,
                        'subcategories': CategorySerializer(subcategories, many=True).data,
                        "brands": BrandSerializer(brands, many=True).data,
                        'price': {
                            'minPrice': MinMax['minPrice'],
                            'maxPrice': MinMax['maxPrice'],
                        },
                        "colors": ColorSerializers(colors, many=True).data,
                        "sizes": SizeSerializer(sizes, many=True).data,
                        "attributes": filter_attributes,
                    },
                    'products': {
                        "count": total_count,
                        "next": paginator.get_next_link(),
                        "current_page": current_page,
                        "total_pages": total_pages,
                        "previous": paginator.get_previous_link(),
                        "results": product_serializer.data
                    },
                })
            else:
                return Response({
                    'categories': CategorySerializer(childrens, many=True).data,
                    'filters': {
                        'urlCategory': False,
                        'categories': CategorySerializer(parents, many=True).data,
                        "brands": BrandSerializer(brands, many=True).data,
                        'price': {
                            'minPrice': MinMax['minPrice'],
                            'maxPrice': MinMax['maxPrice'],
                        },
                        "colors": ColorSerializers(colors, many=True).data,
                        "sizes": SizeSerializer(sizes, many=True).data,
                        "attributes": filter_attributes,
                    },
                    'products': {
                        "count": total_count,
                        "next": paginator.get_next_link(),
                        "current_page": current_page,
                        "total_pages": total_pages,
                        "previous": paginator.get_previous_link(),
                        "results": product_serializer.data
                    },
                })
            
  
class MobileCollectionFilterView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):
        print(request.GET)
        slug = request.GET.get("q", "").strip()
        urlCategory = request.GET.get("category", None)
        urlBrands = request.GET.getlist('brands')  # getlist defaults to []
        urlColors = request.GET.getlist('colors')
        urlSizes = request.GET.getlist('sizes')
        urlMin_price = request.GET.get('minPrice', None)
        urlMax_price = request.GET.get('maxPrice', None)
        urlSort = request.GET.get('sort', 'recommended')
        urlInStock = request.GET.get('instock', 'true')
        urlDiscount = request.GET.get('discount', 10)
        urlRating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")

        # 
        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        product_queryset = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )

        if slug:
            collection = Collection.objects.select_related("category").filter(
                slug=slug.lower()
            ).first()


            if not collection:
                return Response(
                    {"detail": "Collection not found"},
                    status=404
                )

            products = product_queryset.filter(
                collectionproducts__collection=collection
            ).distinct()

            if len(products) <=0:
                return Response({"detail": "Collection has no product"}, status=200)

            categories = Category.objects.filter(
                products__in=products
            ).distinct()

            parents = []
            childrens = []
            subcategories = []
            parent_category= None
            parent_subcategories = None
            all_category = []
            # print(urlCategory)
        
            if urlCategory:
                category = Category.objects.filter(slug=urlCategory).first()
                parent_category = category.parent
                category_childrens = Category.objects.filter(parent=category)

                for _category in category_childrens:
                    category_descendants = _category.get_descendants(include_self=True)
                    if products.filter(category__in=category_descendants).exists():
                        subcategories.append(_category)
                        all_category.extend(category_descendants)

                if len(subcategories) >0:
                    all_category = Category.objects.filter(slug__in=[cat.slug for cat in all_category]).distinct()
                    products = products.filter(category__in=all_category)
                else:
                    if parent_category:
                        parent_subcategories = Category.objects.filter(parent=parent_category)
                        for _category in parent_subcategories:
                            category_descendants = _category.get_descendants(include_self=True)
                            if products.filter(category__in=category_descendants).exists():
                                subcategories.append(_category)
                        products = products.filter(category=category)

            else:
                for category in categories:
                    # category_descendants = category.get_descendants(include_self=True)
                    category_descendants = Category.objects.filter(
                        tree_id=category.tree_id,
                        lft__gte=category.lft,
                        rght__lte=category.rght,
                    ).order_by("lft")
                    category_parent = category.get_root()
                    # category_parent = Category.objects.filter(
                    #     tree_id__in=categories.values_list("tree_id", flat=True),
                    #     parent__isnull=True,
                    # ).distinct()
                    if products.filter(category__in=category_descendants).exists():
                        parents.append(category_parent)
                        childrens.extend(category_descendants)

                
                parents = Category.objects.filter(slug__in=[cat.slug for cat in parents]).distinct()
                childrens = Category.objects.filter(slug__in=[cat.slug for cat in childrens]).distinct()
                # print('category', parents)
                # print('category_childrens', childrens)
                # print('products-false', products)


            if request.user.is_authenticated:
                is_liked_subquery = ProductLike.objects.filter(
                    user=request.user, 
                    product=OuterRef('pk')
                )
                review_stats = (
                    ProductReview.objects
                    .filter(
                        product_id=OuterRef("pk"),
                        is_approved=True,
                    )
                    .order_by()
                    .values("product_id")
                    .annotate(
                        avg_rating=Avg("rating"),
                        total_reviews=Count("pk"),
                    )
                )
                sales_stats = (
                    OrderItem.objects
                    .filter(product_id=OuterRef("pk"))
                    .order_by()
                    .values("product_id")
                    .annotate(
                        total=Sum("quantity")
                    )
                )

                products = products.annotate(
                    average_rating=Coalesce(
                        Subquery(
                            review_stats.values("avg_rating")[:1],
                            output_field=FloatField(),
                        ),
                        Value(0.0),
                        output_field=FloatField(),
                    ),
                    review_count=Coalesce(
                        Subquery(
                            review_stats.values("total_reviews")[:1],
                            output_field=IntegerField(),
                        ),
                        Value(0),
                        output_field=IntegerField(),
                    ),
                    sold=Coalesce(
                        Subquery(
                            sales_stats.values("total")[:1],
                            output_field=IntegerField(),
                        ),
                        Value(0),
                        output_field=IntegerField(),
                    ),
                    topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                    is_Liked=Exists(is_liked_subquery)
                )
            # elif refresh_token:
            #     return Response(
            #         {"message": "unauthorized"},
            #         status=401
            #     )
            else:
                products = products.annotate(
                    average_rating=Avg("reviews__rating", filter=Q(reviews__is_approved=True)),
                    review_count=Count("reviews", filter=Q(reviews__is_approved=True), distinct=True),
                    # sold=Count('orderitems__quantity'),
                    sold=Coalesce(
                        Sum(
                            "orderitems__quantity",
                            filter=Q(orderitems__order__status__in=[
                                "Successful",
                                "Processing",
                                "Shipped",
                                "At_Pickup_Station",
                                "Ready_for_Pickup",
                                "Collected",
                                "Delivered",
                            ]),
                        ),
                        0,
                    ),
                    topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
                    is_Liked=Value(False, output_field=BooleanField())
                )

            if urlBrands:
                products = products.filter(brand__slug__in=urlBrands)
            # 6. Filter by Colors
            if urlColors:
                matching_colors = Variation.objects.filter(
                    product=OuterRef('pk'),
                    color__slug__in=urlColors,
                    is_active=True,
                )

                products = products.filter(Exists(matching_colors))
            # 7. Filter by Sizes
            if urlSizes:
                matching_sizes = Variation.objects.filter(
                    product=OuterRef('pk'),
                    size__slug__in=urlSizes,
                    is_active=True,
                )

                products = products.filter(Exists(matching_sizes))
            # 8. Filter by Price Range
            if urlMin_price:
                products = products.filter(price__gte=urlMin_price)
            if urlMax_price:
                products = products.filter(price__lte=urlMax_price)

            if urlSort == 'popularity':
                products = products.order_by('-sold','-created_at')
            elif urlSort == 'newest':
                products = products.order_by('-created_at')
            elif urlSort == 'price_asc':
                products = products.order_by('price', '-created_at')
            elif urlSort == 'price_desc':
                products = products.order_by('-price', '-created_at')
            elif urlSort == 'top_rating':
                products = products.order_by('-topRated', '-created_at')
            elif urlSort == 'big_discount':
                products = products.order_by('-discount', '-created_at')

            available_variations = Variation.objects.filter(
                product=OuterRef('pk'),
                is_active=True,
                stock__gt=0,
            )

            products = products.annotate(
                has_stock=Exists(available_variations)
            )

            if urlInStock == 'true':
                products = products.filter(
                    Q(has_stock=True) | Q(stock__gt=0)
                )
            else:
                products = products.filter(
                    Q(has_stock=False) & Q(stock__lte=0)
                )

            if urlDiscount == '50':
                products = products.filter(discount__gte=50)
            elif urlDiscount == '40':
                products = products.filter(discount__gte=40)
            elif urlDiscount == '30':
                products = products.filter(discount__gte=30)
            elif urlDiscount == '20':
                products = products.filter(discount__gte=20)
            elif urlDiscount == '10':
                products = products.filter(discount__gte=10)


            if urlRating == '5':
                products = products.filter(topRated__gte=5.0).order_by('topRated')
            elif urlRating == '4':
                products = products.filter(topRated__gte=4.0).order_by('topRated')
            elif urlRating == '3':
                products = products.filter(topRated__gte=3.0).order_by('topRated')
            elif urlRating == '2':
                products = products.filter(topRated__gte=2.0).order_by('topRated')
            elif urlRating == '1':
                products = products.filter(topRated__gte=1.0).order_by('topRated')

            for attribute_slug, attribute_value in selected_attributes.items():
                attribute = CategoryAttribute.objects.filter(slug=attribute_slug).first()

                if attribute is None:
                    return Response(
                        {"detail": f"Invalid attribute: {attribute_slug}"}, status=400,
                    )

                valid_value = AttributeOption.objects.filter(
                    attribute=attribute,
                    value=attribute_value,
                ).first()

                if valid_value is None:
                    return Response(
                        {"detail": f"Invalid option for {attribute_slug}"},
                        status=400,
                    )

                matching_attribute = ProductAttributeValue.objects.filter(
                    product_id=OuterRef("pk"),
                    attribute=attribute,
                    option=valid_value,
                )

                products = products.filter(
                    Exists(matching_attribute)
                )
                
            
            brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
            sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
            colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
            attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()
            MinMax = products.aggregate(
                minPrice = Min('price'),
                maxPrice = Max('price')
            )

            filter_attributes = []
            for attribute in attributes:
                options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__in=products).distinct()
                filter_attributes.append({
                    "attribute": attribute.name,
                    'slug': attribute.slug,
                    "options": [{'id':option.id, 'value':option.value} for option in options]
                })

            
            total_count = products.count()

            # print(products.explain(analyze=True, buffers=True))
            if urlCategory:
                return Response({
                    'categories': CategorySerializer(subcategories, many=True).data,
                    'filters': {
                        'urlCategory': True,
                        'category_parent': CategorySerializer(parent_category).data,
                        'categories': CategorySerializer(category).data,
                        'subcategories': CategorySerializer(subcategories, many=True).data,
                        'price': {
                            'minPrice': MinMax['minPrice'],
                            'maxPrice': MinMax['maxPrice'],
                        },
                        "brands": BrandSerializer(brands, many=True).data,
                        "colors": ColorSerializers(colors, many=True).data,
                        "sizes": SizeSerializer(sizes, many=True).data,
                        "attributes": filter_attributes,
                    },
                    'products': {
                        "count": total_count,
                    },
                })
            else:
                return Response({
                    'categories': CategorySerializer(childrens, many=True).data,
                    'filters': {
                        'urlCategory': False,
                        'categories': CategorySerializer(parents, many=True).data,
                        'price': {
                            'minPrice': MinMax['minPrice'],
                            'maxPrice': MinMax['maxPrice'],
                        },
                        "brands": BrandSerializer(brands, many=True).data,
                        "colors": ColorSerializers(colors, many=True).data,
                        "sizes": SizeSerializer(sizes, many=True).data,
                        "attributes": filter_attributes,
                    },
                    'products': {
                        "count": total_count,
                    },
                })
            

class ProductFilterView(APIView):
    permission_classes=[AllowAny]

    def get(self, request):
        category_slug = request.GET.get('category', None)
        brands = request.GET.getlist('brands')  # getlist defaults to []
        colors = request.GET.getlist('colors')
        sizes = request.GET.getlist('sizes')
        min_price = request.GET.get('minPrice', None)
        max_price = request.GET.get('maxPrice', None)
        sort = request.GET.get('sort', 'recommended')
        inStock = request.GET.get('instock', 'true')
        discount = request.GET.get('discount', 10)
        rating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")


        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        product_queryset = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )
        
        if category_slug:
            category = Category.objects.select_related('parent').filter(
                slug=category_slug.lower()
            ).first()

            if not category:
                return Response({"error": "Category not found"}, status=404)

            fil_category = category.get_descendants(include_self=True)
            subcategories = Category.objects.select_related('parent').filter(
                parent=category
            ).order_by('created_at')

            # SUBCATEGORIES
            results = []
            parent_category = category.parent

            for subcategory in subcategories:
                subcategory_descendants = subcategory.get_descendants(include_self=True)
                if product_queryset.filter(category__in=subcategory_descendants).exists():
                    results.append(subcategory)
            if len(results) <= 0:
                if parent_category:
                    parent_subcategories = Category.objects.filter(parent=parent_category)
                    for _category in parent_subcategories:
                        category_descendants = _category.get_descendants(include_self=True)
                        if product_queryset.filter(category__in=category_descendants).exists():
                            results.append(_category)
        else:
            fil_category = []
            results = []
            categories = Category.objects.select_related('parent').filter(
                parent__isnull=True
            ).order_by('created_at')
    
            for category in categories:
                category_descendants = category.get_descendants(include_self=True)
                if product_queryset.filter(category__in= category_descendants).exists():
                    results.append(category)
                    fil_category.extend(category_descendants)

        products = product_queryset.prefetch_related('orderitems').annotate(
            sold=Count('orderitems__quantity'),
            topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
        ).filter(category__in=fil_category)

        if request.user.is_authenticated:
            products = products.annotate(
                average_rating=Avg(
                    "reviews__rating",
                    filter=Q(reviews__is_approved=True)
                ),
                review_count=Count(
                    "reviews",
                    filter=Q(reviews__is_approved=True),
                    distinct=True
                ),
                is_Liked = Exists(
                        ProductLike.objects.filter(
                        user=request.user, 
                        product=OuterRef('pk')
                    )
                )
            )
        elif refresh_token:
            return Response(
                {"message": "unauthorized"},
                status=401
            )
        else:
            products = products.annotate(
                average_rating=Avg(
                    "reviews__rating",
                    filter=Q(reviews__is_approved=True)
                ),
                review_count=Count(
                    "reviews",
                    filter=Q(reviews__is_approved=True),
                    distinct=True
                ),
                is_Liked=Value(False, output_field=BooleanField())
            )

        products = products.order_by(
            "-average_rating",
            "-review_count",
            "-created_at"
        )

        if brands:
            products = products.filter(brand__slug__in=brands)
        if colors:
            products = products.filter(variations__color__slug__in=colors)
        if sizes:
            products = products.filter(variations__size__slug__in=sizes)
        if min_price:
            products = products.filter(price__gte=min_price)
        if max_price:
            products = products.filter(price__lte=max_price)


        if sort == 'popularity':
            products = products.order_by('-sold','-created_at')
        elif sort == 'newest':
            products = products.order_by('-created_at')
        elif sort == 'price_asc':
            products = products.order_by('price', '-created_at')
        elif sort == 'price_desc':
            products = products.order_by('-price', '-created_at')
        elif sort == 'top_rating':
            products = products.order_by('-topRated', '-created_at')
        elif sort == 'big_discount':
            products = products.order_by('-discount', '-created_at')

        if inStock == 'true':
            products = products.filter(
                Q(variations__stock__gt=0) | Q(stock__gt=0)
            )
        else:
            products = products.filter(
                Q(variations__stock__lte=0) | Q(stock__lte=0)
            )

        print(type(discount))
        print(rating)
        print(list(products.values_list('topRated', flat=True)))
        if discount == '50':
            products = products.filter(discount__gte=50)
        elif discount == '40':
            products = products.filter(discount__gte=40)
        elif discount == '30':
            products = products.filter(discount__gte=30)
        elif discount == '20':
            products = products.filter(discount__gte=20)
        elif discount == '10':
            products = products.filter(discount__gte=10)

        if rating == '5':
            products = products.filter(topRated__gte=5.0).order_by('topRated')
        elif rating == '4':
            products = products.filter(topRated__gte=4.0).order_by('topRated')
        elif rating == '3':
            products = products.filter(topRated__gte=3.0).order_by('topRated')
        elif rating == '2':
            products = products.filter(topRated__gte=2.0).order_by('topRated')
        elif rating == '1':
            products = products.filter(topRated__gte=1.0).order_by('topRated')

        
        for attribute_slug, attribute_value in selected_attributes.items():
            attribute = CategoryAttribute.objects.filter(slug=attribute_slug).first()
            if attribute is None:
                raise

            valid_value = AttributeOption.objects.filter(value=attribute_value).first()
            if valid_value is None:
                raise
            
            matching_products_ids= list(
                ProductAttributeValue.objects.filter(attribute=attribute, option=valid_value).values_list('product_id', flat=True)
            )
            products = products.filter(id__in=matching_products_ids).distinct()


        MinMax = products.aggregate(
            minPrice = Min('price'),
            maxPrice = Max('price')
        )
        brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
        sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()
        collections = Collection.objects.select_related('category').filter(category__in=fil_category)[:3]

    
        total_count = products.count()
        paginator = ProductPagination()
        page = paginator.paginate_queryset(products, request)
        current_page = paginator.page.number
        total_pages = paginator.page.paginator.num_pages
        product_serializer = ProductSerializer(page, many=True, context={"request": request})

        if category_slug:
            serializer = CategorySerializer(category)
            subcategories_serializer = CategorySerializer(results, many=True)
            filter_attributes = []
            for attribute in attributes:
                options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__category__in=fil_category).distinct()
                filter_attributes.append({
                    "attribute": attribute.name,
                    'slug': attribute.slug,
                    "options": [{'id':option.id, 'value':option.value} for option in options]
                })
            return Response({
                'categories': subcategories_serializer.data,
                "filters":{
                    'urlCategory': True,
                    'category_parent': CategorySerializer(parent_category).data,
                    "category": serializer.data,
                    "subcategories": subcategories_serializer.data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data,
                    "attributes": filter_attributes,
                },
                "collections": CollectionSerializer(collections, many=True).data,
                "products": {
                    "count": total_count,
                    "next": paginator.get_next_link(),
                    "current_page": current_page,
                    "total_pages": total_pages,
                    "previous": paginator.get_previous_link(),
                    "results": product_serializer.data
                }
            })
        else:
            serializer = CategorySerializer(results, many=True)
            return Response({
                "categories": serializer.data,
                "filters":{
                    'urlCategory': False,
                    "category": serializer.data,
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "sizes": SizeSerializer(sizes, many=True).data,
                },
                "products": {
                    "count": total_count,
                    "next": paginator.get_next_link(),
                    "current_page": current_page,
                    "total_pages": total_pages,
                    "previous": paginator.get_previous_link(),
                    "results": product_serializer.data
                }
            })


class MobileProductFilterView(APIView):
    permission_classes=[AllowAny]

    def get(self, request):
        category_slug = request.GET.get('category', None)
        brands = request.GET.getlist('brands')  # getlist defaults to []
        colors = request.GET.getlist('colors')
        sizes = request.GET.getlist('sizes')
        min_price = request.GET.get('minPrice', None)
        max_price = request.GET.get('maxPrice', None)
        sort = request.GET.get('sort', 'recommended')
        inStock = request.GET.get('instock', 'true')
        discount = request.GET.get('discount', 10)
        rating = request.GET.get('rating', 1)
        refresh_token = request.COOKIES.get("refresh_token")


        selected_attributes ={
            key[len('attribute_'):]: value 
            for key, value in self.request.GET.items()
            if key.startswith('attribute_') and value.strip()
        }

        product_queryset = Product.objects.select_related(
            "category",
            "brand",
        ).prefetch_related(Prefetch("variations",
            queryset=Variation.objects.filter(is_active=True).select_related(
                "color",
                "size",
            ),),
            Prefetch("images",
                queryset=ProductImage.objects.order_by("created_at"),
            ),
            Prefetch("specs",
                queryset=ProductSpecification.objects.select_related("key"),
            ),
        )
        
        if category_slug:
            category = Category.objects.select_related('parent').filter(
                slug=category_slug.lower()
            ).first()

            if not category:
                return Response({"error": "Category not found"}, status=404)

            fil_category = category.get_descendants(include_self=True)
            subcategories = Category.objects.select_related('parent').filter(
                parent=category
            ).order_by('created_at')

            # SUBCATEGORIES
            results = []
            parent_category = category.parent

            for subcategory in subcategories:
                subcategory_descendants = subcategory.get_descendants(include_self=True)
                if Product.objects.filter(category__in=subcategory_descendants).exists():
                    results.append(subcategory)
            if len(results) <= 0:
                if parent_category:
                    parent_subcategories = Category.objects.filter(parent=parent_category)
                    for _category in parent_subcategories:
                        category_descendants = _category.get_descendants(include_self=True)
                        if product_queryset.filter(category__in=category_descendants).exists():
                            results.append(_category)
        else:
            fil_category = []
            results = []
            categories = Category.objects.select_related('parent').filter(
                parent__isnull=True
            ).order_by('created_at')
    
            for category in categories:
                category_descendants = category.get_descendants(include_self=True)
                if product_queryset.filter(category__in= category_descendants).exists():
                    results.append(category)
                    fil_category.extend(category_descendants)

        products = product_queryset.prefetch_related('orderitems').annotate(
            sold=Count('orderitems__quantity'),
            topRated=Coalesce(Avg('reviews__rating'), 0.0, output_field=FloatField()),
        ).filter(category__in=fil_category)

        if request.user.is_authenticated:
            products = products.annotate(
                average_rating=Avg(
                    "reviews__rating",
                    filter=Q(reviews__is_approved=True)
                ),
                review_count=Count(
                    "reviews",
                    filter=Q(reviews__is_approved=True),
                    distinct=True
                ),
                is_Liked = Exists(
                        ProductLike.objects.filter(
                        user=request.user, 
                        product=OuterRef('pk')
                    )
                )
            )
        elif refresh_token:
            return Response(
                {"message": "unauthorized"},
                status=401
            )
        else:
            products = products.annotate(
                average_rating=Avg(
                    "reviews__rating",
                    filter=Q(reviews__is_approved=True)
                ),
                review_count=Count(
                    "reviews",
                    filter=Q(reviews__is_approved=True),
                    distinct=True
                ),
                is_Liked=Value(False, output_field=BooleanField())
            )

        products = products.order_by(
            "-average_rating",
            "-review_count",
            "-created_at"
        )

        if brands:
            products = products.filter(brand__slug__in=brands)
        if colors:
            products = products.filter(variations__color__slug__in=colors)
        if sizes:
            products = products.filter(variations__size__slug__in=sizes)
        if min_price:
            products = products.filter(price__gte=min_price)
        if max_price:
            products = products.filter(price__lte=max_price)


        if sort == 'popularity':
            products = products.order_by('-sold','-created_at')
        elif sort == 'newest':
            products = products.order_by('-created_at')
        elif sort == 'price_asc':
            products = products.order_by('price', '-created_at')
        elif sort == 'price_desc':
            products = products.order_by('-price', '-created_at')
        elif sort == 'top_rating':
            products = products.order_by('-topRated', '-created_at')
        elif sort == 'big_discount':
            products = products.order_by('-discount', '-created_at')

        if inStock == 'true':
            products = products.filter(
                Q(variations__stock__gt=0) | Q(stock__gt=0)
            )
        else:
            products = products.filter(
                Q(variations__stock__lte=0) | Q(stock__lte=0)
            )

        print(type(discount))
        print(rating)
        print(list(products.values_list('topRated', flat=True)))
        if discount == '50':
            products = products.filter(discount__gte=50)
        elif discount == '40':
            products = products.filter(discount__gte=40)
        elif discount == '30':
            products = products.filter(discount__gte=30)
        elif discount == '20':
            products = products.filter(discount__gte=20)
        elif discount == '10':
            products = products.filter(discount__gte=10)

        if rating == '5':
            products = products.filter(topRated__gte=5.0).order_by('topRated')
        elif rating == '4':
            products = products.filter(topRated__gte=4.0).order_by('topRated')
        elif rating == '3':
            products = products.filter(topRated__gte=3.0).order_by('topRated')
        elif rating == '2':
            products = products.filter(topRated__gte=2.0).order_by('topRated')
        elif rating == '1':
            products = products.filter(topRated__gte=1.0).order_by('topRated')

        
        for attribute_slug, attribute_value in selected_attributes.items():
            attribute = CategoryAttribute.objects.filter(slug=attribute_slug).first()
            if attribute is None:
                raise

            valid_value = AttributeOption.objects.filter(value=attribute_value).first()
            if valid_value is None:
                raise
            
            matching_products_ids= list(
                ProductAttributeValue.objects.filter(attribute=attribute, option=valid_value).values_list('product_id', flat=True)
            )
            products = products.filter(id__in=matching_products_ids).distinct()


        MinMax = products.aggregate(
            minPrice = Min('price'),
            maxPrice = Max('price')
        )
        brands = Brand.objects.prefetch_related('productbrands').filter(productbrands__in=products).distinct()
        sizes = Size.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        colors = Color.objects.prefetch_related('variations').filter(variations__product__in=products).distinct()
        attributes = CategoryAttribute.objects.select_related('category').prefetch_related('attributes__product').filter(attributes__product__in=products).distinct()
        collections = Collection.objects.select_related('category').filter(category__in=fil_category)[:3]

    
        total_count = products.count()
        paginator = ProductPagination()
        page = paginator.paginate_queryset(products, request)

        if category_slug:
            serializer = CategorySerializer(category)
            subcategories_serializer = CategorySerializer(results, many=True)
            filter_attributes = []
            for attribute in attributes:
                options = AttributeOption.objects.select_related('attribute').prefetch_related('productattributevalue').filter(attribute=attribute, productattributevalue__product__category__in=fil_category).distinct()
                filter_attributes.append({
                    "attribute": attribute.name,
                    'slug': attribute.slug,
                    "options": [{'id':option.id, 'value':option.value} for option in options]
                })
            return Response({
                "filters":{
                    'urlCategory': True,
                    'category_parent': CategorySerializer(parent_category).data,
                    "category": serializer.data,
                    "subcategories": subcategories_serializer.data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    "sizes": SizeSerializer(sizes, many=True).data,
                    "attributes": filter_attributes,
                },
                "collections": CollectionSerializer(collections, many=True).data,
                "products": {
                    "count": total_count,
                }
            })
        else:
            serializer = CategorySerializer(results, many=True)
            return Response({
                "categories": serializer.data,
                "filters":{
                    'urlCategory': False,
                    "category": serializer.data,
                    "brands": BrandSerializer(brands, many=True).data,
                    "colors": ColorSerializers(colors, many=True).data,
                    'price': {
                        'minPrice': MinMax['minPrice'],
                        'maxPrice': MinMax['maxPrice'],
                    },
                    "sizes": SizeSerializer(sizes, many=True).data,
                },
                "products": {
                    "count": total_count,
                }
            })


class SearchSuggestionsView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):

        query = request.GET.get("q", "").strip()

        if not query:
            return Response({
                "query": "",
                "suggestions": []
            })

        suggestions = []

        # -------------------------------------------------
        # 1. Search popular search keywords
        # -------------------------------------------------

        keywords = SearchKeyword.objects.filter(
            keyword__icontains=query
        ).order_by(
            "-search_count"
        )[:5]

        for keyword in keywords:

            suggestions.append({
                "type": "keyword",
                "text": keyword.keyword
            })

        # -------------------------------------------------
        # 2. Search products
        # -------------------------------------------------

        products = Product.objects.filter(
            Q(name__icontains=query) |
            Q(brand__name__icontains=query) |
            Q(category__name__icontains=query) |
            Q(tag__name__icontains=query) |
            Q(keywords__keyword__icontains=query),
            is_available=True
        ).distinct().order_by(
            "-created_at"
        )[:5]

        for product in products:

            suggestions.append({
                "type": "product",
                "text": product.name,
                "slug": product.slug,
                "image": product.image.url if product.image else None
            })

        # -------------------------------------------------
        # Remove duplicate text
        # -------------------------------------------------

        unique_suggestions = []

        seen = set()

        for suggestion in suggestions:

            text = suggestion["text"].lower()

            if text not in seen:

                seen.add(text)

                unique_suggestions.append(
                    suggestion
                )

        return Response({
            "query": query,
            "suggestions": unique_suggestions[:10]
        })


class RecentSearchView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        searches = UserSearch.objects.filter(user=request.user).order_by("-created_at")
        results = []
        seen = set()

        for search in searches:
            keyword = search.keyword.strip()

            if not keyword:
                continue

            keyword_lower = keyword.lower()

            # Remove duplicates
            if keyword_lower in seen:
                continue

            seen.add(keyword_lower)
            results.append({
                "id": search.id,
                "keyword": keyword,
                "created_at": search.created_at
            })

            # Only return latest 10
            if len(results) >= 10:
                break

        return Response({
            "results": results
        })


