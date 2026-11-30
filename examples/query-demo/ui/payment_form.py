from services.payments import PaymentService


def submit_payment(amount):
    """Submit a payment from the user interface."""
    return PaymentService().process(amount)
