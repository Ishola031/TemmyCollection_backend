from django.shortcuts import render
from django.db import transaction, models
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from product.models import Product
from .models import Cart,  CartItem, Variation, Order, ShippingAddress, State, Payment,OrderItem,Coupon
from rest_framework.response import Response
from rest_framework import status
from rest_framework.exceptions import ValidationError
from .serializers import CartSerializer, CartItemSerializer, OrderSerializer, ShippingAddressSerializer, StateSerializer, OrderItemSerializer, PickupStation
from django.db.models import Q
import requests
import uuid
from django.conf import settings
from decimal import Decimal
from .tasks import release_unpaid_order_reservation
from django.utils import timezone


import hmac
import logging
logger = logging.getLogger(__name__)

@api_view(['GET'])
@permission_classes([AllowAny])
def CartApi(request):
    user = request.user
    cart_id = request.GET.get('cart_id', None)
    refresh_token = request.COOKIES.get('refresh_token')
    cart = None
    
    # 1. Fetch the Cart efficiently, prefetching cart items to avoid N+1 query problems
    if user.is_authenticated:
        cart = Cart.objects.filter(user=user, is_active=True).first()
    elif cart_id:
        cart = Cart.objects.filter(cart_id=cart_id, user__isnull=True).first()
        

    if not cart:
        if not user.is_authenticated and refresh_token:
            return Response({"error": "Token expire"}, status=status.HTTP_401_UNAUTHORIZED)
        else:
            return Response({"error": "Cart not found"}, status=status.HTTP_200_OK)
    
    # 2. Process stock adjustments cleanly in place
    updated_items = []
    for item in cart.cartitems.all():
        has_variation = bool(item.variations)
        stock_pool = item.variations.stock if has_variation else item.product.stock
        
        # Check if anything actually needs to change to avoid unnecessary database hits
        changes_made = False

        if stock_pool > 0:
            if item.quantity > stock_pool:
                # Stock exists but requested quantity is too high -> cap quantity and deactivate
                item.quantity = stock_pool
                item.is_active = True
                changes_made = True
            elif not item.is_active:
                # Stock exists and quantity is fine, but it was previously deactivated -> reactivate
                item.is_active = True
                changes_made = True
        else:
            # Completely out of stock -> deactivate
            if item.is_active:
                item.is_active = False
                changes_made = True

        if changes_made:
            item.save()
            
    serializer = CartSerializer(cart)
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([AllowAny])
@transaction.atomic
def add_to_cartApi(request):
    user = request.user
    product_id = request.data.get("product_id")
    quantity = int(request.data.get("quantity", 1))
    print(request.data)
    
    # CHECK PRODUCT
    try:
        product = Product.objects.get(id=product_id)
    except Product.DoesNotExist:
        return Response({"error": "Product not found"}, status=404)
    
    # CHECk IF USER IS AUTHENTICATED
    if user.is_authenticated:
        cart, _ = Cart.objects.get_or_create(user=user, is_active=True)
    else:
        if not user.is_authenticated and request.COOKIES.get('refresh_token'):
            return Response(
                {"error": "Access token expired", "code": "token_not_valid"}, 
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        cart_id = request.data.get("cart_id")
        if cart_id:
            try:
                cart = Cart.objects.get(cart_id=cart_id, user__isnull= True, is_active=True)
            except Cart.DoesNotExist:
                cart =  Cart.objects.create(user=None, is_active=True)
        else:
            cart =  Cart.objects.create(user=None, is_active=True)
    

    variations_id = request.data.get('variations')
    product_variations = product.variations.all().first()

    if product_variations:
        if not variations_id:
            return Response({"error": "Please select a product variation"}, status=status.HTTP_400_BAD_REQUEST)
        else:
            variations = Variation.objects.get(id=variations_id)
            cart_item, item_created = CartItem.objects.get_or_create(
                cart=cart,
                product=product,
                variations= variations,
                defaults={"quantity": quantity}
            )

    else:
        cart_item, item_created = CartItem.objects.get_or_create(
            cart=cart,
            product=product,
            defaults={"quantity": quantity}
        )
    
    if not item_created:
        new_quantity = cart_item.quantity + quantity
    else:
        new_quantity = quantity

    # Check stock properly
    if product_variations:
        if new_quantity > cart_item.variations.stock:
            return Response({"insufficient": "No more item"})
    else:
        if new_quantity > product.stock :
            return Response({"insufficient": "No more item"})

    # Save new quantity
    cart_item.quantity = new_quantity
    cart_item.save()

    return Response({
        "message": "Item added to cart",
        "cart_id": cart.cart_id,
        "cartitem": CartItemSerializer(cart_item).data,
        "quantity": cart_item.quantity,
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([AllowAny])
@transaction.atomic
def RemoveCart(request):
    remove = request.GET.get('f', None)
    user = request.user
    cartitem_id = request.data.get('cartitemID')
    cartId = request.data.get('cartID')
    print(request)
    if user.is_authenticated:
        try:
            cart = Cart.objects.get(user=user, is_active=True)
        except Cart.DoesNotExist:
            return Response({'error': 'cart does not exist'})    
    else:
        if not user.is_authenticated and request.COOKIES.get('refresh_token'):
            return Response(
                {"error": "Access token expired", "code": "token_not_valid"}, 
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        if cartId:
            try:
                cart = Cart.objects.get(cart_id=cartId, user__isnull = True, is_active= True)
            except Cart.DoesNotExist:
                return Response({'error': 'cart has being deleted'})
        else:
            return Response({'error': 'cart does not exist'}, status=404)
    
    try:
        cartitem = cart.cartitems.get(id=cartitem_id, cart=cart)
    except CartItem.DoesNotExist:
        return Response({'error': 'cart item does not exist'})
    
    if remove:
        cartitem.delete()
        return  Response({"delete": 'cart item deleted'})
    else:
        if cartitem.quantity > 1:
            cartitem.quantity -= 1
            cartitem.save()
            return  Response({"increment": 'cart item has been incremented'})
        else:
            cartitem.delete()
            return Response({"delete": 'cart item deleted'})


@api_view(['GET'])
@permission_classes([AllowAny])
def CartCountApi(request):
    user = request.user
    cart_id = request.GET.get('cart_id', None)
    print('data',request.GET)
    if user.is_authenticated:
        cart = user.carts.filter(is_active=True).first()
    elif cart_id:
        cart = Cart.objects.filter(cart_id=cart_id,is_active=True).order_by('-date_added').first()
    
    if cart:
        # cartItems = cart.cartitems.all()
        serializer = CartSerializer(cart, many=True)
        # cartcount = 0
        # cartitems = cart.cartitems.all()
        # for item in cartitems:
        #     if item.is_active == True:
        #         cartcount += item.quantity

        return Response({'cart': serializer.data}, status=200)
    else:
        return Response({'message', 'No cart.'}, status=200)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def CheckoutViewApi(request):
    user = request.user
    if user.is_authenticated:
        order = user.orders.filter(Q(status='Pending')).order_by('-created_at').first()
    
    if order:
        serializer = OrderSerializer(order)
        return Response({'success': True, 'order': serializer.data}, status=status.HTTP_200_OK)
    return Response({'Not Found': 'No order found'}, status=404)


@api_view(['GET'])
@permission_classes([AllowAny])
def StateViewApi(request):
    states = State.objects.all()
    serializer = StateSerializer(states, many=True)
    return Response(serializer.data, status=200)


@api_view(['POST'])
@transaction.atomic
@permission_classes([IsAuthenticated])
def mergeCartApi(request):
    cart_id = request.data.get('cart_id')
    user = request.user
    if cart_id:
        if user.is_authenticated:
            try:
                cart = Cart.objects.get(cart_id=cart_id, is_active=True)
            except Cart.DoesNotExist:
                return Response({'nocart': 'No Cart'})
            
            usercart = Cart.objects.filter(user=user, is_active=True).order_by('-date_added').first()
            if not usercart:
                cart.user = user
                cart.save()
                return Response({'merge': 'successfully'})
            else:
                cartitems = cart.cartitems.all()
                for item in cartitems:
                    try:
                        checkitem = usercart.cartitems.get(variations=item.variations, product=item.product)
                        checkitem.quantity = item.quantity
                        checkitem.save()
                    except CartItem.DoesNotExist:
                        item.pk = None 
                        item.cart = usercart
                        item.save()
                cart.delete()
        else:
            return Response({'unauthenticated': 'User is not login'})
            
        return Response({'merge': 'Successfully'})
    else:
        return Response({'no_merge': 'No Cart Id'})



@api_view(["POST"])
@permission_classes([IsAuthenticated])
def initiate_payment(request):
    user = request.user
    messages_list = []

    # These flags control whether we reserve stock and schedule
    # a reservation-release task.
    stock_reserved_now = False

    with transaction.atomic():

        # -----------------------------------------------------
        # 1. FIND THE CUSTOMER'S PENDING ORDER
        # -----------------------------------------------------

        order = (
            user.orders
            .filter(status="Pending")
            .select_for_update()
            .order_by("-created_at")
            .first()
        )

        if not order:
            return Response(
                {"error": "No active order found."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # -----------------------------------------------------
        # 2. VALIDATE DELIVERY METHOD
        # -----------------------------------------------------

        if order.delivery_method == "delivery":

            if not order.shipping_address:
                return Response(
                    {
                        "error": (
                            "A shipping address is required "
                            "for home delivery."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        elif order.delivery_method == "pickup":

            if not order.pickup_station:
                return Response(
                    {"error": "Please select a pickup station."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        else:
            return Response(
                {"error": "Invalid delivery method."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # -----------------------------------------------------
        # 3. CHECK WHETHER THIS ORDER ALREADY HAS ORDER ITEMS
        # -----------------------------------------------------

        existing_order_items = list(
            OrderItem.objects
            .filter(order=order)
            .select_related("product", "variation")
        )

        stock_already_reserved = bool(existing_order_items)

        # -----------------------------------------------------
        # 4. HANDLE FIRST ATTEMPT OR RETRY
        # -----------------------------------------------------

        if not stock_already_reserved:

            # This is the first reservation attempt.
            # We need an active cart.
            cart = (
                Cart.objects
                .filter(user=user, is_active=True)
                .order_by("-date_added")
                .first()
            )

            if not cart:
                return Response(
                    {"error": "No active cart found."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            cart_items = list(
                cart.cartitems
                .filter(is_active=True)
                .select_related("product", "variations")
            )

            if not cart_items:
                return Response(
                    {"error": "Your cart is empty."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # -------------------------------------------------
            # 5. CHECK STOCK BEFORE RESERVING IT
            # -------------------------------------------------

            stock_issues = []

            for item in cart_items:

                if item.variations_id:
                    stock_object = (
                        Variation.objects
                        .select_for_update()
                        .filter(pk=item.variations_id)
                        .first()
                    )
                else:
                    stock_object = (
                        Product.objects
                        .select_for_update()
                        .filter(pk=item.product_id)
                        .first()
                    )

                if not stock_object:
                    stock_issues.append(
                        {
                            "message": (
                                f"{item.product.name} is no longer "
                                "available."
                            )
                        }
                    )
                    continue

                available_stock = stock_object.stock

                if available_stock <= 0:

                    item.is_active = False
                    item.save(update_fields=["is_active"])

                    stock_issues.append(
                        {
                            "message": (
                                f"{item.product.name} is "
                                "completely out of stock."
                            )
                        }
                    )

                elif item.quantity > available_stock:

                    item.quantity = available_stock
                    item.save(update_fields=["quantity"])

                    stock_issues.append(
                        {
                            "message": (
                                f"{item.product.name} stock has "
                                f"changed to {available_stock}. "
                                "Please review your cart."
                            )
                        }
                    )

            if stock_issues:
                return Response(
                    {
                        "error": (
                            "Some items in your cart had stock "
                            "changes. Please review your cart "
                            "before completing payment."
                        ),
                        "notifications": stock_issues,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # -------------------------------------------------
            # 6. RESERVE STOCK AND CREATE ORDER ITEMS
            # -------------------------------------------------

            running_total = Decimal("0.00")

            for item in cart_items:

                # Lock the stock record again before deducting.
                # The transaction protects this reservation.
                if item.variations_id:

                    variation = (
                        Variation.objects
                        .select_for_update()
                        .get(pk=item.variations_id)
                    )

                    if variation.stock < item.quantity:
                        return Response(
                            {
                                "error": (
                                    f"Insufficient stock for "
                                    f"{item.product.name}."
                                )
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    price = Decimal(str(variation.price))

                    variation.stock -= item.quantity
                    variation.save(update_fields=["stock"])

                else:

                    product = (
                        Product.objects
                        .select_for_update()
                        .get(pk=item.product_id)
                    )

                    if product.stock < item.quantity:
                        return Response(
                            {
                                "error": (
                                    f"Insufficient stock for "
                                    f"{item.product.name}."
                                )
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    price = Decimal(str(product.price))

                    product.stock -= item.quantity
                    product.save(update_fields=["stock"])

                # Product-level discount.
                product_discount = Decimal(
                    str(item.product.discount or 0)
                )

                final_price = price

                if product_discount > 0:
                    final_price = (
                        price
                        * (
                            Decimal("100")
                            - product_discount
                        )
                        / Decimal("100")
                    )

                running_total += final_price * item.quantity

                # Save the reserved items against this order.
                OrderItem.objects.update_or_create(
                    order=order,
                    product=item.product,
                    variation=(
                        item.variations
                        if item.variations_id
                        else None
                    ),
                    defaults={
                        "quantity": item.quantity,
                        "discount": product_discount,
                        "price": price,
                    },
                )

            if running_total <= 0:
                return Response(
                    {"error": "Invalid cart total."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # -------------------------------------------------
            # 7. APPLY COUPON ON FIRST ATTEMPT
            # -------------------------------------------------

            coupon_discount = Decimal("0.00")

            if order.coupon_id:

                coupon = (
                    Coupon.objects
                    .select_for_update()
                    .get(pk=order.coupon_id)
                )

                coupon, coupon_discount, coupon_error = (
                    validate_coupon(
                        coupon.code,
                        running_total,
                    )
                )

                if coupon_error:
                    return Response(
                        {"error": coupon_error},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            # -------------------------------------------------
            # 8. CALCULATE AND SAVE ORDER TOTALS
            # -------------------------------------------------

            shipping_fee = Decimal(
                str(order.shipping_price or 0)
            )

            total_amount = (
                running_total
                - coupon_discount
                + shipping_fee
            )

            if total_amount < 0:
                total_amount = Decimal("0.00")

            order.sub_total = running_total
            order.coupon_discount = coupon_discount
            order.total_price = total_amount
            order.status = "Pending"

            order.save(
                update_fields=[
                    "sub_total",
                    "coupon_discount",
                    "total_price",
                    "status",
                    "updated_at",
                ]
            )

            stock_reserved_now = True

        else:

            # -------------------------------------------------
            # 9. PAYMENT RETRY: DO NOT DEDUCT STOCK AGAIN
            # -------------------------------------------------

            # Reuse the saved order items and totals.
            # Do not read cart quantities or reserve stock again.

            running_total = Decimal(
                str(order.sub_total or "0.00")
            )

            total_amount = Decimal(
                str(order.total_price or "0.00")
            )

            if running_total <= 0 or total_amount <= 0:
                return Response(
                    {
                        "error": (
                            "The saved order total is invalid. "
                            "Please contact support."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # -----------------------------------------------------
        # 10. REUSE THE EXISTING PAYMENT RECORD ON RETRY
        # -----------------------------------------------------

        currency = "NGN"

        if order.payment_id:

            payment_transaction = (
                Payment.objects
                .select_for_update()
                .get(pk=order.payment_id)
            )

            if payment_transaction.status == "successful":
                return Response(
                    {
                        "error": (
                            "This order already has a successful "
                            "payment. Please check your order "
                            "status before trying again."
                        ),
                        "order_number": str(order.order_number),
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            # Keep the same payment reference on retry.
            tx_ref = payment_transaction.ref

            # Make sure the stored payment amount and currency
            # match the order being retried.
            payment_transaction.amount = total_amount
            payment_transaction.currency = currency
            payment_transaction.status = "pending"
            payment_transaction.gateway = "Flutterwave"

            payment_transaction.save(
                update_fields=[
                    "amount",
                    "currency",
                    "status",
                    "gateway",
                ]
            )

        else:

            # Create a payment only if this order has no payment.
            tx_ref = str(uuid.uuid4())

            payment_transaction = Payment.objects.create(
                ref=tx_ref,
                gateway="Flutterwave",
                amount=total_amount,
                currency=currency,
                user=user,
                status="pending",
            )

            order.payment = payment_transaction
            order.save(update_fields=["payment"])

    # ---------------------------------------------------------
    # 11. SCHEDULE STOCK RELEASE ONLY FOR A NEW RESERVATION
    # ---------------------------------------------------------

    if stock_reserved_now:
        transaction.on_commit(
            lambda: release_unpaid_order_reservation.apply_async(
                args=[order.order_number],
                countdown=900,
            )
        )

    # ---------------------------------------------------------
    # 12. CUSTOMER INFORMATION
    # ---------------------------------------------------------

    if order.delivery_method == "delivery":

        shipping_address = order.shipping_address

        customer_name = (
            f"{shipping_address.first_name} "
            f"{shipping_address.last_name}"
        )

        customer_phone = shipping_address.phone1 or ""

    else:

        pickup_station = order.pickup_station

        customer_name = (
            f"{user.first_name} {user.last_name}"
        )

        if not customer_name.strip():
            customer_name = user.username

        customer_phone = (
            pickup_station.phone_number
            if pickup_station
            else ""
        )

    redirect_url = f"{settings.BASE_URL}/payment-status"

    flutterwave_payload = {
        "tx_ref": tx_ref,
        "amount": str(total_amount),
        "currency": currency,
        "redirect_url": redirect_url,
        "customer": {
            "email": user.email,
            "name": customer_name,
            "phonenumber": customer_phone,
        },
        "customizations": {
            "title": "TemmyCollection Payment",
        },
    }

    headers = {
        "Authorization": (
            f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"
        ),
        "Content-Type": "application/json",
    }

    try:
        logger.info(
            "Initiating Flutterwave payment. "
            "Order=%s Reference=%s Amount=%s Currency=%s",
            order.order_number,
            tx_ref,
            total_amount,
            currency,
        )

        response = requests.post(
            "https://api.flutterwave.com/v3/payments",
            json=flutterwave_payload,
            headers=headers,
            timeout=(5, 20),
        )

        # Raise an exception for HTTP 4xx and 5xx responses.
        response.raise_for_status()

        try:
            response_data = response.json()
        except ValueError:
            logger.error(
                "Flutterwave returned invalid JSON. "
                "Reference=%s HTTPStatus=%s",
                tx_ref,
                response.status_code,
            )

            return Response(
                {
                    "error": "Invalid response from payment provider.",
                    "message": (
                        "Your order has been saved. "
                        "Please check the payment status before retrying."
                    ),
                    "order_number": str(order.order_number),
                    "reference": tx_ref,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        # Flutterwave normally returns status="success" and
        # data.link when payment initialization succeeds.
        if (
            response_data.get("status") != "success"
            or not (response_data.get("data") or {}).get("link")
        ):
            logger.error(
                "Flutterwave rejected payment initialization. "
                "Reference=%s HTTPStatus=%s Response=%s",
                tx_ref,
                response.status_code,
                response_data,
            )

            return Response(
                {
                    "error": "Flutterwave could not initialize payment.",
                    "message": (
                        "Please check the payment status before retrying."
                    ),
                    "reference": tx_ref,
                    "order_number": str(order.order_number),
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        logger.info(
            "Flutterwave payment initialized successfully. "
            "Order=%s Reference=%s",
            order.order_number,
            tx_ref,
        )

        return Response(
            {
                "payment_gateway": response_data,
                "notifications": messages_list,
                "order": {
                    "order_number": str(order.order_number),
                    "delivery_method": order.delivery_method,
                    "sub_total": str(order.sub_total),
                    "coupon_code": (
                        order.coupon.code
                        if order.coupon
                        else None
                    ),
                    "coupon_discount": str(
                        order.coupon_discount
                    ),
                    "shipping_price": str(
                        order.shipping_price
                    ),
                    "total_price": str(order.total_price),
                },
            },
            status=status.HTTP_200_OK,
        )

    except requests.exceptions.Timeout:
        logger.exception(
            "Flutterwave request timed out. "
            "Order=%s Reference=%s",
            order.order_number,
            tx_ref,
        )

        return Response(
            {
                "error": "Payment provider timed out.",
                "message": (
                    "We could not confirm whether payment initialization "
                    "completed. Check your payment status before retrying."
                ),
                "order_number": str(order.order_number),
                "reference": tx_ref,
            },
            status=status.HTTP_504_GATEWAY_TIMEOUT,
        )

    except requests.exceptions.RequestException:
        logger.exception(
            "Flutterwave connection failed. "
            "Order=%s Reference=%s",
            order.order_number,
            tx_ref,
        )

        return Response(
            {
                "error": "Could not connect to the payment provider.",
                "message": (
                    "Your order and payment reference have been saved. "
                    "The payment provider may have received the request. "
                    "Check the transaction status before retrying."
                ),
                "order_number": str(order.order_number),
                "reference": tx_ref,
            },
            status=status.HTTP_502_BAD_GATEWAY,
        )


@api_view(['POST', 'GET'])
@permission_classes([IsAuthenticated])
def payment_callback(request):
    status_param = (
        request.GET.get("status")
        or request.data.get("status")
    )

    tx_ref = (
        request.GET.get("tx_ref")
        or request.data.get("tx_ref")
    )

    transaction_id = (
        request.GET.get("transaction_id")
        or request.data.get("transaction_id")
    )

    user = request.user

    if not tx_ref:
        return Response(
            {
                "error": "Transaction reference is required."
            },
            status=status.HTTP_400_BAD_REQUEST
        )

    # -----------------------------------------------------
    # SUCCESSFUL PAYMENT
    # -----------------------------------------------------

    if (status_param == "successful"and transaction_id):
        headers = {
            "Authorization": (
                f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"
            )
        }

        try:

            response = requests.get(
                (
                    "https://api.flutterwave.com/v3/"
                    f"transactions/{transaction_id}/verify"
                ),
                headers=headers,
                timeout=30,
                # timeout=(5, 10),
            )

            response_data = response.json()

        except requests.exceptions.RequestException as e:

            return Response(
                {
                    "error": "Unable to verify payment.",
                    "details": str(e)
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        if response_data.get("status") != "success":

            return Response(
                {
                    "error": "Payment verification failed."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        payment_data = (
            response_data.get("data", {})
        )

        paid_amount = Decimal(
            str(
                payment_data.get(
                    "amount",
                    0
                )
            )
        )

        paid_currency = (
            payment_data.get("currency")
        )

        flw_status = (
            payment_data.get("status")
        )

        with transaction.atomic():

            try:

                payment = (
                    Payment.objects
                    .select_for_update()
                    .select_related("order")
                    .get(
                        ref=tx_ref
                    )
                )

            except Payment.DoesNotExist:

                return Response(
                    {
                        "error": "Payment not found."
                    },
                    status=status.HTTP_404_NOT_FOUND
                )

            # -------------------------------------------------
            # PREVENT DUPLICATE CALLBACK
            # -------------------------------------------------

            if payment.status == "successful":

                return Response(
                    {
                        "message": (
                            "Payment has already "
                            "been verified."
                        ),
                        "order_number": str(
                            payment.order.order_number
                        ),
                        "status": "Successful",
                    },
                    status=status.HTTP_200_OK
                )

            # -------------------------------------------------
            # SECURITY CHECK
            # -------------------------------------------------

            if payment.user_id != user.id:

                return Response(
                    {
                        "error": (
                            "You are not authorized "
                            "to verify this payment."
                        )
                    },
                    status=status.HTTP_403_FORBIDDEN
                )

            # -------------------------------------------------
            # VERIFY AMOUNT + CURRENCY
            # -------------------------------------------------

            if (
                flw_status == "successful"
                and paid_amount == Decimal(
                    str(payment.amount)
                )
                and paid_currency == payment.currency
            ):

                payment.status = "successful"

                payment.payment_method = (
                    payment_data.get(
                        "payment_type"
                    )
                    or ""
                )

                payment.gateway = "Flutterwave"

                payment.paid_at = (
                    payment_data.get(
                        "created_at"
                    )
                )

                payment.save()

                order = payment.order

                # -------------------------------------------------
                # COUPON USAGE
                # -------------------------------------------------

                if order.coupon_id:

                    coupon = (
                        Coupon.objects
                        .select_for_update()
                        .get(
                            pk=order.coupon_id
                        )
                    )

                    coupon.used_count += 1

                    coupon.save(
                        update_fields=[
                            "used_count"
                        ]
                    )

                # -------------------------------------------------
                # COMPLETE ORDER
                # -------------------------------------------------

                order.status = "Successful"

                order.save(
                    update_fields=[
                        "status",
                        "updated_at"
                    ]
                )

                # -------------------------------------------------
                # CLOSE CART
                # -------------------------------------------------

                cart = (
                    Cart.objects
                    .filter(
                        user=user,
                        is_active=True
                    )
                    .order_by('-date_added')
                    .first()
                )

                if cart:

                    cart.is_active = False

                    cart.save(
                        update_fields=[
                            "is_active"
                        ]
                    )

                return Response(
                    {
                        "message": (
                            "Payment verified "
                            "successfully."
                        ),

                        "order_number": str(
                            order.order_number
                        ),

                        "delivery_method": (
                            order.delivery_method
                        ),

                        "status": order.status,

                        "coupon_code": (
                            order.coupon.code
                            if order.coupon
                            else None
                        ),

                        "coupon_discount": str(
                            order.coupon_discount
                        ),

                        "total_price": str(
                            order.total_price
                        ),
                    },
                    status=status.HTTP_200_OK
                )

            # -------------------------------------------------
            # PAYMENT AMOUNT/CURRENCY MISMATCH
            # -------------------------------------------------

            _release_order_stock(
                payment.order
            )

            payment.status = "failed"

            payment.save(
                update_fields=["status"]
            )

            return Response(
                {
                    "error": (
                        "Payment verification failed "
                        "because the payment amount or "
                        "currency did not match the order."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST
            )

    # -----------------------------------------------------
    # CANCELLED / FAILED PAYMENT
    # -----------------------------------------------------

    with transaction.atomic():

        try:

            payment = (
                Payment.objects
                .select_for_update()
                .select_related("order")
                .get(
                    ref=tx_ref
                )
            )

            # Only release stock for a pending payment.
            if payment.status == "pending":

                _release_order_stock(
                    payment.order
                )

                payment.status = "failed"

                payment.save(
                    update_fields=["status"]
                )

        except Payment.DoesNotExist:

            pass

    return Response(
        {
            "error": "Payment was cancelled or unsuccessful."
        },
        status=status.HTTP_400_BAD_REQUEST
    )


def _release_order_stock(order):
    """
    Release reserved stock for an unpaid order.

    Safety measures:
    1. Locks the payment and order to reduce race conditions.
    2. Does nothing if the payment is already successful.
    3. Releases stock only while the order is Pending.
    4. Marks the order Cancelled in the same database transaction.
    5. Prevents repeated calls from restoring stock more than once.
    """

    try:
        with transaction.atomic():

            # Lock the payment first to coordinate with payment processing.
            payment = None

            if order.payment_id:
                payment = (
                    Payment.objects
                    .select_for_update()
                    .filter(pk=order.payment_id)
                    .first()
                )

            # Reload and lock the latest order state.
            locked_order = (
                Order.objects
                .select_for_update()
                .get(pk=order.pk)
            )

            # Never release stock for a confirmed successful payment.
            if payment and payment.status == "successful":
                logger.warning(
                    "Stock release skipped: payment is successful. "
                    "Order=%s, Payment=%s",
                    locked_order.order_number,
                    payment.ref,
                )
                return False

            # Only release stock for orders awaiting payment.
            # Cancelled orders must never release stock a second time.
            if locked_order.status != "Pending":
                logger.info(
                    "Stock release skipped: order is not Pending. "
                    "Order=%s, Status=%s",
                    locked_order.order_number,
                    locked_order.status,
                )
                return False

            items = OrderItem.objects.filter(order=locked_order)

            for item in items:

                # Restore variation stock when the item uses a variation.
                if item.variation_id:
                    variation_model = type(item.variation)

                    updated = (
                        variation_model.objects
                        .filter(pk=item.variation_id)
                        .update(
                            stock=models.F("stock") + item.quantity
                        )
                    )

                    if not updated:
                        raise ValueError(
                            f"Variation {item.variation_id} "
                            f"was not found for order "
                            f"{locked_order.order_number}"
                        )

                # Otherwise, restore the main product stock.
                elif item.product_id:
                    product_model = type(item.product)

                    updated = (
                        product_model.objects
                        .filter(pk=item.product_id)
                        .update(
                            stock=models.F("stock") + item.quantity
                        )
                    )

                    if not updated:
                        raise ValueError(
                            f"Product {item.product_id} "
                            f"was not found for order "
                            f"{locked_order.order_number}"
                        )

            # Mark the order Cancelled within the same transaction.
            # If restoring stock fails, the transaction rolls back.
            locked_order.status = "Cancelled"
            locked_order.save(update_fields=["status"])

            logger.info(
                "Stock successfully released. Order=%s",
                locked_order.order_number,
            )

            return True

    except Exception:
        logger.exception(
            "Failed to release stock for order %s",
            getattr(order, "order_number", order.pk),
        )
        raise


@api_view(["POST"])
@permission_classes([AllowAny])
def flutterwave_webhook(request):
    """
    Receive Flutterwave webhook notifications.

    Security:
    1. Validate the webhook secret hash.
    2. Verify the transaction directly with Flutterwave.
    3. Validate transaction reference, status, amount and currency.
    4. Update payment and order atomically.
    5. Handle duplicate notifications safely.
    """

    webhook_secret = getattr(
        settings,
        "FLUTTERWAVE_WEBHOOK_SECRET",
        "",
    )

    # Never accept webhook requests without a configured secret.
    if not webhook_secret:
        logger.error(
            "Flutterwave webhook rejected: secret hash is not configured."
        )
        return Response(
            {"error": "Webhook is not configured."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    # Flutterwave v3 uses the verif-hash header for secret-hash
    # validation. This must match the value configured in the dashboard.
    received_hash = request.headers.get("verif-hash", "")

    if not received_hash or not hmac.compare_digest(
        received_hash,
        webhook_secret,
    ):
        logger.warning("Invalid Flutterwave webhook secret hash.")

        return Response(
            {"error": "Invalid webhook signature."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    payload = request.data
    event = payload.get("event")
    event_data = payload.get("data") or {}

    # Ignore events unrelated to completed charges.
    if event != "charge.completed":
        return Response(
            {"message": "Event ignored."},
            status=status.HTTP_200_OK,
        )

    transaction_id = event_data.get("id")
    tx_ref = event_data.get("tx_ref")

    if not transaction_id or not tx_ref:
        return Response(
            {"error": "Missing transaction ID or reference."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Always verify the transaction independently with Flutterwave.
    headers = {
        "Authorization": (
            f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"
        ),
        "Content-Type": "application/json",
    }
    import time

    started_at = time.monotonic()

    try:
        response = requests.get(
            (
                "https://api.flutterwave.com/v3/transactions/"
                f"{transaction_id}/verify"
            ),
            headers=headers,
            # timeout=30,
            timeout=(5,10),
        )
        logger.info(
            "Flutterwave verification request completed in %.2f seconds.",
            time.monotonic() - started_at,
        )

        response.raise_for_status()
        verification = response.json()

    except requests.exceptions.RequestException:
        logger.exception(
            "Could not verify Flutterwave transaction %s.",
            transaction_id,
        )

        # A temporary API failure should not cause the payment
        # to be marked failed or the stock to be released.
        return Response(
            {"error": "Payment verification temporarily unavailable."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if verification.get("status") != "success":
        logger.error(
            "Flutterwave verification unsuccessful for reference %s.",
            tx_ref,
        )

        return Response(
            {"error": "Transaction verification unsuccessful."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    verified_data = verification.get("data") or {}

    # Confirm the verified transaction belongs to this reference.
    if str(verified_data.get("tx_ref", "")) != str(tx_ref):
        logger.error(
            "Transaction reference mismatch for Flutterwave transaction %s.",
            transaction_id,
        )

        return Response(
            {"error": "Transaction reference mismatch."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Only accept an actually successful transaction.
    if verified_data.get("status") != "successful":
        return Response(
            {"message": "Transaction is not successful."},
            status=status.HTTP_200_OK,
        )

    try:
        paid_amount = Decimal(str(verified_data.get("amount", "0")))
    except Exception:
        return Response(
            {"error": "Invalid transaction amount."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    paid_currency = verified_data.get("currency")
    with transaction.atomic():
        try:
            payment = (
                Payment.objects
                .select_for_update()
                .select_related("order", "user")
                .get(ref=tx_ref)
            )
        except Payment.DoesNotExist:
            logger.error(
                "No local payment found for reference %s.",
                tx_ref,
            )

            return Response(
                {"error": "Payment not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Repeated webhook notifications must not update the
        # coupon count or other payment-related records again.
        if payment.status == "successful":
            return Response(
                {"message": "Payment already verified."},
                status=status.HTTP_200_OK,
            )

        order = payment.order

        # Check amount and currency against the locally created payment.
        if (
            paid_amount != Decimal(str(payment.amount))
            or paid_currency != payment.currency
        ):
            logger.error(
                "Amount/currency mismatch for payment %s. "
                "Expected %s %s; received %s %s.",
                tx_ref,
                payment.amount,
                payment.currency,
                paid_amount,
                paid_currency,
            )

            # Do not release stock automatically based on a mismatch.
            # This needs investigation before changing inventory.
            return Response(
                {"error": "Payment amount or currency mismatch."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A cancelled order needs special handling because its stock
        # may already have been released by the reservation task.
        # Do not silently turn it into a normal successful order.
        if order.status == "Cancelled":
            logger.critical(
                "Successful Flutterwave payment %s belongs to "
                "cancelled order %s. Manual reconciliation required.",
                tx_ref,
                order.order_number,
            )

            return Response(
                {
                    "error": (
                        "Payment requires reconciliation because "
                        "the order is already cancelled."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        if order.status != "Pending":
            logger.warning(
                "Payment %s received for order %s in status %s.",
                tx_ref,
                order.order_number,
                order.status,
            )

            return Response(
                {"message": "Order requires reconciliation."},
                status=status.HTTP_409_CONFLICT,
            )

        # Record the successful payment.
        payment.status = "successful"
        payment.payment_method = (
            verified_data.get("payment_type") or ""
        )
        payment.gateway = "Flutterwave"
        payment.paid_at = timezone.now()

        payment.save(
            update_fields=[
                "status",
                "payment_method",
                "gateway",
                "paid_at",
            ]
        )

        # Complete the order.
        order.status = "Successful"

        order.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        # Count coupon usage only once, after successful payment.
        if order.coupon_id:
            coupon = (
                Coupon.objects
                .select_for_update()
                .get(pk=order.coupon_id)
            )

            coupon.used_count += 1
            coupon.save(update_fields=["used_count"])

        # Close the customer's active cart.
        Cart.objects.filter(
            user_id=payment.user_id,
            is_active=True,
        ).update(is_active=False)

    logger.info(
        "Flutterwave payment %s verified successfully for order %s.",
        tx_ref,
        order.order_number,
    )

    return Response(
        {
            "message": "Payment verified successfully.",
            "order_number": str(order.order_number),
            "status": "Successful",
        },
        status=status.HTTP_200_OK,
    )


@api_view(['GET'])
@permission_classes([IsAuthenticated]) 
def userAddressApi(request):
    user = request.user
    addressID = request.GET.get('addressID')
    # print(addressID)

    if addressID:
        user_addresses = ShippingAddress.objects.filter(id=addressID).first()
        if user_addresses:
            serializer = ShippingAddressSerializer(user_addresses)
    else:
        user_addresses = user.shipping_addresses.all()
        if user_addresses:
            serializer = ShippingAddressSerializer(user_addresses, many=True)
    if user_addresses:
        return Response(serializer.data)
    return Response({'Not Found': "User does't have any address"}, status=404)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def CreateUserAddress(request):
    user = request.user
    data = request.data
    addressID = data.get('id')
    state = State.objects.filter(id=data.get('state')).first()
    if not state:
        return Response({'error': 'Selected State not found'}, status=400)
    
    if addressID:
        shipmentAddress = ShippingAddress.objects.filter(id=data.get('id')).first()
        serializer = ShippingAddressSerializer(shipmentAddress, data={**data}, partial=True)
    else:
        serializer = ShippingAddressSerializer(data={**data}, partial=True)
    
    if serializer.is_valid():
        serializer.save(user=user,state_id=state.id)

        
        return Response({'success': 'success', 'data': serializer.data})
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)



@api_view(['GET'])
@permission_classes([AllowAny])
def PickupStationView(request):
    stations = PickupStation.objects.filter(
        is_active=True
    ).select_related('state')

    from .serializers import PickupStationSerializer

    serializer = PickupStationSerializer(
        stations,
        many=True
    )

    return Response(
        serializer.data,
        status=status.HTTP_200_OK
    )


def validate_coupon(coupon_code, subtotal):
    if not coupon_code:
        return None, Decimal("0.00"), None

    coupon_code = str(coupon_code).strip().upper()

    try:
        coupon = Coupon.objects.get(code=coupon_code)
    except Coupon.DoesNotExist:
        return None, Decimal("0.00"), "Invalid coupon code."

    if not coupon.is_active:
        return None, Decimal("0.00"), "This coupon is no longer active."

    now = timezone.now()

    if coupon.start_date and now < coupon.start_date:
        return None, Decimal("0.00"), "This coupon is not active yet."

    if coupon.expiry_date and now > coupon.expiry_date:
        return None, Decimal("0.00"), "This coupon has expired."

    if (
        coupon.usage_limit is not None
        and coupon.used_count >= coupon.usage_limit
    ):
        return None, Decimal("0.00"), "This coupon has reached its usage limit."

    if subtotal < coupon.minimum_order_amount:
        return (
            None,
            Decimal("0.00"),
            f"Minimum order amount for this coupon is ₦{coupon.minimum_order_amount:,.2f}."
        )

    if coupon.discount_type == "percentage":
        if coupon.discount_value > 100:
            return None, Decimal("0.00"), "Invalid coupon discount."

        discount = (
            subtotal *
            coupon.discount_value /
            Decimal("100")
        )

    else:
        discount = coupon.discount_value

    if coupon.maximum_discount is not None:
        discount = min(
            discount,
            coupon.maximum_discount
        )

    discount = min(
        discount,
        subtotal
    )

    discount = discount.quantize(
        Decimal("0.01")
    )

    return coupon, discount, None



@api_view(['POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def CreatecheckoutApi(request):
    try:
        user = request.user
        data = request.data.copy()

        delivery_method = data.get('delivery_method','delivery')

        shipping_address_id = data.get('shipping_address')
        pickup_station_id = data.get('pickup_station')
        coupon_code = data.get('coupon_code')
        order_note = data.get('order_note','')

        # VALIDATE DELIVERY METHOD
        if delivery_method not in ['delivery', 'pickup']:
            return Response(
                {
                    'error': 'Invalid delivery method.'
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # GET ACTIVE CART
        cart = (
            Cart.objects
            .filter(
                user=user,
                is_active=True
            )
            .order_by('-date_added')
            .first()
        )

        if not cart:
            return Response(
                {
                    'error': 'No active cart found.'
                },
                status=status.HTTP_404_NOT_FOUND
            )

        # =================================================
        # DELIVERY / PICKUP INFORMATION
        # =================================================
        shipping_address_obj = None
        pickup_station_obj = None
        state = None

        # =================================================
        # HOME DELIVERY
        # =================================================
        if delivery_method == 'delivery':
            if shipping_address_id:
                shipping_address_obj = (
                    ShippingAddress.objects.filter(id=shipping_address_id, user=user).select_related('state__zone').first()
                )
                

                if not shipping_address_obj:
                    return Response(
                        {"error": "Invalid shipping address."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            else:
                # Create a new shipping address
                shipping_data = {
                    'address_type': data.get('address_type'),
                    'first_name': data.get('first_name'),
                    'last_name': data.get('last_name'),
                    'phone1': data.get('phone1'),
                    'phone2': data.get('phone2'),
                    'address_line_1' : data.get('address_line_1'),
                    'country': data.get('country'),
                    'city': data.get('city'),
                    "state_id": data.get("state"),
                }
                shipping_serializer = ShippingAddressSerializer(data=shipping_data , partial=True)
                
                if not shipping_serializer.is_valid():
                    return Response(
                        shipping_serializer.errors,
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                shipping_address_obj = shipping_serializer.save(user=user)
                # Load the related state and shipping zone
                shipping_address_obj = (
                    ShippingAddress.objects
                    .select_related("state__zone")
                    .get(pk=shipping_address_obj.pk)
                )

            if not shipping_address_obj:
                return Response(
                    {
                        'error': 'Invalid shipping address.'
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not shipping_address_obj.state:
                return Response(
                    {
                        'error': (
                            'The selected shipping address '
                            'does not have a valid state.'
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not shipping_address_obj.state.zone:
                return Response(
                    {
                        'error': (
                            'Shipping is not available for '
                            'the selected address.'
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            state = shipping_address_obj.state

        # =================================================
        # PICKUP
        # =================================================

        else:
            if not pickup_station_id:
                return Response(
                    {
                        'error': 'Please select a pickup station.'
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            pickup_station_obj = (
                PickupStation.objects
                .filter(
                    id=pickup_station_id,
                    is_active=True
                )
                .select_related('state__zone')
                .first()
            )

            if not pickup_station_obj:
                return Response(
                    {
                        'error': 'Invalid pickup station.'
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

        # =================================================
        # CART ITEMS
        # =================================================

        cartitems = (
            cart.cartitems
            .filter(is_active=True)
            .select_related(
                'product',
                'variations'
            )
        )

        if not cartitems.exists():
            return Response(
                {
                    'error': 'Your cart is empty.'
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        cartcount = 0
        running_total = Decimal('0.00')

        # =================================================
        # CALCULATE PRODUCT SUBTOTAL
        # =================================================

        for item in cartitems:

            has_variation = bool(
                item.variations
            )

            if has_variation:
                price = item.variations.price
            else:
                price = item.product.price

            product_discount = Decimal(
                str(item.product.discount or 0)
            )

            final_price = price

            if product_discount > 0:
                final_price = (
                    price
                    * (
                        Decimal('100')
                        - product_discount
                    )
                    / Decimal('100')
                )

            cartcount += item.quantity

            running_total += (
                final_price *
                item.quantity
            )

        # =================================================
        # COUPON
        # =================================================

        coupon, coupon_discount, coupon_error = (
            validate_coupon(
                coupon_code,
                running_total
            )
        )

        if coupon_error:
            return Response(
                {
                    'error': coupon_error
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # =================================================
        # SHIPPING PRICE
        # =================================================

        if delivery_method == 'delivery':

            shipping_price = (
                state.zone.price *
                cartcount
            )

        else:

            shipping_price = (
                pickup_station_obj.pickup_fee
            )

        shipping_price = Decimal(
            str(shipping_price or 0)
        )

        # =================================================
        # FINAL TOTAL
        # =================================================

        total_price = (
            running_total
            - coupon_discount
            + shipping_price
        )

        if total_price < 0:
            total_price = Decimal('0.00')

        # =================================================
        # GET EXISTING PENDING/CANCELLED ORDER
        # =================================================

        order = (
            user.orders
            .filter(
                status='Pending'
            )
            .order_by('-created_at')
            .first()
        )

        # =================================================
        # UPDATE EXISTING ORDER
        # =================================================

        if order:
            order.delivery_method = delivery_method
            if delivery_method == 'delivery':
                order.shipping_address = (
                    shipping_address_obj
                )
                order.pickup_station = None
            else:
                order.shipping_address = None
                order.pickup_station = (
                    pickup_station_obj
                )

            order.shipping_price = shipping_price
            order.sub_total = running_total
            order.coupon = coupon
            order.coupon_discount = (
                coupon_discount
            )
            order.total_price = total_price
            order.status = 'Pending'
            order.order_note = order_note
            order.save()
            status_code = status.HTTP_200_OK

        # =================================================
        # CREATE NEW ORDER
        # =================================================

        else:

            order = Order.objects.create(
                user=user,

                delivery_method=delivery_method,

                shipping_address=(
                    shipping_address_obj
                    if delivery_method == 'delivery'
                    else None
                ),

                pickup_station=(
                    pickup_station_obj
                    if delivery_method == 'pickup'
                    else None
                ),

                shipping_price=shipping_price,

                sub_total=running_total,

                coupon=coupon,

                coupon_discount=coupon_discount,

                total_price=total_price,

                status='Pending',

                order_note=order_note
            )

            status_code = status.HTTP_201_CREATED

        # =================================================
        # SERIALIZE ORDER
        # =================================================

        serializer = OrderSerializer(order)

        return Response(
            {
                'success': True,
                'order': serializer.data
            },
            status=status_code
        )

    except Exception as e:

        import traceback

        traceback.print_exc()

        return Response(
            {
                'error': str(e)
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )




@api_view(['GET'])
@permission_classes([IsAuthenticated])
def OrderView(request):
    user = request.user
    orders = user.orders.all().order_by('-created_at')
    serializer = OrderSerializer(orders, many=True)
    return Response(serializer.data, status=status.HTTP_200_OK)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def OrderDetailView(request):
    orderID = request.GET.get('orderID')
    print(orderID)
    order = Order.objects.filter(order_number=orderID).first()
    orderitems = order.orderitems.all()
    total = 0 
    for orderItem in orderitems:
        total += orderItem.price
    serializer = OrderSerializer(order)
    orderItems_serializer = OrderItemSerializer(orderitems, many=True)
    return Response({
        'order': serializer.data,
        'orderItems': orderItems_serializer.data,
        'total': total,
        }, status=status.HTTP_200_OK)