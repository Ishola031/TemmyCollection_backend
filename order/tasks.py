import logging
from decimal import Decimal

import requests

from celery import shared_task
from django.conf import settings
from django.db import transaction, models
from django.utils import timezone

from .models import Order, OrderItem, Payment, Cart

logger = logging.getLogger(__name__)

FLUTTERWAVE_VERIFY_BY_REFERENCE = (
    "https://api.flutterwave.com/v3/transactions/verify_by_reference"
)

RETRY_DELAY_SECONDS = 300  # Retry after 5 minutes
MAX_PAYMENT_CHECKS = 12    # Retry for up to approximately 1 hour


# def _restore_order_stock(order):
#     items = OrderItem.objects.filter(order=order)

#     for item in items:
#         quantity = item.quantity
#         if item.variation_id:
#             variation_model = type(item.variation)
#             updated = variation_model.objects.filter(pk=item.variation_id).update(
#                 stock=models.F("stock") + quantity
#             )

#             if not updated:
#                 raise ValueError(f"Variation {item.variation_id} was not found.")

#         elif item.product_id:
#             product_model = type(item.product)
#             updated = product_model.objects.filter(
#                 pk=item.product_id
#             ).update(
#                 stock=models.F("stock") + quantity
#             )

#             if not updated:
#                 raise ValueError(
#                     f"Product {item.product_id} was not found."
#                 )




def _restore_order_stock(order):
    """
    Restore reserved stock exactly once for an order.

    Returns:
        True: Stock was restored.
        False: Stock had already been restored.
    """
    with transaction.atomic():
        # Lock the order so concurrent tasks cannot restore stock twice.
        locked_order = (
            Order.objects
            .select_for_update()
            .get(pk=order.pk)
        )

        if locked_order.stock_released:
            return False

        items = (
            OrderItem.objects
            .filter(order=locked_order)
            .select_related("variation", "product")
        )

        for item in items:
            quantity = item.quantity

            if item.variation_id:
                updated = type(item.variation).objects.filter(
                    pk=item.variation_id
                ).update(
                    stock=models.F("stock") + quantity
                )

                if not updated:
                    raise ValueError(
                        f"Variation {item.variation_id} was not found."
                    )

            elif item.product_id:
                updated = type(item.product).objects.filter(
                    pk=item.product_id
                ).update(
                    stock=models.F("stock") + quantity
                )

                if not updated:
                    raise ValueError(
                        f"Product {item.product_id} was not found."
                    )

        locked_order.stock_released = True
        locked_order.save(update_fields=["stock_released"])

        # Keep the passed instance in sync.
        order.stock_released = True

        return True


def _schedule_payment_check(order_number, attempts):
    """
    Retry verification when Flutterwave's response is inconclusive.
    """

    if attempts < MAX_PAYMENT_CHECKS:
        release_unpaid_order_reservation.apply_async(
            args=[str(order_number), attempts + 1],
            countdown=RETRY_DELAY_SECONDS,
        )

        logger.info(
            "Payment verification scheduled for another attempt. "
            "Order=%s, attempt=%s",
            order_number,
            attempts + 1,
        )
    else:
        logger.critical(
            "Payment could not be verified after repeated attempts. "
            "Stock has NOT been released. Order=%s. "
            "Manual reconciliation is required.",
            order_number,
        )




