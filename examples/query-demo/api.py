from services.payments import PaymentService


def checkout(amount):
    """Handle a checkout request."""
    return PaymentService().process(amount)
