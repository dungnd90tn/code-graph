# Payment workflow

Checkout validates an amount before persisting a payment receipt.

## Retry policy

Retry only after checking the previous payment result. The application should
avoid issuing a duplicate payment when the previous result is uncertain.

## Storage selection

The demo contains current and archived save_payment declarations on purpose.
Search finds both. PaymentService.process imports save_payment from services.storage.