@shared_task
def release_unpaid_order_reservation(order_number, attempts=0):
    """
    Verify an order's Flutterwave payment before releasing reserved stock.

    - Successful payment: confirm the order.
    - Failed payment: mark it failed and release stock once.
    - Pending or unverifiable payment: retry without releasing stock.
    """

    try:
        # ---------------------------------------------------------
        # 1. Load the order and its payment.
        # ---------------------------------------------------------
        order = Order.objects.select_related("payment").get(
            order_number=order_number
        )

        payment = order.payment

        if payment is None:
            logger.warning(
                "Order has no payment record. Order=%s",
                order_number,
            )
            return

        # Already confirmed: never release stock.
        if payment.status == "successful":
            logger.info(
                "Payment already successful; stock release skipped. "
                "Order=%s",
                order_number,
            )
            return

        # Do not process an order that is no longer awaiting payment.
        if order.status != "Pending":
            logger.info(
                "Order is no longer Pending; stock release skipped. "
                "Order=%s, status=%s",
                order_number,
                order.status,
            )
            return

        # ---------------------------------------------------------
        # 2. Ask Flutterwave for the actual transaction status.
        #    Do this OUTSIDE the database transaction so a network
        #    request does not hold database locks.
        # ---------------------------------------------------------
        try:
            response = requests.get(
                FLUTTERWAVE_VERIFY_BY_REFERENCE,
                params={"tx_ref": payment.ref},
                headers={
                    "Authorization": (
                        f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"
                    ),
                    "Accept": "application/json",
                },
                timeout=20,
            )

            response.raise_for_status()
            result = response.json()

        except (requests.RequestException, ValueError):
            logger.exception(
                "Could not verify Flutterwave payment. "
                "Order=%s, tx_ref=%s",
                order_number,
                payment.ref,
            )

            _schedule_payment_check(order_number, attempts)
            return

        # Only trust a valid successful API response.
        if result.get("status") != "success":
            logger.warning(
                "Flutterwave did not return a verifiable transaction. "
                "Order=%s, tx_ref=%s",
                order_number,
                payment.ref,
            )

            _schedule_payment_check(order_number, attempts)
            return

        transaction_data = result.get("data") or {}

        # Make sure the returned transaction belongs to this payment.
        if transaction_data.get("tx_ref") != payment.ref:
            logger.critical(
                "Flutterwave transaction reference mismatch. "
                "Order=%s, expected=%s, received=%s",
                order_number,
                payment.ref,
                transaction_data.get("tx_ref"),
            )
            return

        gateway_status = str(
            transaction_data.get("status", "")
        ).lower()

        # ---------------------------------------------------------
        # 3. Lock the latest database records and decide atomically.
        # ---------------------------------------------------------
        with transaction.atomic():

            locked_payment = (
                Payment.objects
                .select_for_update()
                .get(pk=payment.pk)
            )

            locked_order = (
                Order.objects
                .select_for_update()
                .get(order_number=order_number)
            )

            # Another process may have confirmed payment while we
            # were waiting for Flutterwave.
            if locked_payment.status == "successful":
                logger.info(
                    "Payment confirmed by another process. "
                    "Order=%s",
                    order_number,
                )
                return

            # Do not process orders that have changed status.
            if locked_order.status != "Pending":
                logger.warning(
                    "Order status changed during verification. "
                    "Order=%s, status=%s",
                    order_number,
                    locked_order.status,
                )
                return

            # -----------------------------------------------------
            # 4. Successful payment: confirm payment and order.
            # -----------------------------------------------------
            if gateway_status == "successful":

                try:
                    paid_amount = Decimal(
                        str(transaction_data["amount"])
                    )
                    expected_amount = Decimal(
                        str(locked_payment.amount)
                    )
                except (KeyError, ValueError, TypeError):
                    logger.critical(
                        "Missing or invalid transaction amount. "
                        "Order=%s. Stock was NOT released.",
                        order_number,
                    )
                    return

                paid_currency = str(
                    transaction_data.get("currency", "")
                ).upper()

                expected_currency = str(
                    locked_payment.currency
                ).upper()

                # Do not fulfil or cancel automatically if the
                # successful transaction has unexpected details.
                if (
                    paid_amount < expected_amount
                    or paid_currency != expected_currency
                ):
                    logger.critical(
                        "Successful payment requires manual review. "
                        "Order=%s, expected_amount=%s, paid_amount=%s, "
                        "expected_currency=%s, paid_currency=%s. "
                        "Stock was NOT released.",
                        order_number,
                        expected_amount,
                        paid_amount,
                        expected_currency,
                        paid_currency,
                    )
                    return

                locked_payment.status = "successful"
                locked_payment.payment_method = (
                    transaction_data.get("payment_type") or ""
                )
                locked_payment.gateway = "Flutterwave"
                locked_payment.paid_at = timezone.now()

                locked_payment.save(
                    update_fields=[
                        "status",
                        "payment_method",
                        "gateway",
                        "paid_at",
                    ]
                )

                locked_order.status = "Successful"
                locked_order.save(update_fields=["status"])

                # Increment coupon usage once, only when the payment
                # changes from a non-successful state to successful.
                if locked_order.coupon_id:
                    type(locked_order.coupon).objects.filter(
                        pk=locked_order.coupon_id
                    ).update(
                        used_count=models.F("used_count") + 1
                    )

                # Clear the customer's active cart after payment.
                if locked_payment.user_id:
                    Cart.objects.filter(
                        user_id=locked_payment.user_id,
                        is_active=True,
                    ).update(is_active=False)

                logger.info(
                    "Flutterwave payment verified and order confirmed. "
                    "Order=%s",
                    order_number,
                )

                return

            # -----------------------------------------------------
            # 5. Failed payment: release stock exactly once.
            # -----------------------------------------------------
            if gateway_status == "failed":

                # Record the failed payment and release stock only
                # while the order is still pending.
                locked_payment.status = "failed"
                locked_payment.save(
                    update_fields=["status"]
                )

                # Restore stock and cancel the order in the same
                # database transaction.
                _restore_order_stock(locked_order)

                locked_order.status = "Cancelled"
                locked_order.save(
                    update_fields=["status"]
                )

                logger.info(
                    "Flutterwave confirmed failed payment. "
                    "Stock released and order cancelled. "
                    "Order=%s",
                    order_number,
                )

                return


            
            # -----------------------------------------------------
            # 6. Pending or unknown status: keep the reservation.
            # -----------------------------------------------------
            logger.info(
                "Flutterwave payment is not final. "
                "Order=%s, gateway_status=%s. "
                "Stock has NOT been released.",
                order_number,
                gateway_status,
            )

        # Schedule another check outside the database transaction.
        _schedule_payment_check(order_number, attempts)

    except Order.DoesNotExist:
        logger.error(
            "Cannot release reservation: order %s does not exist.",
            order_number,
        )

    except Payment.DoesNotExist:
        logger.exception(
            "Payment record is missing for order %s.",
            order_number,
        )

    except Exception:
        logger.exception(
            "Unexpected error while checking payment for order %s.",
            order_number,
        )
        raise


