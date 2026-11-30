# Payment workflow

Checkout validates an amount before persisting a payment receipt.

## Retry policy

Retry only after checking the previous payment result. The application should
avoid issuing a duplicate payment when the previous result is uncertain.

## Storage ambiguity

The demo contains current and archived save_payment declarations on purpose.
The syntax graph reports candidate ambiguity; it does not bind Python imports.
