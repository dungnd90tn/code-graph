def validate_payment(amount):
    """Reject a payment with a nonpositive amount."""
    if amount <= 0:
        raise ValueError("Payment amount must be positive")
    return amount
