"""Synthetic payment workflow for the query guide; never executed by the indexer."""
from services.storage import save_payment
from services.validation import validate_payment


class PaymentService:
    def process(self, amount):
        """Validate a payment and persist its receipt."""
        validate_payment(amount)
        return save_payment(amount)
